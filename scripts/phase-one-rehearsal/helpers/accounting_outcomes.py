"""Accounting outcomes exercised by the retained Phase Two lifecycle."""

import coverage_markets
from execution_evidence import require
from phase_two_runtime import ALLOCATIONS, DAY, FEE_ACCOUNT, GAUGE_RESERVE, LP_LEG, RESERVED, data, event_words, keccak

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
ASSET_FLASH = "flashLoanAsset(address,uint256,address,bytes)"
BORROW = "borrowAndProvideLiquidity(uint256,uint256,(address,int24,int24,uint256,uint256,uint256,uint256)[],address)"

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
    "accounting-borrow-zero": (BORROW, "InvalidShares()"),
}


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
        domain = keccak(b"statics.custody.account.gauge.bribes.v1")
        self.allocator_account = "0x" + keccak(domain + bytes.fromhex(self.pool[2:]) + (1).to_bytes(32, "big")).hex()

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
