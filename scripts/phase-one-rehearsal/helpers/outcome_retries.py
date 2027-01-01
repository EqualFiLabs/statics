"""Qualify rollback, retry and settlement effects in the combined Phase 2 rehearsal."""

from eth_abi import decode, encode

from accounting_outcomes import TRANSFER_FROM
from configuration_lifecycle import check_create_stake_progress
from coverage_markets import FORFEITED
from credit_composition_lifecycle import check_flash_repayment_progress
from credit_evidence import REAL_POOL_MANAGER
from execution_evidence import calls, require
from native_lifecycle import (
    CLAIM_TRANSFER, HOOK_POL_SETTLED, MOVEMENT, POL_SETTLED, REBALANCE, check_rebalance_rejection,
)
from outcome_validation import input_args, ordered, same_call, signature_types, transfers
from packed_amounts import unpack_amounts
from phase_two_runtime import KEY, ZERO, event_words, keccak, swap_leg_fees
from selector_evidence import _frame_at, _verify_abi, selector


NATIVE_OPENING_SWAPS = ("native-swap-in-eth", "native-swap-in-statics",
                        "native-swap-out-statics", "native-swap-out-eth")
NATIVE_BETWEEN_SWAPS = ("native-pol-between-eth", "native-pol-between-statics")
NATIVE_POL_STAGES = tuple(
    tuple(f"native-pol-{stage}-{asset}" for asset in ("eth", "statics"))
    for stage in ("partial", "settle", "replay")
)

STATICS_FORFEIT_CASES = tuple(f"coverage-statics-forfeit-{stage}" for stage in
                             ("exit", "weth-claim", "lp", "close", "before-maturity", "maturity"))


STAKING_SCOPE = "stake totalStake allocation stakingCustody globalReserve wallet diamond pendingGlobal"
RETRY_ROLLBACK_FIELDS = {
    "accounting-flash-late-repayment": "basket assetOrder assets",
    "accounting-create-stake-restricted": "position ownerIndex principal allowance rewardPolicy fee",
    "native-lp-rebalance-underfunded":
        "leg binding posmOwner posmLiquidity nextPosm nextBinding position positionOwner pool weight gauge "
        "boundaries streams rewardCustody holdings wallet approvals",
    **dict.fromkeys(("accounting-funding-share-stale", "accounting-funding-duration-too-long"),
                    "wallet diamond allowance lpCustody allocatorCustody globalReserve lpStream allocatorStream"),
    "accounting-lp-late-minimum": "custody claimable lpLeg lpStreams",
    "accounting-global-late-minimum": "custody claimable rewardBooks stake",
    "accounting-allocation-cooldown": STAKING_SCOPE + " weight reserve allocatorStream lpStreams",
    "accounting-unstake-locked": STAKING_SCOPE,
    "accounting-position-unresolved": "position owner ownerIndex lpLeg lpStreams wallet",
    "accounting-surplus-unpaid": "gauge stream rewardCustody feeCustody treasury diamond globalReserve lpLeg",
    **dict.fromkeys(("accounting-decrease-entire", "accounting-exit-minimum"),
                    "leg gauge streams binding posmOwner posmLiquidity poolLiquidity holdings approvals"),
    "accounting-pol-replacement-max":
        "inventory ids position posmOwner posmLiquidity binding poolLiquidity holdings wethSupply treasury approvals",
    **dict.fromkeys(("accounting-decommission-not-started", "accounting-decommission-active-pol",
                     "accounting-decommission-finalized"),
                    "pool polIds polPosition polCustody feeCustody treasury hookRevenue pendingPol diamond globalReserve"),
    **dict.fromkeys(("lifecycle-basket-cancel-replay", "lifecycle-basket-cancel-continue-denied"),
                    "status progress supply backing custody treasury positions liquidity registrations pol"),
    "lifecycle-basket-exit-quarantine-denied": "guardian status supply backing custody holder",
    "lifecycle-conversion-create-paused": "pause fees registry slot supply backing custody",
    **dict.fromkeys(("lifecycle-venue-cancelled-creator-denied", "lifecycle-venue-former-recipient-denied",
                     "lifecycle-venue-stale-controller-denied"), "venue creator economics revenue"),
    "lifecycle-genesis-accrue-not-ready": "ready integration distributor consumer pending weight books custody receiver",
    **dict.fromkeys(("lifecycle-genesis-register-unbound", "lifecycle-genesis-register-replay"),
                    "ready integration protocol owner enrollment pending rewards custody"),
    "lifecycle-genesis-position-transfer-locked": "positionOwner ownerIndices links locks stake custody entitlement",
}


def check_retry_scope(name, state):
    required = set(RETRY_ROLLBACK_FIELDS[name].split())
    scoped = state["before"].get("caseState")
    require(isinstance(scoped, dict) and required <= scoped.keys()
            and all(scoped[key] is not None and scoped[key] not in ({}, [])
                    for key in required - ({"ownerIndex"} if name == "accounting-create-stake-restricted" else set()))
            and (name != "accounting-create-stake-restricted" or isinstance(scoped["ownerIndex"], list)),
            "lifecycle case lacks its scoped observations: " + name)


