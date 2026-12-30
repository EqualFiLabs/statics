"""Accounting outcomes exercised by the retained Phase Two lifecycle."""

import coverage_markets
from execution_evidence import require
from phase_two_runtime import (
    ALLOCATIONS, DAY, FEE_ACCOUNT, GAUGE_RESERVE, LP_LEG, POSITION_STATE, Q96, RESERVED, STAKE_POSITION, ZERO,
    data, event_words, keccak, selector,
)

AGGREGATED = coverage_markets.BATCH.replace("batchClaimRewards(", "batchClaimRewardsAggregated(")
GLOBAL_CLAIM = "claimRewards(uint256,address[],address,uint256[])"
LP_CLAIM = "claimLpRewards(uint256,bytes32,uint8[],uint256[],address)"
ALLOCATOR_CLAIM = "claimGaugeAllocatorRewards(uint256,bytes32,uint8[],uint256[],address)"
ALLOCATOR_STREAM = (
    "gaugeAllocatorReward(bytes32,uint8)((address,bytes32,uint64,uint40,uint40,uint40,"
    "uint256,uint256,uint256,uint256,uint256,bool))"
)
GAUGE_ACCOUNT = "gaugeReserveCustodyAccount()(bytes32)"
GLOBAL_RESERVE = "globalReservedByToken(address)(uint256)"
FUNDED = "fundedGlobalRewards(address)(uint256)"
GAUGE_CHECKPOINT = "checkpointGaugeSchedule(uint16)"
HANDOFF = "acceptGenesisConsumerRole()"
LINK = "linkGenesis(uint256,uint256)"
GENESIS_BATCH = "claimAllGenesisRewards(uint256[],address)"
BASKET_FLASH = "flashLoan(uint256,uint256,address,bytes)"
CREATE_STAKE = "createAndStake(uint256,address,address[])"
REBALANCE_LP = "rebalanceLiquidity(uint256,bytes32,(int24,int24,uint128,uint256,uint256,uint256,uint256,uint256))"
ASSET_FLASH = "flashLoanAsset(address,uint256,address,bytes)"
BORROW = "borrowAndProvideLiquidity(uint256,uint256,(address,int24,int24,uint256,uint256,uint256,uint256)[],address)"
FUND_REWARD = "fundPoolReward(bytes32,uint8,uint256,uint40,uint16)"
SET_ALLOCATION = "setGaugeAllocations(uint256,bytes32[],uint256[])"
UNSTAKE = "unstake(uint256,uint256,address)"
CLOSE = "closePosition(uint256)"
RECONCILE = "reconcilePoolRewardSurplus(bytes32,uint8)"
DECREASE = "decreaseLiquidity(uint256,bytes32,(uint128,uint256,uint256,uint256))"
EXIT = "exitLiquidity(uint256,bytes32,uint256,uint256,uint256)"
REBALANCE_POL = (
    "rebalanceProtocolPolPositions((bytes32,(uint256,uint256,uint256)[],"
    "(int24,int24,uint128,uint256,uint256)[],uint256,uint256,uint256))"
)
FINALIZE = "finalizeGeneralPoolDecommission(bytes32)"
SETTLE_PUBLIC = "settlePublicSwapRewards(address,uint256)"
MANAGER_EXIT = "exitManagedPosition((uint256,uint128,uint256,uint256,uint256,address))"
TRANSFER_FROM = "transferFrom(address,address,uint256)"
TRANSFER = "transfer(address,uint256)"
ALLOWANCE = "allowance(address,address)(uint256)"
REWARD_BOOK = "rewardAsset(address)((uint256,uint256,uint256,uint256,uint256,uint256,uint256))"
GAUGE = "gaugePool(bytes32)((bool,bool,uint40,int24,uint128,uint64,uint64))"

