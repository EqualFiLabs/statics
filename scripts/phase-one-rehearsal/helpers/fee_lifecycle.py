"""Check fee policy and public revenue on the funded General V2 market."""
from execution_evidence import require
from lifecycle_outcomes import ERC20_ALLOWANCE, LIQUIDITY_INPUT_CAP
from phase_two_runtime import FEE_ACCOUNT, OWNER, POOL, RESERVED, REVENUE, UNFUNDED, data, event_words

FEE_RATE = "defaultProtocolPoolFeeRate"
ALLOCATION = "generalFeeAllocation"
POOL_RATE = "protocolPoolFeeRate(bytes32)((uint16,uint16,bool))"
POOL_POL = "protocolPolFundingConfig(bytes32)(bool,bool,uint16)"
SET_POOL_POL = "setProtocolPoolPolShare(bytes32,uint16)"
CLEAR_POOL_POL = "clearProtocolPoolPolShare(bytes32)"
OUTSTANDING = "outstandingGlobalRewardLiability(address)(uint256)"
ACCRUAL = "canAccrueStakerRewards(address)(bool)"
RESTRICTED = "rewardRestricted(address)(bool)"
NONCE = "rewardRestrictionNonce(address)(uint64)"
RESTRICTION_TIME = "rewardRestrictionTimestamp(address,uint64)(uint40)"
GLOBAL_PENDING = "pendingRewards(uint256,address[])(uint256[])"
TOTAL_STAKE = "totalStaked()(uint256)"
GLOBAL_RESERVED = "globalReservedByToken(address)(uint256)"
MAINTENANCE = "protocolPoolMaintenanceConfig()((uint16))"
SET_MAINTENANCE = "setProtocolPoolMaintenanceConfig((uint16))"
FEE_SETTLED = "ProtocolPoolRevenueSettled(bytes32,address,address,uint256,uint256)"
FEE_ACCRUED = "SwapLegFeeAccrued(bytes32,address,bool," + ",".join(["uint256"] * 7) + ")"

TRADE = 10**17
LATE_STAKE = 10**18
BPS = 10_000
PIPS = 1_000_000
DEFAULT_RATE = (3000, 4000)
OVERRIDE_RATE = (1000, 2000)
GENERAL_ALLOCATION = (3000, 4000, 2500)
CAPPED_ALLOCATION = (0, 9000, 500)

FEES = (
    "fees-legacy-default", "fees-legacy-allocation", "fees-legacy-default-restore",
    "fees-legacy-allocation-restore", "fees-pool-override", "fees-default", "fees-override-swap",
    "fees-clear-rate", "fees-allocation", "fees-default-swap", "fees-zero-pol", "fees-zero-pol-swap",
    "fees-clear-pol", "fees-restored-pol-swap", "fees-pol-override", "fees-cap-allocation",
    "fees-capped-pol-swap", "fees-clear-capped-pol", "fees-restore-policy-allocation",
    "fees-restrict-reward", "fees-restricted-swap", "fees-unrestrict-reward", "fees-resumed-swap",
    "fees-late-opt-in", "fees-late-stake", "fees-late-unstake", "fees-default-restore",
    "fees-allocation-restore",
)


def hook_fee_state(cycle, token):
    def hook(signature, *args):
        return cycle.run.scalar(cycle.hook, signature, *args)

    basket, pool_staker, creator, treasury = map(int, hook(REVENUE, cycle.pool, token))
    require(basket == pool_staker == 0, "General V2 unexpectedly holds pool-level staker fees")
    source = cycle.run.reward_source_state(cycle.hook, token)
    return (
        int(hook("pendingProtocolPol(bytes32,address)(uint256)", cycle.pool, token)),
        source["pending"], cycle.amount(UNFUNDED, token), cycle.amount(OUTSTANDING, token), creator, treasury,
        source["liability"], source["claims"],
    )