class RetryEvidence:
    def __init__(self, rows, labels, samples):
        self.rows = rows
        self.labels = labels
        self.samples = samples

    def args(self, name):
        return input_args(self.labels[name][0], self.rows[name]["calldata"])

    def follows(self, *names, same_sender=True):
        ordered(self.rows, *names)
        require(not same_sender or len({self.rows[name]["sender"].lower() for name in names}) == 1,
                "lifecycle retry changed caller: " + names[0])
        return tuple(self.args(name) for name in names)

    def timestamp(self, name):
        return int(self.samples[name]["block"]["timestamp"], 16)

    def logs(self, name, signature, types, *indexed):
        """Match an event on the qualified target. None binds a topic from the receipt."""
        emitter = self.rows[name]["to"].lower()
        topic = "0x" + keccak(signature.encode()).hex()
        expected = [None if value is None else int(value, 16) if isinstance(value, str) else
                    int.from_bytes(value, "big") if isinstance(value, bytes) else value for value in indexed]
        found = []
        for log in self.samples[name]["receipt"]["logs"]:
            if log["address"].lower() != emitter or not log["topics"] or log["topics"][0].lower() != topic:
                continue
            actual = [int(value, 16) for value in log["topics"][1:]]
            require(len(actual) == len(expected), "wrong indexed lifecycle event layout: " + name)
            if all(want is None or got == want for want, got in zip(expected, actual)):
                encoded = log["data"][2:]
                _verify_abi(types, encoded)
                found.append((actual, decode(types, bytes.fromhex(encoded))))
        return found

    def one(self, name, signature, types, *indexed):
        logs = self.logs(name, signature, types, *indexed)
        require(len(logs) == 1, "missing or duplicate lifecycle effect: " + name)
        return logs[0]

    def paid(self, name, asset, receiver, amount):
        receipt = self.samples[name]["receipt"]
        require(amount > 0 and transfers(receipt, asset, self.rows[name]["to"], receiver) == [amount],
                "lifecycle payout did not transfer the exact amount: " + name)

    def call(self, name):
        return _frame_at(self.samples[name]["trace"], self.rows[name]["callPath"])[0]

    def error_args(self, name):
        signature = self.labels[name][1]
        return input_args(signature, self.call(name)["output"])

    def successful_calls(self, name, target, signature):
        core = self.rows[name]["to"].lower()
        return [input_args(signature, call["input"]) for _, call, _ in calls(self.call(name))
                if call.get("type") == "CALL" and call.get("from", "").lower() == core
                and call.get("to", "").lower() == target and not call.get("error")
                and call.get("input", "")[:10] == selector(signature)]


def _matched_retry(book, rejected, retried):
    same_call(book.rows, rejected, retried)
    rejected_call, retried_call = (book.call(name) for name in (rejected, retried))
    calls_match = int(rejected_call.get("value", "0x0"), 16) == int(retried_call.get("value", "0x0"), 16)
    before, after = (book.samples[name]["transaction"] for name in (rejected, retried))
    require(calls_match and all(before[key].lower() == after[key].lower() for key in ("from", "to", "input"))
            and int(before["value"], 16) == int(after["value"], 16),
            "outcome retry changed value or outer transaction call: " + rejected)
    return rejected_call


def _check_basket_flash_retry(book, state):
    rejected, retried = "accounting-flash-late-repayment", "composition-flash-basket"
    frame = _matched_retry(book, rejected, retried)
    basket, shares, actor, callback = book.args(rejected)
    core = book.rows[rejected]["to"].lower()
    ordered = state["assetOrder"]
    assets = state["assets"]
    require(basket == state["basket"] and shares > 0 and callback == b""
            and actor == frame["from"].lower() and len(ordered) == len(assets) >= 2
            and set(ordered) == set(assets) and all(entry["allowance"] == 0 for entry in assets.values()),
            "basket flash does not bind the recorded borrower and ordered assets")
    quotes = [(asset, assets[asset]["principal"], assets[asset]["fee"]) for asset in ordered]
    require(all(min(principal, fee) > 0 for _, principal, fee in quotes)
            and [assets[asset]["borrower"] for asset in ordered] == [fee for _, _, fee in quotes[:-1]] + [0],
            "basket flash opening repayment funding drift")
    _, last_principal, last_fee = quotes[-1]
    require(book.error_args(rejected) == (actor, last_principal, last_principal + last_fee),
            "basket flash rejected a different repayment amount")
    check_flash_repayment_progress(frame, core, actor, basket, quotes, frame["output"])
    _, result = book.one(retried, "BasketFlashLoan(uint256,address,address,uint256,uint256[],uint256[])",
                         ["uint256", "uint256[]", "uint256[]"], basket, actor, actor)
    receipt = book.samples[retried]["receipt"]
    require(result == (shares, tuple(principal for _, principal, _ in quotes), tuple(fee for _, _, fee in quotes)),
            "basket flash retry changed its principal or fees")
    for asset, principal, fee in quotes:
        _, (gross, stakers, treasury, _) = book.one(retried,
            "GlobalFeeAccrued(address,uint256,uint256,uint256,uint256)", ["uint256"] * 4, asset)
        require(gross == stakers + treasury == fee
                and transfers(receipt, asset, core, actor) == [principal]
                and transfers(receipt, asset, actor, core) == [principal + fee],
                "basket flash retry did not repay each constituent with its fee")


