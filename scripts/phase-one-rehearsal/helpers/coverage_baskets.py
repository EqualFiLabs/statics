"""Rehearse seeded launch cancellation, exit-only redemption, and conversion registration."""

from execution_evidence import require
from lifecycle_outcomes import (
    CANCEL_BASKET, CLOSE_POL, CONTINUE_BASKET, CREATE_CONVERSION, UNWIND_BASKET, balances, reject,
)
from phase_two_pin import CONVERSION_EXECUTION_STATE
from phase_two_runtime import BASKET, LAUNCH, POL_POSITION, POOL, Q96, RESERVED, UNIT, data, event_words, pack_amounts_hex

CANCEL = "coverage-cancel-basket-launch"
PREPARE = "prepareBasketToken(" + BASKET + "," + LAUNCH + ",uint256[],uint256,uint256)"
STAGED = "createBasketStaged(" + BASKET + "," + LAUNCH + ",uint256[],uint256,bytes32,uint256)"
CONFIG = "basketCreationConfigurationHash(" + BASKET + "," + LAUNCH + ",uint256[],uint256)(bytes32)"
TOKEN_ID = "basketIdOf(address)(uint256,bool)"
STATUS = "basketStatus(uint256)(uint8)"
PROGRESS = "basketLaunchProgress(uint256)(uint256,uint256,uint256[])"
HOLDER_SHARE = "basketMintRedemptionStakerShareBps(uint256)(uint16)"
ACCRUAL = "canAccrueBasketRewards(bytes32)(bool)"
UNWOUND = "basketLiquidityUnwound(uint256,address)(bool)"
SUPPLY = "totalSupply()(uint256)"
VAULT = "vaultBalance(uint256,address)(uint256)"
LIQUIDITY = "getLiquidity(bytes32)(uint128)"
SLOT = "getSlot0(bytes32)(uint160,int24,uint24,uint24)"
TREASURY = "treasuryAccrued(address)(uint256)"
CREATION_FEE = "poolCreationFee()(uint256)"
PAUSED_ACTIONS = "pausedActions()(uint256)"
PAUSE_LIQUIDITY = 1 << 5


def validate_execution_state(run, diamond, basket_id, expected_assets):
    status, assets = run.call(diamond, CONVERSION_EXECUTION_STATE + "(uint8,address[])", basket_id)
    require(int(status) == 0 and [asset.lower() for asset in assets] == [asset.lower() for asset in expected_assets],
            "conversion basket execution state drift")


def backing_state(run, basket_id, assets):
    account = run.scalar(run.diamond, "basketCustodyAccount(uint256)(bytes32)", basket_id)
    return (tuple(int(run.scalar(run.diamond, VAULT, basket_id, asset)) for asset in assets),
            tuple(int(run.scalar(run.diamond, RESERVED, account, asset)) for asset in assets))