OUTCOMES = {
    "accounting-gauge-zero-checkpoint": (GAUGE_CHECKPOINT, "GaugeCatchupLimitInvalid(uint256,uint256)"),
    "accounting-gauge-before-boundary": (GAUGE_CHECKPOINT, None),
    "accounting-gauge-at-boundary": (GAUGE_CHECKPOINT, None),
    "accounting-gauge-after-boundary": (GAUGE_CHECKPOINT, None),
    "accounting-batch-empty": (AGGREGATED, "EmptyRewardBatch()"),
    "accounting-batch-duplicate-slot": (AGGREGATED, "DuplicateBatchRewardSlot(uint8)"),
    "accounting-batch-aggregated": (AGGREGATED, None),
    "accounting-batch-late-allocator-minimum": (AGGREGATED, "GaugeAllocatorAmountBelowMinimum(address,uint256,uint256)"),
    "accounting-genesis-inactive-distributor": (HANDOFF, "GenesisDistributorNotActive(address)"),
    "accounting-genesis-unfinalized-consumer": (HANDOFF, "GenesisConsumerPredecessorNotFinalized(address)"),
    "accounting-genesis-duplicate-link": (LINK, "GenesisAlreadyLinked(uint256,uint256)"),
    "accounting-genesis-previous-owner": (GENESIS_BATCH, "NotGenesisOwner(uint256,address,address)"),
    "accounting-genesis-paid-replay": (GENESIS_BATCH, "NoRewards()"),
    "accounting-flash-zero": (ASSET_FLASH, "InvalidAmount()"),
    "accounting-flash-capacity": (ASSET_FLASH, None),
    "accounting-flash-late-repayment": (BASKET_FLASH, "ERC20InsufficientBalance(address,uint256,uint256)"),
    "accounting-create-stake-restricted": (CREATE_STAKE, "RewardAssetRestricted(address)"),
    "accounting-create-stake-retry": (CREATE_STAKE, None),
    "native-lp-rebalance-underfunded": (REBALANCE_LP, "InsufficientAllowance()"),
    "accounting-borrow-zero": (BORROW, "InvalidShares()"),
    "accounting-funding-share-stale": (FUND_REWARD, "AllocatorShareChanged(uint16,uint16)"),
    "accounting-funding-duration-too-long": (FUND_REWARD, "MinimumRemainingDurationNotMet(uint40,uint40)"),
    "accounting-funding-top-up": (FUND_REWARD, None),
    "accounting-global-late-minimum": (GLOBAL_CLAIM, "MinimumOutputNotMet(address,uint256,uint256)"),
    "accounting-lp-late-minimum": (LP_CLAIM, "RewardAmountBelowMinimum(address,uint256,uint256)"),
    "accounting-allocation-reduce": (SET_ALLOCATION, None),
    "accounting-allocation-cooldown": (SET_ALLOCATION, "GaugeAllocationIncreaseDuringCooldown(bytes32,uint256,uint256)"),
    "accounting-allocation-increase": (SET_ALLOCATION, None),
    "accounting-unstake-locked": (UNSTAKE, "InsufficientStake(uint256,uint256)"),
    "accounting-unstake-free": (UNSTAKE, None),
    "accounting-position-unresolved": (CLOSE, "PositionHasActiveLegs(uint256,uint256)"),
    "accounting-position-close": (CLOSE, None),
    "accounting-surplus-unpaid": (RECONCILE, "PoolRewardReconciliationUnavailable(bytes32,uint8)"),
    "accounting-surplus-replay": (RECONCILE, None),
    "accounting-decrease-entire": (DECREASE, "InvalidPositionState(uint256,bytes32)"),
    "accounting-exit-minimum": (EXIT, "MinimumAmountInsufficient(uint128,uint128)"),
    "accounting-pol-replacement-max": (REBALANCE_POL, "MaximumAmountExceeded(uint128,uint128)"),
    "accounting-decommission-not-started": (FINALIZE, "PoolNotDecommissioned(bytes32)"),
    "accounting-decommission-active-pol": (FINALIZE, "ActiveProtocolPolPositions(bytes32,uint256)"),
    "accounting-decommission-finalized": (FINALIZE, "PoolDecommissionAlreadyFinalized(bytes32)"),
    "accounting-public-settlement-zero": (SETTLE_PUBLIC, None),
}


def successful_call(target, signature):
    return dict(type="CALL", to=target, selector=selector(signature))


def reject(run, label, args, error_args, state, *, sender=None, required_calls=()):
    signature, error = OUTCOMES[label]
    payload = data(signature, *args)
    checks = dict(error=data(error, *error_args), exact_error=True, rollback_state=state,
                  required_calls=required_calls)
    if sender is None:
        return run.safe(label, [run.diamond], [payload], case_target=run.diamond, case_data=payload, **checks)
    return run.send(label, run.diamond, payload, sender=sender, **checks)