def _check_create_stake_retry(book, state, statics):
    rejected, retried = "accounting-create-stake-restricted", "accounting-create-stake-retry"
    frame = _matched_retry(book, rejected, retried)
    amount, receiver, assets = book.args(rejected)
    core, sender = book.rows[rejected]["to"].lower(), frame["from"].lower()
    fee, treasury = state["fee"]["amount"], state["fee"]["treasury"].lower()
    position = state["position"]["id"]
    reward_policy = {asset.lower(): policy for asset, policy in state["rewardPolicy"].items()}
    require(amount > 0 and sender == receiver and len(assets) == 2 and assets[0] == statics
            and book.error_args(rejected) == (assets[-1],)
            and state["allowance"] == amount and state["position"]["next"] == position
            and state["position"]["state"][0] is False and position not in state["ownerIndex"]
            and [reward_policy[asset]["restricted"] for asset in assets] == [False, True]
            and int(frame["value"], 16) == fee > 0 and treasury != receiver,
            "create-and-stake rejection lost the late restriction, fresh position, or fee")
    check_create_stake_progress(frame, core, receiver, treasury, fee, position)
    book.one(retried, "PositionCreated(uint256,address)", [], position, receiver)
    for signature, indexed, expected in (
        ("PositionCreationFeePaid(uint256,address,uint256)", (position, treasury), (fee,)),
        ("StakingPositionCreated(uint256,address,uint256)", (position, receiver), (amount,)),
        ("Staked(uint256,address,uint256,uint256)", (position, receiver), (amount, amount)),
    ):
        _, words = book.one(retried, signature, ["uint256"] * len(expected), *indexed)
        require(words == expected, "create-and-stake retry receipt amount drift: " + signature)
    require(transfers(book.samples[retried]["receipt"], statics, sender, core) == [amount],
            "create-and-stake retry did not transfer the exact stake")


def _check_native_rebalance_retry(book, state, statics, manager):
    rejected, retried = "native-lp-rebalance-underfunded", "native-lp-rebalance"
    frame = _matched_retry(book, rejected, retried)
    position, pool, params = book.args(rejected)
    old_token = int(state["leg"][1])
    require(old_token > 0 and state["leg"][0].lower() == manager and params[3] > 0 and params[4] > 1
            and int(frame["value"], 16) == params[3] and list(map(int, state["approvals"]["payer"])) == [params[4] - 1],
            "native rebalance rejection was not one wei short on its replacement cap")
    sender = frame["from"].lower()
    check_rebalance_rejection(frame, diamond=frame["to"], manager=manager, statics=statics,
                              sender=sender, token_id=old_token, params=params)
    _, (new_token, actual_manager, lower, upper, movement, _) = book.one(retried, REBALANCE,
        ["uint256", "address", "int24", "int24", MOVEMENT, "(uint256,uint256,uint256,uint256,uint256,uint256)"],
        position, pool, old_token)
    require(new_token == int(state["nextPosm"]) != old_token and actual_manager == manager
            and (lower, upper) == params[:2] and movement[:4] == (int(state["leg"][4]), params[2], sender, sender)
            and (movement[4], movement[6]) == params[3:5],
            "native rebalance retry did not replace the old POSM and settle the requested caps")


def _check_native_pol_sequence(book, statics, hook, core):
    partial, full, replay = NATIVE_POL_STAGES
    swaps = (*NATIVE_OPENING_SWAPS, *NATIVE_BETWEEN_SWAPS)
    book.follows(*NATIVE_OPENING_SWAPS, *partial, *NATIVE_BETWEEN_SWAPS, *full, *replay)
    keys = [book.args(name)[0] for name in swaps]
    key = keys[0]
    require(all(observed == key for observed in keys) and key[0:2] == (ZERO, statics) and key[4] == hook,
            "native POL swaps did not trade the same hooked ETH/STATICS pool")
    pool = keccak(encode(signature_types("pool" + KEY), key))
    pool_word = "0x" + pool.hex()
    opening, intervening = ([book.samples[name]["receipt"] for name in names]
                            for names in (NATIVE_OPENING_SWAPS, NATIVE_BETWEEN_SWAPS))
    for i, asset in enumerate((ZERO, statics)):
        accrued = [sum(words[2] for words in swap_leg_fees(receipts, hook, pool_word, asset))
                   for receipts in (opening, intervening)]
        cap = accrued[0] // 2
        require(0 < cap < accrued[0] and accrued[1] > 0, "native POL is missing positive opening or added accrual")
        for name, limit, expected in ((partial[i], cap, cap), (full[i], 0, sum(accrued) - cap), (replay[i], 0, 0)):
            require(book.args(name) == (pool, asset, limit), "native POL settlement changed pool, currency or limit")
            _, words = book.one(name, POL_SETTLED, ["uint256"], pool, asset)
            receipt = book.samples[name]["receipt"]
            credited = list(event_words(receipt, hook, HOOK_POL_SETTLED, [pool_word, asset, core], 1))
            burned = list(event_words(receipt, REAL_POOL_MANAGER, CLAIM_TRANSFER, [hook, ZERO, asset], 2))
            require(words == (expected,) and credited == ([[expected]] if expected else [])
                    and burned == ([[int(hook, 16), expected]] if expected else []),
                    "native POL did not redeem the exact partial, remaining or replay amount")
            if asset != ZERO:
                require(transfers(receipt, asset, REAL_POOL_MANAGER, core) == ([expected] if expected else []),
                        "native POL settlement did not transfer the credited ERC-20")