def swap_and_check(cycle, label, direction, rates, shares, restricted=None):
    run = cycle.run
    trader_before = cycle.balances(run.alice)
    before = [hook_fee_state(cycle, token) for token in cycle.assets]
    receipt = run.swap(label, cycle.key, direction, -TRADE)
    trader_after = cycle.balances(run.alice)
    for index, token in enumerate(cycle.assets):
        specified = direction == (index == 0)
        indexed = [cycle.pool, token, hex(int(specified))]
        rows = list(event_words(receipt, cycle.hook, FEE_ACCRUED, indexed, 7))
        wrong_leg = [cycle.pool, token, hex(int(not specified))]
        require(len(rows) == 1 and not list(event_words(receipt, cycle.hook, FEE_ACCRUED, wrong_leg, 7)),
                f"{label} requires one fee event for each correct swap leg")
        realized, charged, pol, basket, staker, creator, treasury = rows[0]
        rate = rates[0 if specified else 1]
        wallet_delta = trader_after[index] - trader_before[index]
        require(charged == (realized * rate + PIPS - 1) // PIPS and 0 < charged < realized
                and (realized == TRADE and wallet_delta == -TRADE if specified
                     else wallet_delta == realized - charged),
                f"{label} fee rate or realized trader settlement mismatch")
        expected_pol = charged * shares[0] // BPS
        expected_staker = 0 if token == restricted else charged * shares[1] // BPS
        expected_creator = charged * 500 // BPS
        require((pol, basket, staker, creator, treasury) == (
            expected_pol, 0, expected_staker, expected_creator, charged - expected_pol - expected_staker - expected_creator,
        ), f"{label} fee allocation mismatch")
        deltas = tuple(current - prior for current, prior in zip(hook_fee_state(cycle, token), before[index]))
        require(deltas[:6] == (pol, staker, staker, staker, creator, treasury),
                f"{label} fee credits or global reward books disagree with the receipt")
        require(deltas[6:] == (charged, charged),
                f"{label} hook claim liability or PoolManager inventory disagrees with the receipt")


def verify_public_rewards(cycle):
    require(cycle.amount("rewardEligibilityDelay()(uint256)") == 86400
            and cycle.amount("rewardEligibilityBucketSize()(uint256)") == 3600,
            "public reward eligibility delay or bucket size drift")
    cycle.send(None, "checkpointRewardAssets(address[])", cycle.assets, sender=cycle.run.liquidator)
    for token in cycle.assets:
        require(cycle.view(ACCRUAL, token) and not cycle.view("rewardBookNeedsCheckpoint(address)(bool)", token),
                "public reward book must have eligible stake after its checkpoint")
        require(cycle.amount("unreservedBalance(address)(uint256)", token)
                == cycle.balance(token, cycle.run.diamond) - cycle.amount(GLOBAL_RESERVED, token),
                "public pool custody does not reconcile reserved and unreserved balances")


def check_restriction(cycle):
    run = cycle.run
    token = cycle.assets[0]
    nonce = cycle.amount(NONCE, token)
    old_first_restriction = cycle.amount(RESTRICTION_TIME, token, 0)
    before = cycle.global_rewards()[0]
    before_time = cycle.now()
    run.govern("fees-restrict-reward", "addRewardRestriction(address)", token)
    first_restriction = cycle.amount(RESTRICTION_TIME, token, 0)
    require(cycle.view(RESTRICTED, token) and not cycle.view(ACCRUAL, token)
            and cycle.amount(NONCE, token) == nonce + 1
            and (first_restriction == old_first_restriction if old_first_restriction
                 else before_time <= first_restriction <= cycle.now()),
            "public reward restriction was not recorded")
    swap_and_check(cycle, "fees-restricted-swap", False, DEFAULT_RATE, GENERAL_ALLOCATION, restricted=token)
    require(cycle.global_rewards()[0] == before, "restricted swap changed the mature staker's prior entitlement")
    run.govern("fees-unrestrict-reward", "removeRewardRestriction(address)", token)
    require(not cycle.view(RESTRICTED, token) and cycle.view(ACCRUAL, token), "public reward eligibility did not resume")
    swap_and_check(cycle, "fees-resumed-swap", True, DEFAULT_RATE, GENERAL_ALLOCATION)
    require(cycle.global_rewards()[0] > before, "resumed swap did not increase the mature staker's entitlement")