def mined_timestamp(run, receipt):
    return int(run.rpc("eth_getBlockByHash", [receipt["blockHash"], False])["timestamp"], 16)


def in_range_currency0(cycle, liquidity, *, deposit):
    # v4 TickMath outputs for the fixture range [-1200, 1200]. Swap price is
    # read from the pool. Liquidity credits round down and debits round up.
    lower, upper = 74614497345217746613916878337, 84127106108408273045668369098
    price = int(cycle.run.call(cycle.run.state_view, "getSlot0(bytes32)(uint160,int24,uint24,uint24)", cycle.pool)[0])
    require(lower < price < upper, "retry fixture price left its liquidity range")
    numerator, denominator = liquidity * Q96 * (upper - price), upper * price
    return (numerator + (denominator - 1 if deposit else 0)) // denominator


def position_approvals(run, manager, posm, assets, token_id, *, payer=None):
    permit2 = run.scalar(manager, "permit2()(address)")
    tokens = [asset for asset in assets if asset != ZERO]
    approvals = dict(posm=run.scalar(posm, "getApproved(uint256)(address)", token_id),
                     token=[run.scalar(asset, ALLOWANCE, manager, permit2) for asset in tokens],
                     permit2=[run.call(permit2, "allowance(address,address,address)(uint160,uint48,uint48)",
                                      manager, asset, posm) for asset in tokens])
    if payer is not None:
        approvals["payer"] = [run.scalar(asset, ALLOWANCE, payer, run.diamond) for asset in tokens]
    return approvals


def schedule_surplus_rounding(cycle):
    # The upcoming range resize discards the fixed-point numerator remainder at
    # the old denominator. A positive discarded fraction guarantees some of the
    # integer WETH reservation remains after every legitimate payout.
    denominator = int(cycle.view(GAUGE, cycle.pool)[4])
    stream = cycle.view(coverage_markets.STREAM, cycle.pool, 1)
    start, finish, last_update, budget, emitted = map(int, stream[3:8])
    earliest = cycle.now() + 1
    require(denominator > 0 and last_update < earliest < finish and budget > emitted,
            "the surplus fixture needs a live WETH stream and active liquidity")
    for timestamp in range(earliest, min(earliest + 32, finish)):
        delta = budget * (timestamp - start) // (finish - start) - emitted
        if delta > 0 and (delta * (1 << 160) + int(stream[10])) % denominator:
            cycle.run.rpc("evm_setNextBlockTimestamp", [timestamp])
            return timestamp
    raise ValueError("no nonzero WETH rounding remainder before liquidity resize")