def _check_statics_forfeit_sequence(book, statics):
    exit_, claim, forfeited, close, before, maturity = STATICS_FORFEIT_CASES
    book.follows(exit_, claim, forfeited, close)
    book.follows(close, before, maturity, same_sender=False)
    position, pool, slot = book.args(forfeited)
    require(book.args(exit_)[:2] == book.args(claim)[:2] == (position, pool)
            and book.args(claim)[2] == (1,) and slot == 0 and book.args(close) == (position,),
            "STATICS forfeit uses a different position, pool or reward slot")
    (_, _, weth), (claimed_slot, payee, balance, paid) = book.one(claim,
        "LpRewardsClaimed(uint256,bytes32,address,uint8,address,uint256,uint256)",
        ["uint8", "address", "uint256", "uint256"], position, pool, None)
    require(claimed_slot == 1 and payee == book.args(claim)[-1] and weth != int(statics, 16) and balance == paid > 0,
            "STATICS forfeit did not first resolve the separate WETH claim")
    book.paid(claim, f"0x{weth:040x}", payee, paid)
    _, (forfeit_slot, amount) = book.one(forfeited, FORFEITED, ["uint8", "uint256"], position, pool, statics)
    require(forfeit_slot == slot and amount > 0
            and not transfers(book.samples[forfeited]["receipt"], statics, book.rows[forfeited]["to"]),
            "STATICS forfeit failed to recycle a positive amount internally")
    book.one(close, "PositionClosed(uint256)", [], position)
    period_event = "GaugePeriodStarted(uint64,uint40,uint40,uint16,uint256,uint256)"
    types = ["uint16", "uint256", "uint256"]
    cutoff = book.timestamp(maturity)
    require(book.timestamp(before) + 1 == cutoff and book.args(before) == book.args(maturity)
            and not book.logs(before, period_event, types, None, None, None),
            "STATICS forfeit maturity checkpoint timing drift")
    (_, _, finish), (rate, budget, _) = book.one(maturity, period_event, types, None, cutoff, None)
    require(finish > cutoff and 0 < rate <= 10_000 and budget > 0,
            "STATICS forfeit maturity did not start a funded period")


def _check_direct_funding(book):
    stale, initial = "accounting-funding-share-stale", "composed-direct-fund"
    duration, top_up = "accounting-funding-duration-too-long", "accounting-funding-top-up"
    denied, funded, too_long, topped = book.follows(stale, initial, duration, top_up)
    require(denied[:4] == funded[:4] and denied[4] + 1 == funded[4] == too_long[4] == topped[4]
            and too_long[:3] == topped[:3] and funded[:2] == topped[:2]
            and book.error_args(stale) == (denied[4], funded[4])
            and book.error_args(duration) == (too_long[3] - 1, too_long[3]),
            "reward funding correction uses a different pool, slot or quote")
    finishes = []
    for name, args in ((initial, funded), (top_up, topped)):
        pool, slot, total, _, share = args
        funder = book.rows[name]["sender"]
        topics, (paid_slot, received, lp, finish) = book.one(
            name, "PoolRewardFunded(bytes32,address,address,uint8,uint256,uint256,uint40)",
            ("uint8", "uint256", "uint256", "uint40"), pool, None, funder)
        asset = f"0x{topics[1]:040x}"
        _, (allocator_slot, allocator, allocator_finish) = book.one(
            name, "PoolAllocatorRewardFunded(bytes32,address,address,uint8,uint256,uint40)",
            ("uint8", "uint256", "uint40"), pool, asset, funder)
        require(paid_slot == allocator_slot == slot and received == total
                and 0 < allocator == total * share // 10_000 and lp == total - allocator > 0
                and finish == allocator_finish
                and transfers(book.samples[name]["receipt"], asset, funder, book.rows[name]["to"]) == [total],
                "funded rewards do not reconcile to transfer and stream split: " + name)
        finishes.append(finish)
    require(finishes[0] == finishes[1] == book.timestamp(initial) + funded[3]
            and book.timestamp(duration) + too_long[3] == finishes[0] + 1
            and book.timestamp(top_up) + topped[3] == finishes[0],
            "reward funding retry changed or missed the live finish")
    expected_pull = (book.rows[duration]["sender"].lower(), book.rows[duration]["to"].lower(), too_long[2])
    require(book.successful_calls(duration, asset, TRANSFER_FROM) == [expected_pull],
            "duration failure did not follow the funding pull")