def cancel_staged_launch(run):
    diamond, safe = run.diamond, run.owner
    assets = [run.weth, run.statics]
    bundles = [10**12, 2 * 10**12]
    params = ("Rehearsal Cancelled Basket", "rCANCEL", assets, bundles,
              [(10, 1), (100, 2)], [(10, 3), (100, 4)], 5, 100, 25, 9500, 500, 2592000)
    pools = [(3000, 60, Q96, 10**12, True)] * 2
    caps, nonce, deadline = [10**15, 10**15], 72001, run.deadline()
    terms = run.scalar(diamond, CONFIG, params, pools, caps, deadline)
    amended = run.scalar(diamond, CONFIG, params, pools, caps, deadline + 1)
    require(int(terms, 16) != 0 and terms != amended, "configuration hash does not commit the deadline")
    prepared = run.scalar(run.candidate["basketTokenFactory"], "preparedSaltFor(address,bytes32,uint256)(bytes32)",
                          safe, terms, nonce)
    expected_basket = int(run.scalar(diamond, "basketCount()(uint256)"))
    run.govern(None, PREPARE, params, pools, caps, deadline, nonce)
    basket_id, token, finalized = run.call(diamond, "preparedBasketContracts(bytes32)(uint256,address,bool)", prepared)
    basket_id = int(basket_id)
    require(basket_id == expected_basket and not finalized and run.code(token) != "0x",
            "launch configuration did not derive the actual preparation and token")
    mapped_id, exists = run.call(diamond, TOKEN_ID, token)
    other_id, other_exists = run.call(diamond, TOKEN_ID, run.statics)
    require((int(mapped_id), exists, int(other_id), other_exists) == (basket_id, True, 0, False),
            "reverse basket lookup did not distinguish the prepared token from its constituent")

    for asset, balance, cap in zip(assets, balances(run, assets, safe), caps):
        if balance < cap:
            run.send(None, asset, data("transfer(address,uint256)", safe, cap - balance))
        run.approve(asset, diamond, sender=safe, amount=cap)
    before_debit = balances(run, assets, safe)
    manager_before = balances(run, assets, run.pool_manager)
    treasury_before = tuple(int(run.scalar(diamond, TREASURY, asset)) for asset in assets)
    stage = data(STAGED, params, pools, caps, deadline, prepared, 1)
    activation_fee = int(run.scalar(diamond, "protocolPolActivationFee()(uint256)"))
    fee = int(run.scalar(diamond, "creationFee()(uint256)")) + activation_fee
    run.safe(None, [diamond], [stage], values=[fee])
    keys = [(*sorted((token, asset), key=lambda address: int(address, 16)), 3000, 60, run.candidate["basketHook"])
            for asset in assets]
    pool, untouched = [run.pool_id(key) for key in keys]
    positions = "protocolPolPositionIds(bytes32)(uint256[])"
    [position] = map(int, run.scalar(diamond, positions, pool))
    pol_account = run.scalar(diamond, "protocolPolCustodyAccount(bytes32)(bytes32)", pool)

    def state():
        backing, custody = backing_state(run, basket_id, assets)
        return dict(status=int(run.scalar(diamond, STATUS, basket_id)), progress=run.call(diamond, PROGRESS, basket_id),
                    supply=int(run.scalar(token, SUPPLY)), backing=backing, custody=custody,
                    treasury=tuple(int(run.scalar(diamond, TREASURY, asset)) for asset in assets),
                    positions=(run.scalar(diamond, POL_POSITION, position), run.scalar(diamond, positions, untouched)),
                    liquidity=tuple(int(run.scalar(run.state_view, LIQUIDITY, key)) for key in (pool, untouched)),
                    registrations=tuple(run.scalar(diamond, POOL, key) for key in (pool, untouched)),
                    pol=tuple(int(run.scalar(diamond, RESERVED, pol_account, asset)) for asset in (token, assets[0])))

    def needed(supply):
        return tuple((bundle * supply + UNIT - 1) // UNIT for bundle in bundles)

    seeded = state()
    completed, shares, debits = seeded["progress"]
    require(seeded["status"] == 3 and int(completed) == 1 and int(shares) == seeded["supply"] > 0
            and seeded["positions"][0][-1] and seeded["positions"][1] == []
            and seeded["liquidity"][0] > 0 == seeded["liquidity"][1]
            and tuple(int(view[2]) for view in seeded["registrations"]) == (1, 0),
            "staged basket did not seed exactly its first pool and open its POL")
    pay = tuple(old - new for old, new in zip(before_debit, balances(run, assets, safe)))
    pool_delta = tuple(new - old for old, new in zip(manager_before, balances(run, assets, run.pool_manager)))
    required = needed(seeded["supply"])
    primary_fees = needed(2)
    require(tuple(map(int, debits)) == pay == (
                required[0] + primary_fees[0] + pool_delta[0] + seeded["pol"][1], required[1] + primary_fees[1])
            and tuple(new - old for old, new in zip(treasury_before, seeded["treasury"])) == primary_fees
            and pool_delta[0] > 0 == pool_delta[1] and seeded["backing"] == seeded["custody"] == required,
            "staged launch progress does not reconcile payer debits, backing, mint fees and seed")
    fees = "feeSharesFor(uint256,bool,uint256)(uint256)"
    for mint, at_lowest, at_highest in ((True, 1, 2), (False, 3, 4)):
        require([int(run.scalar(diamond, fees, basket_id, mint, shares)) for shares in (9, 10, 99, 100)]
                == [0, at_lowest, at_lowest, at_highest], "basket fee tiers did not change at configured thresholds")

    require(int(run.scalar(diamond, HOLDER_SHARE, basket_id)) == 10000, "fresh basket default staker fee share drift")
    run.govern(None, "setBasketMintRedemptionStakerShareBps(uint256,uint16)", basket_id, 4300)
    require(int(run.scalar(diamond, HOLDER_SHARE, basket_id)) == 4300, "basket staker fee share update missing")

    receipt = run.govern(CANCEL, CANCEL_BASKET, basket_id)
    cancelled = state()
    require(cancelled == dict(seeded, status=2)
            and list(event_words(receipt, diamond, "BasketLaunchCancelled(uint256)", [hex(basket_id)], 0)) == [[]],
            "partial basket cancellation must transition to ExitOnly and preserve its launch balances")
    reject(run, "lifecycle-basket-cancel-replay", (basket_id,), (), state)
    # Supply the second batch's original terms and activation payment.
    continuation = data(CONTINUE_BASKET, basket_id, pools, caps, deadline, 1)
    run.safe("lifecycle-basket-cancel-continue-denied", [diamond], [continuation], values=[activation_fee],
             case_target=diamond, case_data=continuation, error=data("InvalidBasketLaunchState()"),
             exact_error=True, rollback_state=state)

    receipt = run.govern("lifecycle-basket-cancel-pol-close", CLOSE_POL, position, 0, 0, run.deadline())
    [returns] = list(event_words(receipt, diamond, "ProtocolPolPositionClosed(bytes32,uint256,uint256,uint256)",
                                 [pool, hex(position)], 2))
    if keys[0][0].lower() != token.lower():
        returns.reverse()
    closed = state()
    require(closed["liquidity"] == (0, 0) and not closed["positions"][0][-1]
            and closed["positions"][1] == [] and closed["progress"] == cancelled["progress"]
            and all(amount > 0 for amount in returns)
            and tuple(new - old for old, new in zip(cancelled["pol"], closed["pol"])) == tuple(returns),
            "closing cancelled-basket POL did not credit actual recovered amounts")

    require(not run.scalar(diamond, UNWOUND, basket_id, assets[0]), "cancelled basket was already unwound")
    receipt = run.send("lifecycle-basket-cancel-unwind", diamond, data(UNWIND_BASKET, basket_id, assets[0]))
    released, burned = closed["pol"][1], closed["pol"][0]
    require(list(event_words(receipt, diamond, "BasketLiquidityUnwound(uint256,address,bytes32,uint256,uint256)",
                             [hex(basket_id), assets[0], pool], 2)) == [[released, burned]] and burned > 0,
            "cancelled basket unwind did not release and burn its actual POL amounts")
    final = state()
    dust = final["supply"]
    paired_dust = balances(run, assets, run.pool_manager)[0] - manager_before[0]
    require(closed["supply"] - burned == dust == balances(run, (token,), run.pool_manager)[0]
            and 0 <= dust <= 1 and 0 <= paired_dust <= 1
            and final["backing"] == final["custody"] == needed(dust)
            and final["status"] == 2 and final["progress"] == cancelled["progress"]
            and final["pol"] == (0, 0) and final["liquidity"] == (0, 0)
            and run.scalar(diamond, UNWOUND, basket_id, assets[0]) and int(final["registrations"][1][2]) == 0,
            "cancelled basket unwind did not preserve progress, isolate the untouched pool and retain backing for dust")
    backing_delta = tuple(old - new for old, new in zip(closed["backing"], final["backing"]))
    require(tuple(new - old for old, new in zip(closed["treasury"], final["treasury"]))
            == (released + backing_delta[0], backing_delta[1]) and pay == (
                released + backing_delta[0] + final["backing"][0] + paired_dust + primary_fees[0],
                backing_delta[1] + final["backing"][1] + primary_fees[1]),
            "cancelled basket launch debits do not reconcile treasury credits, retained backing and rounding dust")


def reject_exit_quarantine(run, basket_id, token, assets):
    diamond, guardian = run.diamond, run.bob
    previous = run.scalar(diamond, "guardian()(address)")
    if previous.lower() != guardian.lower():
        run.govern(None, "setGuardian(address)", guardian)

    def state():
        backing, custody = backing_state(run, basket_id, assets)
        return dict(guardian=run.scalar(diamond, "guardian()(address)"),
                    status=int(run.scalar(diamond, STATUS, basket_id)), supply=int(run.scalar(token, SUPPLY)),
                    backing=backing, custody=custody, holder=balances(run, (token, *assets), run.alice))

    before = state()
    require(before["guardian"].lower() == guardian.lower() and before["status"] == 2
            and before["holder"][0] > 0 and all(before["backing"]),
            "quarantine rejection needs the actual guardian and a funded exit-only basket")
    reject(run, "lifecycle-basket-exit-quarantine-denied", (basket_id,), (basket_id, 2), state,
           target=diamond, sender=guardian)
    if previous.lower() != guardian.lower():
        run.govern(None, "setGuardian(address)", previous)


def redeem_exit_only(run, basket_id, token, assets, shares):
    diamond, holder = run.diamond, run.alice
    quote = tuple(map(int, run.scalar(diamond, "quoteRedeem(uint256,uint256)(uint256[])", basket_id, shares)))
    before = balances(run, (token, *assets), holder)
    supply = int(run.scalar(token, SUPPLY))
    backing, reserved = backing_state(run, basket_id, assets)
    require(int(run.scalar(diamond, STATUS, basket_id)) == 2 and all(quote) and before[0] >= shares
            and backing == reserved, "exit-only redemption needs real holder shares and backed output")
    receipt = run.send("basket-exit-redeem", diamond,
                       data("redeem(uint256,uint256,address,bytes)", basket_id, shares, holder, pack_amounts_hex(quote)))
    after = balances(run, (token, *assets), holder)
    final, final_reserved = backing_state(run, basket_id, assets)
    require(tuple(new - old for old, new in zip(before, after)) == (-shares, *quote)
            and int(run.scalar(token, SUPPLY)) == supply - shares
            and final == final_reserved == tuple(old - amount for old, amount in zip(backing, quote))
            and list(event_words(receipt, diamond, "BasketRedeemed(uint256,address,address,uint256)",
                                 [hex(basket_id), holder, holder], 1)) == [[shares]],
            "exit-only redemption did not burn shares and pay both backed constituents")


def create_conversion_after_pause(run, basket_id, token, assets, quote, pool, deadline):
    diamond, safe = run.diamond, run.owner
    treasury = run.scalar(diamond, "treasury()(address)")
    previous_fee = int(run.scalar(diamond, CREATION_FEE))
    fee = previous_fee or 1
    if fee != previous_fee:
        run.govern(None, "setPoolCreationFee(uint256)", fee)
    baseline = int(run.scalar(diamond, PAUSED_ACTIONS))
    require(baseline & PAUSE_LIQUIDITY == 0, "conversion test needs active liquidity before pause")
    payload = data(CREATE_CONVERSION, basket_id, quote, fee, deadline)

    def accounting():
        backing, reservation = backing_state(run, basket_id, assets)
        return dict(fees=(int(run.scalar(diamond, CREATION_FEE)),
                          *[int(run.rpc("eth_getBalance", [account, "latest"]), 16)
                            for account in (safe, treasury, diamond)]),
                    supply=int(run.scalar(token, SUPPLY)), backing=backing, custody=reservation,
                    slot=run.call(run.state_view, SLOT, pool))

    def paused_state():
        trace = run.rpc("debug_traceCall", [dict(to=diamond, data=data("basketConversionMarket(bytes32)", pool)),
                                           "latest", {"tracer": "callTracer"}])
        registry = trace.get("output", "").lower()
        require(trace.get("error") and registry == data("InvalidBasketMarket(bytes32)", pool),
                "paused conversion market unexpectedly registered")
        return dict(accounting(), pause=int(run.scalar(diamond, PAUSED_ACTIONS)), registry=registry)

    run.govern(None, "pause(uint256)", PAUSE_LIQUIDITY)
    before = accounting()
    require(int(run.scalar(diamond, PAUSED_ACTIONS)) == baseline | PAUSE_LIQUIDITY
            and int(before["slot"][0]) == 0 and before["fees"][1] >= fee,
            "conversion rejection requires the paused action, an uninitialized pool, and payable funds")
    run.safe("lifecycle-conversion-create-paused", [diamond], [payload], values=[fee],
             case_target=diamond, case_data=payload, error=data("ConversionCreationPaused()"),
             exact_error=True, rollback_state=paused_state)
    run.govern(None, "unpause(uint256)", PAUSE_LIQUIDITY)
    require(int(run.scalar(diamond, PAUSED_ACTIONS)) == baseline and accounting() == before,
            "resuming liquidity unexpectedly changed conversion fees, backing or pool state")
    receipt = run.safe("conversion-market", [diamond], [payload], values=[fee], case_target=diamond, case_data=payload)
    after = accounting()
    require(after["fees"] == (fee, before["fees"][1] - fee, before["fees"][2] + fee, before["fees"][3])
            and int(after["slot"][0]) == Q96 and all(after[key] == before[key] for key in ("supply", "backing", "custody")),
            "conversion retry did not initialize the pool, pay one fee, and preserve basket backing")
    if fee != previous_fee:
        run.govern(None, "setPoolCreationFee(uint256)", previous_fee)
    return receipt