class DirectFunding:
    def __init__(self, cycle, share):
        self.cycle, self.run, self.share = cycle, cycle.run, share
        self.pool, self.token, self.funder = cycle.pool, cycle.run.weth, cycle.run.alice
        self.lp_account, assigned = self.run.call(
            self.run.diamond, "poolRewardCustodyAccount(bytes32,uint8)(bytes32,bool)", self.pool, 1)
        require(assigned, "direct funding reward account is not assigned")
        self.allocator_account = allocator_account(self.pool)

    def state(self):
        cycle, run, token, funder = self.cycle, self.run, self.token, self.funder
        return dict(wallet=cycle.balance(token, funder), diamond=cycle.balance(token, run.diamond),
                    allowance=run.scalar(token, ALLOWANCE, funder, run.diamond),
                    lpCustody=cycle.amount(RESERVED, self.lp_account, token),
                    allocatorCustody=cycle.amount(RESERVED, self.allocator_account, token),
                    globalReserve=cycle.amount(GLOBAL_RESERVE, token),
                    lpStream=cycle.view(coverage_markets.STREAM, self.pool, 1),
                    allocatorStream=cycle.view(ALLOCATOR_STREAM, self.pool, 1))

    def initial(self, amount, duration):
        reject(self.run, "accounting-funding-share-stale", (self.pool, 1, amount, duration, self.share - 1),
               (self.share - 1, self.share), self.state, sender=self.funder)
        self.fund("composed-direct-fund", amount, duration, live=False)

    def top_up(self, amount):
        before = self.state()
        finish = int(before["lpStream"][4])
        timestamp = self.cycle.now() + 1
        require(timestamp + 1 < finish and int(before["lpStream"][6]) > int(before["lpStream"][7]),
                "top-up requires a live LP stream with a positive remaining budget")
        remaining = finish - timestamp
        self.run.rpc("evm_setNextBlockTimestamp", [timestamp])
        receipt = reject(self.run, "accounting-funding-duration-too-long",
                         (self.pool, 1, amount, remaining + 1, self.share), (remaining, remaining + 1),
                         self.state, sender=self.funder,
                         required_calls=[successful_call(self.token, TRANSFER_FROM)])
        require(mined_timestamp(self.run, receipt) == timestamp, "duration rejection missed its quoted timestamp")
        self.run.rpc("evm_setNextBlockTimestamp", [timestamp + 1])
        self.fund("accounting-funding-top-up", amount, remaining - 1, live=True)

    def fund(self, label, amount, duration, *, live):
        before = self.state()
        cycle, run = self.cycle, self.run
        receipt = cycle.send(label, FUND_REWARD, self.pool, 1, amount, duration, self.share, sender=self.funder)
        after = self.state()
        allocator = amount * self.share // 10_000
        lp = amount - allocator
        for key, delta in (("wallet", -amount), ("diamond", amount), ("globalReserve", amount),
                           ("lpCustody", lp), ("allocatorCustody", allocator)):
            require(after[key] - before[key] == delta, f"{label} funding custody mismatch for {key}")
        start = mined_timestamp(run, receipt)
        lp_finish = int(after["lpStream"][4])
        alloc_finish = int(after["allocatorStream"][4])
        require(lp_finish == (int(before["lpStream"][4]) if live else start + duration)
                and alloc_finish == (int(before["allocatorStream"][4]) if live else start + duration)
                and int(after["lpStream"][13]) - int(before["lpStream"][13]) == lp
                and int(after["allocatorStream"][6]) - int(before["allocatorStream"][6]) == allocator,
                f"{label} changed a live end or credited a wrong funding split")
        indexed = [self.pool, self.token, self.funder]
        require(list(event_words(receipt, run.diamond, "PoolRewardFunded(bytes32,address,address,uint8,uint256,uint256,uint40)",
                                 indexed, 4)) == [[1, amount, lp, lp_finish]]
                and list(event_words(receipt, run.diamond, "PoolAllocatorRewardFunded(bytes32,address,address,uint8,uint256,uint40)",
                                     indexed, 3)) == [[1, allocator, alloc_finish]],
                f"{label} funding events disagree with the custody split")


def allocator_account(pool):
    domain = keccak(b"statics.custody.account.gauge.bribes.v1")
    return "0x" + keccak(domain + bytes.fromhex(pool[2:]) + (1).to_bytes(32, "big")).hex()


def reject_schedule_limit(cycle, limit):
    run = cycle.run
    account = cycle.view(GAUGE_ACCOUNT)

    def state():
        return dict(reserve=cycle.view(GAUGE_RESERVE), custody=cycle.amount(RESERVED, account, run.statics),
                    globalReserve=cycle.amount(GLOBAL_RESERVE, run.statics),
                    balance=cycle.balance(run.statics, run.diamond))

    run.send("accounting-gauge-zero-checkpoint", run.diamond, data(GAUGE_CHECKPOINT, 0),
             sender=run.alice, error=data("GaugeCatchupLimitInvalid(uint256,uint256)", 0, limit),
             exact_error=True, rollback_state=state)