def _check_individual_claim(book, rejected, success, *, lp):
    denied, claimed = book.follows(rejected, success)
    mins, old_mins = claimed[3], denied[3]
    require(denied[:3] == claimed[:3] and (not lp or denied[4] == claimed[4])
            and len(mins) == len(old_mins) == 2 and old_mins[0] == mins[0]
            and old_mins[1] > mins[1] > 0, "late claim changed position, recipient or first minimum")
    position, receiver = claimed[0], claimed[4 if lp else 2]
    payout = []
    for i, minimum in enumerate(mins):
        if lp:
            entries = book.logs(success, "LpRewardsClaimed(uint256,bytes32,address,uint8,address,uint256,uint256)",
                                ("uint8", "address", "uint256", "uint256"), position, claimed[1], None)
            matches = [(f"0x{topics[2]:040x}", words[2], words[3]) for topics, words in entries
                       if words[:2] == (claimed[2][i], receiver)]
        else:
            _, (debit, paid) = book.one(success, "RewardClaimed(uint256,address,address,uint256,uint256)",
                                        ("uint256", "uint256"), position, receiver, claimed[1][i])
            matches = [(claimed[1][i], debit, paid)]
        require(len(matches) == 1, "missing exact corrected reward payout: " + success)
        asset, debit, paid = matches[0]
        require(debit == paid == minimum > 0, "corrected claim did not pay the exact minimum: " + success)
        book.paid(success, asset, receiver, paid)
        payout.append((asset, paid))
    failed = book.call(rejected)
    error = decode(["address", "uint256", "uint256"], bytes.fromhex(failed["output"][10:]))
    require(error == (*payout[1], old_mins[1]) and old_mins[1] == payout[1][1] + 1,
            "late claim error does not identify the second actual payout")
    method = "transfer(address,uint256)"
    assets = {asset for asset, _ in payout}
    transfers = [(call["to"].lower(), input_args(method, call["input"]))
                 for _, call, _ in calls(failed) if call.get("type") == "CALL"
                 and call.get("from", "").lower() == book.rows[rejected]["to"].lower()
                 and call.get("to", "").lower() in assets and not call.get("error")
                 and call.get("input", "")[:10] == selector(method)
                 and input_args(method, call["input"])[0] == receiver]
    require(transfers == [(asset, (receiver, paid)) for asset, paid in payout],
            "late claim did not attempt both payouts before reverting: " + rejected)


def _check_allocation_and_close(book):
    reduced, blocked, increased = ("accounting-allocation-reduce", "accounting-allocation-cooldown",
                                   "accounting-allocation-increase")
    trim, denied, raised = book.follows(reduced, blocked, increased)
    require(denied == raised and trim[:2] == raised[:2] and len(raised[2]) == 1
            and 0 < trim[2][0] < raised[2][0], "cooldown retry did not restore the same allocation")
    allocation_event = "PositionGaugeAllocationsSet(uint256,uint40,uint256,bytes32[],uint256[])"
    for name, args in ((reduced, trim), (increased, raised)):
        topics, (total, pools, amounts) = book.one(
            name, allocation_event, ("uint256", "bytes32[]", "uint256[]"), args[0], None)
        require((total, pools, amounts) == (sum(args[2]), args[1], args[2]), "allocation effect drift: " + name)
        if name == reduced:
            require(book.timestamp(blocked) + 1 == topics[1] == book.timestamp(increased),
                    "allocation retry did not cross its cooldown boundary")

    locked, free, final = "accounting-unstake-locked", "accounting-unstake-free", "composed-unstake"
    denied, accepted, cleared = book.follows(locked, free, final)
    require(denied[0] == accepted[0] == cleared[0] == raised[0] and denied[2] == accepted[2] == cleared[2]
            and denied[1] == accepted[1] + 1 and 0 < accepted[1],
            "unstake retry did not use the free stake boundary for the same position")
    locked, forfeited, claimed, close = ("accounting-position-unresolved", "coverage-forfeit-lp",
                                         "coverage-batch-claim", "accounting-position-close")
    failed, dropped, batch, closed = book.follows(locked, forfeited, claimed, close)
    require(failed == closed == (dropped[0],) and len(batch[1]) == 1
            and batch[1][0][:2] == dropped[:2] and batch[1][0][2] == (0,)
            and batch[3] == book.rows[close]["sender"].lower(), "close retry used a different position or reward leg")
    _, (slot, paid) = book.one(forfeited, "LpRewardForfeited(uint256,bytes32,address,uint8,uint256)",
                               ("uint8", "uint256"), dropped[0], dropped[1], None)
    require(slot == dropped[2] and paid > 0, "forfeiture did not settle the named reward slot")
    topics, (slot, receiver, debit, paid) = book.one(
        claimed, "LpRewardsClaimed(uint256,bytes32,address,uint8,address,uint256,uint256)",
        ("uint8", "address", "uint256", "uint256"), *dropped[:2], None)
    stake_asset = f"0x{topics[2]:040x}"
    require(slot == 0 and receiver == batch[3] and (paid,) == batch[1][0][3] and debit == paid,
            "close preparation did not pay the retained slot")
    book.paid(claimed, stake_asset, receiver, paid)
    for name, args in ((free, accepted), (final, cleared)):
        _, (amount, stake_left) = book.one(name, "Unstaked(uint256,address,uint256,uint256)",
                                           ("uint256", "uint256"), args[0], args[2])
        require(amount == args[1] and stake_left == (cleared[1] if name == free else 0),
                "successful unstake left the wrong stake: " + name)
        book.paid(name, stake_asset, args[2], amount)
    book.one(close, "PositionClosed(uint256)", (), closed[0])
    book.one(close, "Transfer(address,address,uint256)", (), book.rows[close]["sender"], 0, closed[0])