def check_late_staker(cycle):
    run = cycle.run
    # Handover transfers two empty positions to Bob. Leave the last one for the configuration rehearsal.
    position = cycle.amount("nextPositionId()(uint256)") - 2
    closable = "isPositionClosable(uint256)(bool)"
    require(cycle.view(OWNER, position).lower() == run.bob.lower() and cycle.view(closable, position),
            "late staker needs Bob's first empty position from handover")
    mature = cycle.global_rewards()
    stake = cycle.amount(TOTAL_STAKE)
    wallets = [cycle.balance(run.statics, account) for account in (run.alice, run.bob)]
    liabilities = [cycle.amount(UNFUNDED, token) for token in cycle.assets]
    allowance = int(run.scalar(run.statics, ERC20_ALLOWANCE, run.bob, run.diamond))
    require(allowance == LIQUIDITY_INPUT_CAP, "late stake requires Bob's existing liquidity approval")
    run.send(None, run.statics, data("transfer(address,uint256)", run.bob, LATE_STAKE), sender=run.alice)
    run.approve(run.statics, run.diamond, sender=run.bob, amount=allowance + LATE_STAKE)
    cycle.send("fees-late-opt-in", "optInRewardAssets(uint256,address[])", position, cycle.assets, sender=run.bob)
    cycle.send("fees-late-stake", "stake(uint256,uint256)", position, LATE_STAKE, sender=run.bob)
    require(int(run.scalar(run.statics, ERC20_ALLOWANCE, run.bob, run.diamond)) == allowance,
            "late stake spent Bob's existing liquidity allowance")
    require(cycle.amount(TOTAL_STAKE) == stake + LATE_STAKE
            and cycle.balance(run.statics, run.alice) == wallets[0] - LATE_STAKE
            and list(map(int, cycle.view(GLOBAL_PENDING, position, cycle.assets))) == [0, 0]
            and cycle.global_rewards() == mature,
            "late stake did not preserve the mature staker's historical fee entitlement")
    cycle.send("fees-late-unstake", "unstake(uint256,uint256,address)", position, LATE_STAKE, run.alice, sender=run.bob)
    require(cycle.amount(TOTAL_STAKE) == stake and cycle.view(closable, position)
            and [cycle.balance(run.statics, account) for account in (run.alice, run.bob)] == wallets
            and not cycle.view("positionRewardAssets(uint256)(address[])", position)
            and cycle.global_rewards() == mature
            and [cycle.amount(UNFUNDED, token) for token in cycle.assets] == liabilities,
            "late stake exit changed principal or preexisting fee liabilities")


def check_legacy_policy(cycle, default, allocation):
    run = cycle.run
    hook = run.legacy_hook
    rate_view = FEE_RATE + "(address)((uint16,uint16))"
    allocation_view = ALLOCATION + "(address)((uint16,uint16,uint16))"
    legacy_rate = tuple(map(int, cycle.view(rate_view, hook)))
    legacy_allocation = tuple(map(int, cycle.view(allocation_view, hook)))
    new_rate = DEFAULT_RATE if legacy_rate != DEFAULT_RATE else OVERRIDE_RATE
    new_allocation = GENERAL_ALLOCATION if legacy_allocation != GENERAL_ALLOCATION else CAPPED_ALLOCATION
    run.govern("fees-legacy-default", "setDefaultProtocolPoolFeeRate(address,(uint16,uint16))", hook, new_rate)
    run.govern("fees-legacy-allocation", "setGeneralFeeAllocation(address,(uint16,uint16,uint16))", hook, new_allocation)
    require(tuple(cycle.view(rate_view, hook)) == new_rate and tuple(cycle.view(allocation_view, hook)) == new_allocation
            and tuple(cycle.view(rate_view, cycle.hook)) == default
            and tuple(cycle.view(allocation_view, cycle.hook)) == allocation,
            "targeted General V1 fee policy update changed the General V2 profile or did not apply")
    run.govern("fees-legacy-default-restore", "setDefaultProtocolPoolFeeRate(address,(uint16,uint16))", hook, legacy_rate)
    run.govern("fees-legacy-allocation-restore", "setGeneralFeeAllocation(address,(uint16,uint16,uint16))",
               hook, legacy_allocation)
    require(tuple(cycle.view(rate_view, hook)) == legacy_rate and tuple(cycle.view(allocation_view, hook)) == legacy_allocation,
            "General V1 fee policy was not restored")
    return legacy_rate, legacy_allocation