class BatchSettlement:
    def __init__(self, cycle):
        self.cycle = cycle
        self.run = cycle.run
        self.lp_assets = (self.run.statics, self.run.weth)
        self.pool = cycle.pool
        self.position = cycle.position
        self.receiver = self.run.bob
        self.fee_account = cycle.view(FEE_ACCOUNT)
        self.staging_account = "0x" + keccak(b"statics.custody.account.aggregated.rewards.v1").hex()
        self.lp_accounts = []
        for slot in (0, 1):
            account, assigned = self.run.call(self.run.diamond, "poolRewardCustodyAccount(bytes32,uint8)(bytes32,bool)",
                                             self.pool, slot)
            require(assigned, "batch LP custody account missing")
            self.lp_accounts.append(account)
        self.allocator_account = allocator_account(self.pool)

    def amounts(self, account, assets):
        return [self.cycle.amount(RESERVED, account, asset) for asset in assets]

    def custody(self):
        cycle = self.cycle
        return dict(
            receiver=cycle.balances(self.receiver),
            diamond=cycle.balances(self.run.diamond),
            globalReserve=[cycle.amount(GLOBAL_RESERVE, asset) for asset in cycle.assets],
            globalFunded=[cycle.amount(FUNDED, asset) for asset in cycle.assets],
            fees=self.amounts(self.fee_account, cycle.assets),
            lp=[self.amounts(account, [asset])[0] for account, asset in zip(self.lp_accounts, self.lp_assets)],
            allocator=self.amounts(self.allocator_account, [self.run.weth])[0],
            staged=self.amounts(self.staging_account, cycle.assets),
        )

    def rollback(self):
        cycle = self.cycle
        # Persisted stream fields and leg debts are stable across blocks. A live
        # LP preview can accrue between the two reads without any state write.
        return dict(custody=self.custody(), pendingGlobal=cycle.global_rewards(),
                    lpLeg=cycle.view(LP_LEG, self.position, self.pool),
                    lpStreams=[cycle.view(coverage_markets.STREAM, self.pool, slot) for slot in (0, 1)],
                    allocation=self.run.call(self.run.diamond, ALLOCATIONS, self.position),
                    pendingAllocator=cycle.allocator_reward(),
                    allocatorStream=cycle.view(ALLOCATOR_STREAM, self.pool, 1))

    def reject(self, label, globals_, lp, allocator, error, required_calls=()):
        return self.run.send(label, self.run.diamond, data(AGGREGATED, globals_, lp, allocator, self.receiver),
                             sender=self.receiver, error=error, exact_error=True, rollback_state=self.rollback,
                             required_calls=required_calls)

    def settle_live(self):
        cycle, run = self.cycle, self.run
        globals_ = [(self.position, cycle.assets, cycle.global_rewards())]
        lp = [(self.position, self.pool, [1], [cycle.lp_rewards()[1]])]
        allocator = [(self.position, self.pool, [1], [cycle.allocator_reward()])]
        require(all(amount > 0 for amount in globals_[0][2] + lp[0][3] + allocator[0][3]),
                "aggregated batch requires three funded reward sources")
        self.reject("accounting-batch-empty", [], [], [], "EmptyRewardBatch()")
        duplicate = [(self.position, self.pool, [1, 1], [0, 0])]
        self.reject("accounting-batch-duplicate-slot", globals_, duplicate, allocator,
                    data("DuplicateBatchRewardSlot(uint8)", 1))

        before = self.custody()
        receipt = run.send("accounting-batch-aggregated", run.diamond,
                           data(AGGREGATED, globals_, lp, allocator, self.receiver), sender=self.receiver)
        global_paid, paid = [], []
        position, receiver = hex(self.position), int(self.receiver, 16)
        for asset, minimum in zip(cycle.assets, globals_[0][2]):
            (debited, received), = event_words(receipt, run.diamond, "RewardClaimed(uint256,address,address,uint256,uint256)",
                                                [position, self.receiver, asset], 2)
            require(debited == received >= minimum, "aggregated global payout differs from the funded claim")
            global_paid.append(received)

        (_, to, debit, lp_paid), = event_words(
            receipt, run.diamond, "LpRewardsClaimed(uint256,bytes32,address,uint8,address,uint256,uint256)",
            [position, self.pool, run.weth], 4)
        require(to == receiver and debit == lp_paid >= lp[0][3][0], "aggregated LP payout differs from the funded claim")
        (asset, to, debit, allocator_paid), = event_words(
            receipt, run.diamond, "GaugeAllocatorRewardClaimed(uint256,bytes32,uint8,address,address,uint256,uint256)",
            [position, self.pool, "0x01"], 4)
        require(asset == int(run.weth, 16) and to == receiver and debit == allocator_paid >= allocator[0][3][0],
                "aggregated allocator payout differs from the funded claim")
        for asset, global_amount in zip(cycle.assets, global_paid):
            total = global_amount + (lp_paid + allocator_paid if asset == run.weth else 0)
            require(list(event_words(receipt, run.diamond, "AggregatedRewardPaid(address,address,uint256)",
                                     [self.receiver, asset], 1)) == [[total]],
                    "each reward currency must have one aggregated payout")
            require(list(event_words(receipt, asset, "Transfer(address,address,uint256)",
                                     [run.diamond, self.receiver], 1)) == [[total]],
                    "each reward currency must have one ERC-20 transfer")
            paid.append(total)
        after = self.custody()
        check_batch_custody(before, after, global_paid, lp_paid, allocator_paid, paid)
        require(cycle.global_rewards() == [0, 0], "aggregated batch left paid global entitlement")

    def reject_late_minimum(self):
        cycle, run = self.cycle, self.run
        pending, lp, allocator = cycle.global_rewards(), cycle.lp_rewards(), cycle.allocator_reward()
        require(all(amount > 0 for amount in [*pending, *lp, allocator]),
                "late batch rejection requires live balances in each preceding route")
        # LP is exited and Bob has deallocated, freezing his entitlement before
        # the final minimum check while keeping both earlier claims payable.
        minimum = allocator + 1
        earlier = []
        for signature in (GLOBAL_CLAIM, LP_CLAIM):
            selector = "0x" + keccak(signature.encode())[:4].hex()
            earlier.append(dict(type="DELEGATECALL", selector=selector,
                                to=cycle.view("facetAddress(bytes4)(address)", selector)))
        self.reject("accounting-batch-late-allocator-minimum", [(self.position, cycle.assets, pending)],
                    [(self.position, self.pool, [0, 1], lp)], [(self.position, self.pool, [1], [minimum])],
                    data("GaugeAllocatorAmountBelowMinimum(address,uint256,uint256)", run.weth, allocator, minimum),
                    earlier)

    def claim_lp(self):
        cycle, run = self.cycle, self.run
        amounts = cycle.lp_rewards()
        require(min(amounts) > 0 and int(cycle.view(LP_LEG, self.position, self.pool)[4]) == 0,
                "standalone LP claim requires two payable slots after exit")

        def state():
            return dict(custody=self.custody(), claimable=cycle.lp_rewards(),
                        lpLeg=cycle.view(LP_LEG, self.position, self.pool),
                        lpStreams=[cycle.view(coverage_markets.STREAM, self.pool, slot) for slot in (0, 1)])

        args = (self.position, self.pool, [0, 1], [amounts[0], amounts[1] + 1], self.receiver)
        reject(run, "accounting-lp-late-minimum", args, (self.lp_assets[1], amounts[1], amounts[1] + 1), state,
               sender=self.receiver, required_calls=[successful_call(asset, TRANSFER) for asset in self.lp_assets])
        before = state()
        receipt = cycle.pay("composed-lp-claim", self.receiver, LP_CLAIM,
                            (self.position, self.pool, [0, 1], amounts, self.receiver),
                            self.receiver, self.lp_assets, amounts)
        after = state()
        self.check_standalone_payout(receipt, before["custody"], after["custody"], self.lp_assets, amounts)
        for slot, (asset, amount) in enumerate(zip(self.lp_assets, amounts)):
            require(before["custody"]["lp"][slot] - after["custody"]["lp"][slot] == amount
                    and int(before["lpStreams"][slot][12]) - int(after["lpStreams"][slot][12]) == amount
                    and list(event_words(receipt, run.diamond,
                        "LpRewardsClaimed(uint256,bytes32,address,uint8,address,uint256,uint256)",
                        [hex(self.position), self.pool, asset], 4)) == [[slot, int(self.receiver, 16), amount, amount]],
                    "standalone LP claim did not debit the exact slot liability once")
        require(after["claimable"] == [0, 0], "standalone LP claim left a payable balance")
        return amounts

    def claim_global(self):
        cycle, run = self.cycle, self.run
        amounts = cycle.global_rewards()
        require(min(amounts) > 0, "standalone global claim requires two payable reward assets")

        def state():
            # The selected assets and the mature stake are already checkpointed.
            return dict(custody=self.custody(), claimable=cycle.global_rewards(),
                        rewardBooks=[cycle.view(REWARD_BOOK, asset) for asset in cycle.assets],
                        stake=cycle.view(STAKE_POSITION, self.position))

        args = (self.position, cycle.assets, self.receiver, [amounts[0], amounts[1] + 1])
        reject(run, "accounting-global-late-minimum", args, (cycle.assets[1], amounts[1], amounts[1] + 1), state,
               sender=self.receiver, required_calls=[successful_call(asset, TRANSFER) for asset in cycle.assets])
        before = state()["custody"]
        receipt = cycle.pay("composed-global-claim", self.receiver, GLOBAL_CLAIM,
                            (self.position, cycle.assets, self.receiver, amounts), self.receiver, cycle.assets, amounts)
        after = state()["custody"]
        self.check_standalone_payout(receipt, before, after, cycle.assets, amounts)
        for index, (asset, amount) in enumerate(zip(cycle.assets, amounts)):
            require(all(before[key][index] - after[key][index] == amount for key in ("globalFunded", "fees"))
                    and list(event_words(receipt, run.diamond, "RewardClaimed(uint256,address,address,uint256,uint256)",
                                         [hex(self.position), self.receiver, asset], 2)) == [[amount, amount]],
                    "standalone global claim did not debit the exact funded liability once")
        require(cycle.global_rewards() == [0, 0], "standalone global claim left a payable balance")

    def check_standalone_payout(self, receipt, before, after, assets, amounts):
        for asset, amount in zip(assets, amounts):
            index = self.cycle.assets.index(asset)
            require(after["receiver"][index] - before["receiver"][index] == amount
                    and before["diamond"][index] - after["diamond"][index] == amount
                    and before["globalReserve"][index] - after["globalReserve"][index] == amount
                    and list(event_words(receipt, asset, "Transfer(address,address,uint256)",
                                         [self.run.diamond, self.receiver], 1)) == [[amount]],
                    "standalone claim did not reconcile its single transfer to custody and balances")