def _check_liquidity_and_surplus(book):
    movement = "(uint128,uint128,address,address,uint256,uint256,uint256,uint256)"
    for rejected, success, event in (
        ("accounting-decrease-entire", "composed-lp-decrease", "ManagedLiquidityChanged"),
        ("accounting-exit-minimum", "composed-lp-exit", "ManagedLiquidityExited"),
    ):
        failed, entered = book.follows(rejected, success)
        require(failed[:2] == entered[:2], "liquidity retry used a different position or pool")
        _, (effect,) = book.one(success, f"{event}(uint256,bytes32,uint256,{movement})", (movement,),
                                 *entered[:2], None)
        before, after, payer, receiver, paid0, received0, paid1, received1 = effect
        require(paid0 == paid1 == int(payer, 16) == 0 and receiver == book.rows[success]["sender"].lower()
                and min(received0, received1) > 0, "liquidity receipt lacks both proceeds for retry")
        if event == "ManagedLiquidityChanged":
            require(before == failed[2][0] and before - after == entered[2][0] and after > 0,
                    "liquidity retry did not replace whole withdrawal with a partial decrease")
        else:
            core = book.rows[rejected]["to"].lower()
            require(before > after == 0 and failed[2] == entered[2] + 1 and received0 >= entered[2]
                    and book.error_args(rejected) == (failed[2], entered[2])
                    and (entered[1],) in book.successful_calls(rejected, core, "checkpointGaugePool(bytes32)"),
                    "liquidity exit did not reach the manager minimum after checkpointing")

    unpaid, swept, replay = "accounting-surplus-unpaid", "composed-slot-reconcile-1", "accounting-surplus-replay"
    failed, accepted, repeated = book.follows(unpaid, swept, replay)
    require(failed == accepted == repeated, "surplus reconciliation changed pool or reward slot")
    pool, slot = accepted
    signature = "PoolRewardSurplusReconciled(bytes32,address,uint8,uint256)"
    topics, (routed,) = book.one(swept, signature, ("uint256",), pool, None, slot)
    _, (repeated_amount,) = book.one(replay, signature, ("uint256",), pool, topics[1], slot)
    require(routed > 0 == repeated_amount, "surplus reconciliation did not route exactly once")


def _check_pol_and_public_settlement(book):
    failed_name, retry = "accounting-pol-replacement-max", "native-pol-rebalance"
    opened_before = "native-pol-open"
    (initial,), (failed,), (accepted,) = book.follows(opened_before, failed_name, retry)
    require(initial[0] == failed[0] and failed[:2] == accepted[:2] and failed[3:] == accepted[3:]
            and len(accepted[1]) == len(accepted[2]) == len(failed[2]) == 1
            and failed[2][0][:3] == accepted[2][0][:3] and failed[2][0][4] == accepted[2][0][4], "POL replacement changed the pool or position")
    pool, ((retired, _, _),), ((lower, upper, liquidity, maximum0, maximum1),), *_ = accepted
    book.one(retry, "ProtocolPolPositionClosed(bytes32,uint256,uint256,uint256)", ("uint256", "uint256"),
             pool, retired)
    opened = "ProtocolPolPositionOpened(bytes32,uint256,address,uint256,int24,int24,uint128,uint256,uint256)"
    layout = ("uint256", "int24", "int24", "uint128", "uint256", "uint256")
    old_topics, (old_token, *_) = book.one(opened_before, opened, layout, pool, retired, None)
    manager = f"0x{old_topics[2]:040x}"
    topics, (token, lo, hi, added, paid0, paid1) = book.one(retry, opened, layout, pool, None, manager)
    rejected_cap = failed[2][0][3]
    core = book.rows[failed_name]["to"].lower()
    request = (old_token, 0, *accepted[1][0][1:], accepted[-1], core)
    require(topics[1] != retired and token != old_token and token > 0 and (lo, hi, added) == (lower, upper, liquidity)
            and 0 < rejected_cap == paid0 - 1 < paid0 <= maximum0 and 0 < paid1 <= maximum1
            and book.error_args(failed_name) == (rejected_cap, paid0)
            and book.successful_calls(failed_name, manager,
               "exitManagedPosition((uint256,uint128,uint256,uint256,uint256,address))") == [(request,)],
            "POL replacement did not close the old manager leg before failing its funding maximum")

    before, start, active, close, final, replay = (
        "accounting-decommission-not-started", "composed-decommission-start", "accounting-decommission-active-pol",
        "composed-pol-close", "composed-decommission-finish", "accounting-decommission-finalized",
    )
    pending, started, live, retired, finished, already = book.follows(before, start, active, close, final, replay)
    require(pending == started == live == finished == already, "decommission changed pools")
    book.one(start, "GeneralPoolDecommissionStarted(bytes32)", (), started[0])
    book.one(close, "ProtocolPolPositionClosed(bytes32,uint256,uint256,uint256)", ("uint256", "uint256"),
             started[0], retired[0])
    book.one(final, "GeneralPoolDecommissionFinalized(bytes32,address,address,uint256,uint256)",
             ("uint256", "uint256"), started[0], None, None)

    empty = "accounting-public-settlement-zero"
    settled = "composed-global-fund-currency0"
    (asset, zero), (funded_asset, maximum) = book.follows(empty, settled)
    payments = book.logs(settled, "SwapRewardFunded(address,uint256,uint256)", ("uint256", "uint256"), asset)
    paid = sum(amount for _, (amount, _) in payments)
    require(asset == funded_asset and zero == 0 < paid <= maximum
            and decode(["uint256"], bytes.fromhex(book.call(settled)["output"][2:])) == (paid,)
            and decode(["uint256"], bytes.fromhex(book.call(empty)["output"][2:])) == (0,)
            and not book.samples[empty]["receipt"]["logs"], "zero maximum public settlement produced funding")
    pol = ("composed-pol-settle-currency0", "composed-pol-settle-currency1")
    currencies = set()
    for name, (pool, asset, cap) in zip(pol, book.follows(*pol)):
        _, (settlement,) = book.one(name, "ProtocolPolInventorySettled(bytes32,address,uint256)", ("uint256",), pool, asset)
        require((pool,) == finished and cap == 0 < settlement, "zero maximum POL settlement failed to settle inventory")
        currencies.add(asset)
    require(len(currencies) == 2, "POL settlements do not cover both currencies")