def exercise(cycle):
    run, pool = cycle.run, cycle.pool
    rate_view = FEE_RATE + "()((uint16,uint16))"
    alloc_view = ALLOCATION + "()((uint16,uint16,uint16))"
    default = tuple(map(int, cycle.view(rate_view)))
    allocation = tuple(map(int, cycle.view(alloc_view)))
    require(tuple(run.call(run.diamond, POOL_POL, pool)) == (True, False, 0),
            "fee scenario requires an activated pool without a POL override")
    verify_public_rewards(cycle)
    legacy_rate, legacy_allocation = check_legacy_policy(cycle, default, allocation)

    run.govern("fees-pool-override", "setProtocolPoolFeeRate(bytes32,(uint16,uint16))", pool, OVERRIDE_RATE)
    run.govern("fees-default", "setDefaultProtocolPoolFeeRate((uint16,uint16))", DEFAULT_RATE)
    require(tuple(cycle.view(rate_view)) == DEFAULT_RATE and tuple(cycle.view(POOL_RATE, pool)) == (*OVERRIDE_RATE, True),
            "pool fee override did not take precedence over the General V2 default")
    swap_and_check(cycle, "fees-override-swap", True, OVERRIDE_RATE, allocation)
    run.govern("fees-clear-rate", "clearProtocolPoolFeeRate(bytes32)", pool)
    require(tuple(cycle.view(POOL_RATE, pool)) == (*DEFAULT_RATE, False), "cleared pool rate did not inherit the default")

    run.govern("fees-allocation", "setGeneralFeeAllocation((uint16,uint16,uint16))", GENERAL_ALLOCATION)
    require(tuple(cycle.view(alloc_view)) == GENERAL_ALLOCATION
            and tuple(cycle.view(FEE_RATE + "(address)((uint16,uint16))", run.legacy_hook)) == legacy_rate
            and tuple(cycle.view(ALLOCATION + "(address)((uint16,uint16,uint16))", run.legacy_hook)) == legacy_allocation,
            "General V2 profile update changed the General V1 policy or did not apply")
    swap_and_check(cycle, "fees-default-swap", False, DEFAULT_RATE, GENERAL_ALLOCATION)
    run.govern("fees-zero-pol", SET_POOL_POL, pool, 0)
    require(tuple(run.call(run.diamond, POOL_POL, pool)) == (True, True, 0), "zero POL override was not recorded")
    swap_and_check(cycle, "fees-zero-pol-swap", True, DEFAULT_RATE, (0, GENERAL_ALLOCATION[1]))
    run.govern("fees-clear-pol", CLEAR_POOL_POL, pool)
    swap_and_check(cycle, "fees-restored-pol-swap", False, DEFAULT_RATE, GENERAL_ALLOCATION)

    run.govern("fees-pol-override", SET_POOL_POL, pool, 5000)
    run.govern("fees-cap-allocation", "setGeneralFeeAllocation((uint16,uint16,uint16))", CAPPED_ALLOCATION)
    require(tuple(cycle.view(POOL, pool)[7:10]) == (True, True, 500)
            and tuple(run.call(run.diamond, POOL_POL, pool)) == (True, True, 5000),
            "effective POL share did not cap at the current POL plus Treasury allocation")
    swap_and_check(cycle, "fees-capped-pol-swap", True, DEFAULT_RATE, (500, CAPPED_ALLOCATION[1]))
    run.govern("fees-clear-capped-pol", CLEAR_POOL_POL, pool)
    run.govern("fees-restore-policy-allocation", "setGeneralFeeAllocation((uint16,uint16,uint16))", GENERAL_ALLOCATION)
    check_restriction(cycle)
    check_late_staker(cycle)

    run.govern("fees-default-restore", "setDefaultProtocolPoolFeeRate((uint16,uint16))", default)
    run.govern("fees-allocation-restore", "setGeneralFeeAllocation((uint16,uint16,uint16))", allocation)
    require(tuple(cycle.view(rate_view)) == default and tuple(cycle.view(alloc_view)) == allocation
            and tuple(cycle.view(POOL_RATE, pool)) == (*default, False)
            and tuple(run.call(run.diamond, POOL_POL, pool)) == (True, False, 0),
            "General V2 defaults or absence of overrides did not reconcile")