def check_batch_custody(before, after, global_paid, lp_paid, allocator_paid, total):
    for key, paid in (("receiver", total), ("diamond", [-amount for amount in total]),
                      ("globalReserve", [-amount for amount in total]), ("fees", [-amount for amount in global_paid]),
                      ("globalFunded", [-amount for amount in global_paid])):
        require([new - old for old, new in zip(before[key], after[key])] == paid,
                "aggregated batch failed to reconcile " + key)
    require(before["lp"][1] - after["lp"][1] == lp_paid
            and before["allocator"] - after["allocator"] == allocator_paid
            and before["staged"] == after["staged"] == [0, 0],
            "aggregated batch left staged payouts or failed to debit reward custody")


def reconcile_surplus(cycle, *, reject_unpaid):
    run, pool, token = cycle.run, cycle.pool, cycle.run.weth
    slot = 1
    account, assigned = run.call(run.diamond, "poolRewardCustodyAccount(bytes32,uint8)(bytes32,bool)", pool, slot)
    require(assigned, "WETH surplus needs an assigned reward account")
    fee_account = cycle.view(FEE_ACCOUNT)

    def state():
        return dict(gauge=cycle.view(GAUGE, pool), stream=cycle.view(coverage_markets.STREAM, pool, slot),
                    rewardCustody=cycle.amount(RESERVED, account, token), feeCustody=cycle.amount(RESERVED, fee_account, token),
                    treasury=cycle.amount(coverage_markets.TREASURY, token),
                    diamond=cycle.balance(token, run.diamond), globalReserve=cycle.amount(GLOBAL_RESERVE, token),
                    lpLeg=cycle.view(LP_LEG, cycle.position, pool))

    before = state()
    require(before["gauge"][1], "surplus check requires a retired gauge")
    if reject_unpaid:
        require(int(before["gauge"][6]) > 0 and int(before["stream"][12]) > 0
                and int(before["lpLeg"][7][slot]) > 0, "surplus rejection requires an unresolved payable leg")
        reject(run, "accounting-surplus-unpaid", (pool, slot), (pool, slot), state, sender=run.liquidator)
        return

    residual = before["rewardCustody"]
    require(int(before["gauge"][6]) == int(before["stream"][12]) == 0 and residual > 0,
            "surplus retry requires paid claims and genuine residual WETH")
    receipt = cycle.send("composed-slot-reconcile-1", RECONCILE, pool, slot, sender=run.liquidator)
    after = state()
    event = "PoolRewardSurplusReconciled(bytes32,address,uint8,uint256)"
    indexed = [pool, token, hex(slot)]
    require(list(event_words(receipt, run.diamond, event, indexed, 1)) == [[residual]]
            and after["rewardCustody"] == 0 and int(after["stream"][11]) == int(after["stream"][12]) == 0
            and all(after[key] - before[key] == residual for key in ("feeCustody", "treasury"))
            and all(after[key] == before[key] for key in ("diamond", "globalReserve")),
            "surplus retry did not route exactly the residual custody into Treasury")
    receipt = cycle.send("accounting-surplus-replay", RECONCILE, pool, slot, sender=run.liquidator)
    require(list(event_words(receipt, run.diamond, event, indexed, 1)) == [[0]] and state() == after,
            "surplus replay credited a previously routed residual")