def _check_basket_retries(book):
    cancelled, replay, continued, close, unwind = (
        "coverage-cancel-basket-launch", "lifecycle-basket-cancel-replay", "lifecycle-basket-cancel-continue-denied",
        "lifecycle-basket-cancel-pol-close", "lifecycle-basket-cancel-unwind",
    )
    cancellation, repeated, later, retired, unwound = book.follows(
        cancelled, replay, continued, close, unwind, same_sender=False)
    require(cancellation == repeated == later[:1] == unwound[:1], "cancelled launch retry changed baskets")
    same_call(book.rows, cancelled, replay)
    book.one(cancelled, "BasketLaunchCancelled(uint256)", (), cancellation[0])
    topics, returned = book.one(close, "ProtocolPolPositionClosed(bytes32,uint256,uint256,uint256)",
                                ("uint256", "uint256"), None, retired[0])
    _, proceeds = book.one(unwind, "BasketLiquidityUnwound(uint256,address,bytes32,uint256,uint256)",
                           ("uint256", "uint256"), unwound[0], unwound[1], topics[0])
    require(min(returned) > 0 and min(proceeds) > 0, "cancelled basket did not close and unwind seeded POL")

    decommission, quarantine, redemption = "basket-exit-only", "lifecycle-basket-exit-quarantine-denied", "basket-exit-redeem"
    exited, blocked, redeemed = book.follows(decommission, quarantine, redemption, same_sender=False)
    require(exited == blocked == redeemed[:1], "exit-only redemption uses a different basket")
    basket, shares, receiver, limits = redeemed
    holder = book.rows[redemption]["sender"]
    _, (burned,) = book.one(redemption, "BasketRedeemed(uint256,address,address,uint256)",
                             ("uint256",), basket, holder, receiver)
    require(holder.lower() == receiver and burned == shares > 0, "exit-only redemption lacks a holder or share burn")
    minimums = unpack_amounts(limits, 2)
    receipt = book.samples[redemption]["receipt"]
    core = book.rows[redemption]["to"]
    paid = [(log["address"].lower(), int(log["data"], 16)) for log in receipt["logs"]
            if len(log["topics"]) == 3 and log["topics"][0] == "0x" + keccak(b"Transfer(address,address,uint256)").hex()
            and int(log["topics"][1], 16) == int(core, 16) and int(log["topics"][2], 16) == int(receiver, 16)]
    require(len({asset for asset, _ in paid}) == 2 and sorted(amount for _, amount in paid) == sorted(minimums)
            and min(minimums) > 0, "exit-only redemption did not pay both quoted assets")

    paused, created = "lifecycle-conversion-create-paused", "conversion-market"
    same_call(book.rows, paused, created)
    basket, quote, fee, _ = book.args(created)
    book.one(created, "BasketConversionMarketCreated(bytes32,uint256,address)", (), None, basket, quote)
    require(int(book.call(paused)["value"], 16) == int(book.call(created)["value"], 16) == fee > 0,
            "conversion retry requires the same positive creation fee")