def settle_revenue(cycle, label, token):
    run = cycle.run
    caller = run.liquidator
    pending = tuple(map(int, run.scalar(cycle.hook, REVENUE, cycle.pool, token)))
    basket, staker, creator, treasury = pending
    require(basket == staker == 0 and min(creator, treasury) > 0, "expected General V2 creator and Treasury fees")
    original_rate = int(cycle.view(MAINTENANCE)[0])
    tip_rate = original_rate or 100
    tip = treasury * tip_rate // BPS
    require(tip > 0, "maintenance tip rounds to zero")
    if not original_rate:
        run.govern(None, SET_MAINTENANCE, (tip_rate,))
    treasury_before = cycle.amount("treasuryAccrued(address)(uint256)", token)
    creator_before = cycle.creator_credit(token)
    unfunded_before = cycle.amount(UNFUNDED, token)
    fee_account = cycle.view(FEE_ACCOUNT)
    held_before = cycle.amount(RESERVED, fee_account, token)
    wallet_before = cycle.balance(token, caller)
    receipt = cycle.send(label, "settleProtocolPoolRevenue(bytes32,address)", cycle.pool, token, sender=caller)
    require(list(event_words(receipt, run.diamond, FEE_SETTLED, [cycle.pool, token, caller], 2)) == [[sum(pending), tip]]
            and cycle.balance(token, caller) - wallet_before == tip
            and cycle.creator_credit(token) - creator_before == creator
            and cycle.amount("treasuryAccrued(address)(uint256)", token) - treasury_before == treasury - tip
            and cycle.amount(RESERVED, fee_account, token) - held_before == sum(pending) - tip
            and cycle.amount(UNFUNDED, token) == unfunded_before
            and tuple(map(int, run.scalar(cycle.hook, REVENUE, cycle.pool, token))) == (0, 0, 0, 0),
            f"{label} did not reconcile gross public revenue, maintenance tip, and fee custody")
    if not original_rate:
        run.govern(None, SET_MAINTENANCE, (original_rate,))
        require(int(cycle.view(MAINTENANCE)[0]) == original_rate, "maintenance tip was not restored")
    return receipt


def check_zero_public_settlement(cycle, token):
    run = cycle.run
    account = cycle.view(FEE_ACCOUNT)

    def state():
        return dict(source=run.reward_source_state(cycle.hook, token), unfunded=cycle.amount(UNFUNDED, token),
                    funded=cycle.amount("fundedGlobalRewards(address)(uint256)", token),
                    feeCustody=cycle.amount(RESERVED, account, token),
                    globalReserve=cycle.amount(GLOBAL_RESERVED, token), diamond=cycle.balance(token, run.diamond))

    before = state()
    require(before["source"]["pending"] > 0 and before["unfunded"] > 0,
            "zero public settlement must leave a real pending liability untouched")
    receipt = cycle.send("accounting-public-settlement-zero", "settlePublicSwapRewards(address,uint256)",
                         token, 0, sender=run.liquidator)
    require(not receipt["logs"] and state() == before, "zero public settlement moved pending fees or reward books")