def reject_unresolved_position(cycle, position):
    run, pool = cycle.run, cycle.pool

    def state():
        return dict(position=cycle.view(POSITION_STATE, position), owner=cycle.view("ownerOf(uint256)(address)", position),
                    lpLeg=cycle.view(LP_LEG, position, pool),
                    lpStreams=[cycle.view(coverage_markets.STREAM, pool, slot) for slot in (0, 1)],
                    wallet=cycle.balances(run.alice), ownerIndex=coverage_markets.owner_index(run, run.alice))

    before = state()
    require(before["position"][0] and int(before["position"][2]) == 1 and int(before["position"][3]) == 0
            and int(before["lpLeg"][4]) == 0 and all(int(amount) > 0 for amount in before["lpLeg"][7][:2]),
            "close rejection requires an exited PositionNFT with only unpaid LP rewards")
    require(before["owner"].lower() == run.alice.lower() and position in before["ownerIndex"][1],
            "close rejection must preserve the actual owner's indexed NFT")
    reject(run, "accounting-position-unresolved", (position,), (position, 1), state, sender=run.alice)


def settle_initial_batch(cycle):
    cycle.fund_global_rewards(record=False)
    BatchSettlement(cycle).settle_live()
    # Allow additional vested rewards for the original independent exit claims.
    cycle.run.warp(DAY)