def _check_venue_handover(book):
    cancel = "venue-creator-cancel"
    failed, accepted, former, recipient, stale, replaced = (
        "lifecycle-venue-cancelled-creator-denied", "venue-creator-accept", "lifecycle-venue-former-recipient-denied",
        "lifecycle-venue-successor-recipient", "lifecycle-venue-stale-controller-denied", "venue-controller-replace",
    )
    pay0, pay1 = "venue-creator-claim-currency0", "venue-creator-claim-currency1"
    cleared, denied, succeeded, old, new, bad, correct, first, last = book.follows(
        cancel, failed, accepted, former, recipient, stale, replaced, pay0, pay1, same_sender=False)
    pool = succeeded[0]
    previous = book.rows[former]["sender"]
    successor = book.rows[accepted]["sender"]
    require(all(args[0] == pool for args in (denied, old, new, bad, correct, first, last))
            and successor.lower() == book.rows[recipient]["sender"].lower() != previous.lower()
            and successor.lower() != book.rows[failed]["sender"].lower() and old == new,
            "creator succession used a different pool, creator or recipient")
    require(cleared == (pool, "0x" + "00" * 20), "creator cancellation used a different pool or nominee")
    book.one(cancel, "PoolCreatorProposalCancelled(bytes32,address,address)", (), pool, previous, book.rows[failed]["sender"])
    book.one(accepted, "PoolCreatorTransferred(bytes32,address,address)", (), pool, previous, successor)
    book.one(recipient, "CreatorRevenueRecipientSet(bytes32,address,address)", (), pool, successor, new[1])
    require(bad[:3] == correct[:3] and bad[3] + 1 == correct[3] and bad[4:6] == correct[4:6]
            and bad[6] != correct[6] and first[1] != last[1], "replacement did not correct the same controller nonce")
    _, (nonce, agreement) = book.one(replaced, "PermissionedPoolControllerReplaced(bytes32,address,address,uint256,bytes32)",
                                      ("uint256", "bytes32"), *correct[:3])
    require(nonce == correct[3] and agreement == correct[5], "replacement advanced the wrong nonce or terms")
    for name, args in ((pay0, first), (pay1, last)):
        _, asset, receiver, maximum = args
        _, (paid_to, debit, amount) = book.one(
            name, "CreatorRevenueClaimed(bytes32,address,address,address,uint256,uint256)",
            ("address", "uint256", "uint256"), pool, successor, asset)
        require(receiver == paid_to == new[1] and maximum == debit == amount, "venue creator payout recipient or amount drift")
        book.paid(name, asset, receiver, amount)


def _check_genesis_retries(book):
    not_ready, ready, empty = "lifecycle-genesis-accrue-not-ready", "lifecycle-genesis-accrue-ready", "lifecycle-genesis-accrue-empty"
    same_call(book.rows, not_ready, ready)
    same_call(book.rows, ready, empty)
    funded, exhausted = (decode(["uint256", "uint256"], bytes.fromhex(book.call(name)["output"][2:]))
                         for name in (ready, empty))
    event = "GenesisRevenueAccrued(address,uint256,uint256,uint256,uint256)"
    types = ("uint256",) * 4
    accrued = book.logs(ready, event, types, None)
    require(sum(funded) > 0 and exhausted == (0, 0) and accrued
            and not book.logs(empty, event, types, None), "Genesis retry did not accrue once and exhaust the funding")
    require(all(total == owner + treasury for _, (total, owner, treasury, _) in accrued)
            and sorted(total for _, (total, _, _, _) in accrued) == sorted(amount for amount in funded if amount > 0),
            "Genesis reward split does not match accrued amounts")

    missing, registered, replay = "lifecycle-genesis-register-unbound", "genesis-register", "lifecycle-genesis-register-replay"
    failed, success, repeated = book.follows(missing, registered, replay)
    require(failed == success == repeated, "Genesis registration retry used a different ID")
    _, (weight, total) = book.one(registered, "GenesisRegistered(uint256,uint256,uint256)", ("uint256", "uint256"), *success)
    require(total >= weight > 0, "Genesis registration did not activate positive weight")

    locked, unlink, transferred = "lifecycle-genesis-position-transfer-locked", "genesis-unlink", "genesis-transfer-position"
    failed, links, recovered = book.follows(locked, unlink, transferred)
    same_call(book.rows, locked, transferred)
    require(failed[2:] == recovered[2:] == links[:1] and links[1:] == success, "PositionNFT retry unlinked a different NFT")
    book.one(transferred, "Transfer(address,address,uint256)", (), *recovered)


def check_lifecycle_retries(rows, labels, samples):
    book = RetryEvidence(rows, labels, samples)
    _check_direct_funding(book)
    _check_individual_claim(book, "accounting-global-late-minimum", "composed-global-claim", lp=False)
    _check_individual_claim(book, "accounting-lp-late-minimum", "composed-lp-claim", lp=True)
    _check_allocation_and_close(book)
    _check_liquidity_and_surplus(book)
    _check_pol_and_public_settlement(book)
    _check_basket_retries(book)
    _check_venue_handover(book)
    _check_genesis_retries(book)


def check_accounting_retries(rows, labels, samples, outcomes, statics, addresses):
    book = RetryEvidence(rows, labels, samples)

    def scoped(name):
        return outcomes[name]["state"]["before"]["caseState"]

    _check_basket_flash_retry(book, scoped("accounting-flash-late-repayment"))
    _check_create_stake_retry(book, scoped("accounting-create-stake-restricted"), statics)
    _check_native_rebalance_retry(book, scoped("native-lp-rebalance-underfunded"), statics, addresses["manager"])
    _check_native_pol_sequence(book, statics, addresses["generalHookV2"], addresses["diamond"])
    _check_statics_forfeit_sequence(book, statics)