def check_schedule_boundary(cycle, limit):
    run = cycle.run
    account = cycle.view(GAUGE_ACCOUNT)

    def reserve():
        return list(map(int, cycle.view(GAUGE_RESERVE)))

    def holdings():
        return (cycle.amount(RESERVED, account, run.statics), cycle.amount(GLOBAL_RESERVE, run.statics),
                cycle.balance(run.statics, run.diamond))

    starting = reserve()
    cutoff, period = starting[8:10]
    before_holdings = holdings()
    require(cutoff - 1 > cycle.now(), "gauge boundary no longer has a pre-cutoff block")

    def checkpoint(label, timestamp):
        run.rpc("evm_setNextBlockTimestamp", [timestamp])
        receipt = run.send("accounting-gauge-" + label + "-boundary", run.diamond,
                           data(GAUGE_CHECKPOINT, limit), sender=run.liquidator)
        block = run.rpc("eth_getBlockByHash", [receipt["blockHash"], False])
        require(int(block["timestamp"], 16) == timestamp, "gauge checkpoint mined outside the scheduled timestamp")
        current = reserve()
        require(current[6] == timestamp and sum(current[11:14]) == sum(starting[11:14])
                and holdings() == before_holdings, "gauge checkpoint changed reserve holdings")
        return receipt, current

    _, before = checkpoint("before", cutoff - 1)
    require(before[9] == period and before[8] == cutoff and before[14] == starting[14]
            and before[15] == before[14] * (cutoff - 1 - before[7]) // (cutoff - before[7]),
            "gauge checkpoint rolled or misaccounted the closing period before its cutoff")

    receipt, at = checkpoint("at", cutoff)
    events = list(event_words(receipt, run.diamond, "GaugePeriodStarted(uint64,uint40,uint40,uint16,uint256,uint256)",
                              [hex(period + 1), hex(cutoff), hex(at[8])], 3))
    require(at[9] == period + 1 and at[7] == cutoff and at[8] - at[7] == cutoff - before[7]
            and at[15] == 0 and at[14] == (at[11] + at[14]) * at[1] // 10_000
            and events == [[at[1], at[14], at[16]]], "gauge rollover budget or period does not reconcile")

    _, after = checkpoint("after", cutoff + 1)
    require(after[7:10] == at[7:10] and after[14] == at[14]
            and after[15] == at[14] // (at[8] - cutoff), "post-cutoff gauge emission did not resume in the new period")
