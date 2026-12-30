"""Exercise a live WETH/STATICS General V2 position inside the caller's snapshot."""
import accounting_outcomes
import coverage_markets
import fee_lifecycle
from execution_evidence import require
from lifecycle_outcomes import INCREASE, LIQUIDITY_INCREMENT, LIQUIDITY_INPUT_CAP, liquidity_inputs
from phase_two_runtime import (
    ALLOCATIONS, ALLOCATOR_REWARDS, DAY, FEE_ACCOUNT, FEES_COLLECTED, GAUGE_RESERVE, GENERAL, KEY,
    LP_CHANGED, LP_LEG, LP_REWARDS, MAX, OWNER, POL_POSITION, POOL, POSITION_STATE, Q96, RESERVED,
    REVENUE, STAKE_POSITION, UNFUNDED, UNIT, ZERO, data, event_words,
)

STAKE = 1000 * UNIT
REWARD_FUNDING = 7 * UNIT
GAUGE_FUNDING = 100 * UNIT
ALLOCATOR_SHARE_BPS = 2500
ALLOCATOR_STREAM = (
    "gaugeAllocatorReward(bytes32,uint8)((address,bytes32,uint64,uint40,uint40,uint40,"
    "uint256,uint256,uint256,uint256,uint256,bool))"
)
QUOTE = f"quotePool({GENERAL})(({KEY},bytes32,uint160,uint256,uint256,uint256,bytes32))"
REGISTERED = "isProtocolPool(bytes32)(bool)"
GAUGE_ACCOUNT = "gaugeReserveCustodyAccount()(bytes32)"
NATIVE_FEES = "previewNativeLpFees(uint256,bytes32)(uint256,uint256)"
POL_IDS = "protocolPolPositionIds(bytes32)(uint256[])"
PENDING_POL = "pendingProtocolPol(bytes32,address)(uint256)"
POSM_BINDING = "posmBinding(uint256)(bytes32)"

OPEN = (
    "composed-pool-create", "composed-stake", "composed-gauge-fund", "composed-gauge-schedule",
    "composed-allocate", "composed-lp-open", "composed-slot-append", "composed-allocator-share",
    "composed-direct-fund", "composed-pol-activate", "composed-staker-checkpoint",
    "composed-swap-currency0", "composed-swap-currency1", "composed-gauge-checkpoint",
)
SETTLE = (
    *fee_lifecycle.FEES,
    *(f"composed-{step}-currency{i}" for i in (0, 1) for step in ("pol-settle", "revenue-settle")),
    "composed-pol-open",
    "composed-creator-propose", "composed-creator-accept",
    "composed-lp-fees", "composed-lp-increase", "composed-lp-decrease",
    "composed-global-fund-currency0", "composed-global-fund-currency1", "composed-deallocate",
    "composed-decommission-start", "composed-lp-exit", "composed-lp-claim", "composed-allocator-claim",
    "composed-allocator-dust", "composed-global-claim", "composed-slot-reconcile-0",
    "composed-slot-reconcile-1", "composed-unstake", "composed-position-close",
    "composed-pol-close", "composed-decommission-finish",
    *(f"composed-{step}-currency{i}" for i in (0, 1) for step in ("creator-claim", "treasury-distribute")),
)


class ComposedLifecycle:
    def __init__(self, run):
        self.run = run
        self.assets = sorted((run.weth, run.statics), key=lambda token: int(token, 16))
        self.hook = run.candidate["generalHookV2"]

    def view(self, signature, *args):
        return self.run.scalar(self.run.diamond, signature, *args)

    def send(self, label, signature, *args, sender=None, value=0):
        return self.run.send(label, self.run.diamond, data(signature, *args), sender=sender, value=value)

    def amount(self, signature, *args):
        return int(self.view(signature, *args))

    def balance(self, token, account):
        return int(self.run.scalar(token, "balanceOf(address)(uint256)", account))

    def balances(self, account):
        return [self.balance(token, account) for token in self.assets]

    def now(self):
        return int(self.run.rpc("eth_getBlockByNumber", ["latest", False])["timestamp"], 16)

    def warp_to(self, timestamp):
        delay = int(timestamp) - self.now()
        if delay > 0:
            self.run.warp(delay)

    def checkpoint_overdue_schedule(self, reserve, limit):
        while reserve[0] and int(reserve[8]) <= self.now():
            self.send(None, "checkpointGaugeSchedule(uint16)", limit, sender=self.run.liquidator)
            updated = self.view(GAUGE_RESERVE)
            require(int(updated[8]) > int(reserve[8]), "composed gauge schedule did not advance")
            reserve = updated
        return reserve

    def prepare_schedule(self):
        run = self.run
        limit = self.amount("maxGaugeCatchupPeriods()(uint16)")
        reserve = self.checkpoint_overdue_schedule(self.view(GAUGE_RESERVE), limit)
        self.send("composed-gauge-fund", "fundGaugeReserve(uint256)", GAUGE_FUNDING)
        if not reserve[0]:
            if int(reserve[1]) == 0:
                run.govern(None, "scheduleGaugeReleaseBps(uint16)", 400)
            run.govern(None, "activateGaugeSchedule()")
        elif int(reserve[14]) == 0:
            if int(reserve[1]) == 0 or (int(reserve[3]) != 0 and int(reserve[2]) == 0):
                run.govern(None, "scheduleGaugeReleaseBps(uint16)", 400)
            # Donations to an active schedule enter the budget at the next boundary.
            self.warp_to(reserve[8])
        self.send("composed-gauge-schedule", "checkpointGaugeSchedule(uint16)", limit, sender=run.liquidator)
        reserve = self.view(GAUGE_RESERVE)
        require(reserve[0] and int(reserve[14]) > 0, "composed gauge has no active STATICS budget")
        accounting_outcomes.reject_schedule_limit(self, limit)
        accounting_outcomes.check_schedule_boundary(self, limit)

    def create_pool(self):
        run = self.run
        fee = self.amount("poolCreationFee()(uint256)")
        require(fee > 0, "composed pool creation must be permissionless")
        lp_fee, spacing = 3000, 60
        params = (*reversed(self.assets), lp_fee, spacing, Q96, (500, 500), run.alice, False, 9401, run.deadline())
        self.key = (*self.assets, lp_fee, spacing, self.hook)
        self.pool = run.pool_id(self.key)
        key, pool_id, price, creation_fee, pol_fee, total, digest = self.view(QUOTE, params)
        quoted_key = (key[0].lower(), key[1].lower(), int(key[2]), int(key[3]), key[4].lower())
        expected_key = tuple(value.lower() if isinstance(value, str) else value for value in self.key)
        require(quoted_key == expected_key and pool_id.lower() == self.pool.lower() and int(price) == Q96
                and (int(creation_fee), int(pol_fee), int(total)) == (fee, 0, fee) and int(digest, 16) != 0,
                "composed pool quote disagrees with the requested market or fee")
        require(not self.view(REGISTERED, self.pool), "composed pool was already registered before creation")
        self.send("composed-pool-create", f"createPool({GENERAL},bytes)", params, "0x", value=int(total))
        require(self.view(REGISTERED, self.pool), "quoted composed pool did not register")
        pool = self.view(POOL, self.pool)
        sqrt_price, tick, _, _ = run.call(run.state_view, "getSlot0(bytes32)(uint160,int24,uint24,uint24)", self.pool)
        require(pool[0].lower() == self.pool.lower() and pool[1][4].lower() == self.hook.lower()
                and int(pool[2]) == 2 and not pool[3] and pool[6].lower() == run.alice.lower()
                and int(sqrt_price) == int(price) and int(tick) == 0,
                "composed pool did not initialize as quoted")

    def open(self):
        run = self.run
        self.create_pool()
        self.fee_baseline = self.fee_custody_difference()
        self.gauge_baseline = self.gauge_custody()
        for token in self.assets:
            run.approve(token, run.diamond)
            run.approve(token, run.candidate["router"])
        account = self.view("stakingCustodyAccount()(bytes32)")
        self.staking_baseline = self.amount(RESERVED, account, run.statics)
        self.position = self.amount("nextPositionId()(uint256)")
        self.send("composed-stake", "createAndStake(uint256,address,address[])",
                  STAKE, run.alice, self.assets, value=self.amount("positionCreationFee()(uint256)"))
        require(int(self.view(STAKE_POSITION, self.position)[0]) == STAKE
                and self.amount(RESERVED, account, run.statics) == self.staking_baseline + STAKE,
                "composed principal did not enter staking custody")
        selections = [self.view("rewardSelection(uint256,address)((bool,uint256,uint256,uint256,uint256,uint40))",
                                self.position, token) for token in self.assets]
        require(all(selection[0] for selection in selections), "composed reward selection missing")
        next_allocation = run.call(run.diamond, ALLOCATIONS, self.position)[0]
        self.warp_to(max(int(next_allocation), *(int(selection[5]) for selection in selections)))
        self.prepare_schedule()
        self.send("composed-allocate", "setGaugeAllocations(uint256,bytes32[],uint256[])",
                  self.position, [self.pool], [STAKE])
        _, allocated, active, locked = run.call(run.diamond, ALLOCATIONS, self.position)
        require(int(allocated) == int(locked) == STAKE and len(active) == 1
                and active[0][0].lower() == self.pool.lower() and int(active[0][1]) == STAKE,
                "composed gauge did not lock the new position's allocation")
        self.send("composed-lp-open",
                  "provideLiquidity(uint256,(bytes32,int24,int24,uint128,uint256,uint256,uint256))",
                  self.position, (self.pool, -1200, 1200, 100 * UNIT, 10 * UNIT, 10 * UNIT, run.deadline()))
        leg = self.view(LP_LEG, self.position, self.pool)
        require(leg[0].lower() == run.candidate["manager"].lower() and int(leg[1]) > 0
                and int(leg[4]) == 100 * UNIT, "composed managed liquidity was not opened")
        self.posm_id = int(leg[1])
        coverage_markets.configure_observations(run, self.pool)
        coverage_markets.recover_posm(run, self.pool, self.key)
        coverage_markets.gauge_schedule(run, self.pool)
        self.reward_leg = coverage_markets.add_reward_leg(run, self.pool)
        self.protocol_forfeit_leg = coverage_markets.add_reward_leg(run, self.pool)

    def accrue(self):
        run = self.run
        run.govern(None, "setGaugeRewardAssetAllowed(address,bool)", run.weth, True)
        self.send("composed-slot-append", "appendPoolRewardAsset(bytes32,address)", self.pool, run.weth)
        self.send("composed-allocator-share", "setPoolRewardAllocatorShare(bytes32,uint8,uint16)",
                  self.pool, 1, ALLOCATOR_SHARE_BPS)
        coverage_markets.reward_config(run, self.pool, ALLOCATOR_SHARE_BPS)
        duration = self.amount("gaugeRewardDuration()(uint40)")
        funding = accounting_outcomes.DirectFunding(self, ALLOCATOR_SHARE_BPS)
        funding.initial(REWARD_FUNDING, duration)
        self.send("composed-pol-activate", "activateProtocolPoolPol(bytes32)", self.pool,
                  value=self.amount("protocolPolActivationFee()(uint256)"))
        self.send("composed-staker-checkpoint", "checkpointRewardAssets(address[])", self.assets, sender=run.liquidator)

        self.unfunded_baseline = [self.amount(UNFUNDED, token) for token in self.assets]
        for index, direction in enumerate((True, False)):
            before = self.balances(run.alice)
            run.swap(f"composed-swap-currency{index}", self.key, direction, -(UNIT // 2))
            after = self.balances(run.alice)
            require(before[index] - after[index] == UNIT // 2 and after[1 - index] > before[1 - index],
                    "composed exact-input swap did not exchange currencies")
        run.warp(DAY)
        self.send("composed-gauge-checkpoint", "checkpointGaugePool(bytes32)", self.pool, sender=run.liquidator)
        funding.top_up(UNIT)
        coverage_markets.observations(run, self.pool)
        require(all(amount > 0 for amount in self.lp_rewards()), "composed LP slot rewards not live")
        require(self.allocator_reward() > 0, "composed allocator reward not live")
        require(all(amount > 0 for amount in self.global_rewards()), "composed global rewards not live")
        native_fees = run.call(run.diamond, NATIVE_FEES, self.position, self.pool)
        require(all(int(amount) > 0 for amount in native_fees), "composed native v4 LP fees not live")

    def settle_pool_fees(self):
        run = self.run
        self.pol_account = self.view("protocolPolCustodyAccount(bytes32)(bytes32)", self.pool)
        self.creator_baseline = [self.amount("totalCreatorRevenue(address)(uint256)", token) for token in self.assets]
        reserves = []
        for index, token in enumerate(self.assets):
            pol = int(run.scalar(self.hook, PENDING_POL, self.pool, token))
            creator = int(run.scalar(self.hook, REVENUE, self.pool, token)[2])
            require(pol > 0 and creator > 0, "composed swap did not accrue POL and creator fees")
            diamond_before = self.balance(token, run.diamond)
            reserved_before = self.amount(RESERVED, self.pol_account, token)
            receipt = self.send(f"composed-pol-settle-currency{index}", "settleProtocolPoolPol(bytes32,address,uint256)",
                                self.pool, token, 0, sender=run.liquidator)
            require(int(run.scalar(self.hook, PENDING_POL, self.pool, token)) == 0
                    and self.amount(RESERVED, self.pol_account, token) - reserved_before == pol
                    and self.balance(token, run.diamond) - diamond_before == pol
                    and list(event_words(receipt, run.diamond, "ProtocolPolInventorySettled(bytes32,address,uint256)",
                                         [self.pool, token], 1)) == [[pol]],
                    "zero POL maximum did not settle the entire pending inventory")
            fee_lifecycle.settle_revenue(self, f"composed-revenue-settle-currency{index}", token)
            require(self.amount(RESERVED, self.pol_account, token) == pol and self.creator_credit(token) == creator,
                    "composed pool fee settlement changed the amounts accrued")
            reserves.append(pol)
        run.govern("composed-pol-open", "openProtocolPolPosition((bytes32,int24,int24,uint128,uint256,uint256,uint256))",
                   (self.pool, -600, 600, 10**12, *reserves, run.deadline()))
        ids = self.view(POL_IDS, self.pool)
        require(len(ids) == 1 and self.view(POL_POSITION, ids[0])[7], "composed POL position did not open")
        self.pol_id = int(ids[0])
        self.reject_finalization("accounting-decommission-not-started", (self.pool,))

    def lp_rewards(self):
        slot_count, assets, amounts = self.view(LP_REWARDS, self.position, self.pool)
        require(int(slot_count) == 2 and [asset.lower() for asset in assets[:2]]
                == [self.run.statics.lower(), self.run.weth.lower()], "composed LP reward slot setup changed")
        return list(map(int, amounts[:2]))

    def allocator_reward(self):
        (slot, token, _, amount), = self.view(ALLOCATOR_REWARDS, self.position, self.pool, [1])
        require(int(slot) == 1 and token.lower() == self.run.weth.lower(), "composed allocator slot changed")
        return int(amount)

    def global_rewards(self):
        return list(map(int, self.view("pendingRewards(uint256,address[])(uint256[])", self.position, self.assets)))

    def creator_credit(self, token):
        return self.amount("creatorRevenue(bytes32,address)(uint256)", self.pool, token)

    def transfer_creator(self):
        run = self.run
        credits = [self.creator_credit(token) for token in self.assets]
        self.send("composed-creator-propose", "proposePoolCreator(bytes32,address)", self.pool, run.bob)
        self.send("composed-creator-accept", "acceptPoolCreator(bytes32)", self.pool, sender=run.bob)
        creator, pending, recipient = run.call(run.diamond, "poolCreatorConfiguration(bytes32)(address,address,address)",
                                               self.pool)
        require([value.lower() for value in (creator, pending, recipient)] == [run.bob.lower(), ZERO, run.bob.lower()]
                and [self.creator_credit(token) for token in self.assets] == credits,
                "composed creator transfer changed the outstanding fee credit")

    def pay(self, label, sender, signature, args, receiver, assets, amounts):
        require(all(amount > 0 for amount in amounts), f"{label} requires a positive payout in every currency")
        before = [self.balance(asset, receiver) for asset in assets]
        receipt = self.send(label, signature, *args, sender=sender)
        paid = [self.balance(asset, receiver) - prior for asset, prior in zip(assets, before)]
        require(paid == amounts, f"{label} payout did not match the accrued amounts")
        return receipt

    def check_liquidity_change(
        self, receipt, indexed, original_leg, liquidity_before, liquidity_after, payer, deltas, gross_paid,
    ):
        bob = self.run.bob
        rows = list(event_words(receipt, self.run.diamond, LP_CHANGED, indexed, 8))
        require(len(rows) == 1, "composed liquidity change receipt is missing its movement")
        before, after, event_payer, receiver, paid0, received0, paid1, received1 = rows[0]
        require((before, after, event_payer, receiver)
                == (liquidity_before, liquidity_after, int(payer, 16), int(bob, 16)),
                "composed liquidity movement disagrees with the wallet or leg")
        gross_received = tuple(paid + delta for paid, delta in zip(gross_paid, deltas))
        require((paid0, paid1) == gross_paid and (received0, received1) == gross_received,
                "composed liquidity movement has incorrect gross payments or receipts")
        leg = self.view(LP_LEG, self.position, self.pool)
        require(leg[:4] == original_leg[:4] and int(leg[4]) == liquidity_after,
                "composed liquidity update changed the underlying POSM or range")

    def adjust_managed_liquidity(self):
        run = self.run
        bob = run.bob
        indexed = [hex(self.position), self.pool, hex(self.posm_id)]
        original_leg = self.view(LP_LEG, self.position, self.pool)
        original_liquidity = int(original_leg[4])
        expected = list(map(int, run.call(run.diamond, NATIVE_FEES, self.position, self.pool)))
        receipt = self.pay("composed-lp-fees", bob, "collectNativeFees(uint256,bytes32,uint256,uint256,uint256)",
                           (self.position, self.pool, *expected, run.deadline()), bob, self.assets, expected)
        require(list(event_words(receipt, run.diamond, FEES_COLLECTED, indexed, 3)) == [[int(bob, 16), *expected]]
                and list(map(int, run.call(run.diamond, NATIVE_FEES, self.position, self.pool))) == [0, 0]
                and self.view(LP_LEG, self.position, self.pool) == original_leg,
                "composed native LP fee collection changed the managed leg or left fees uncollected")

        delta, cap = LIQUIDITY_INCREMENT, LIQUIDITY_INPUT_CAP
        before = liquidity_inputs(run, self.assets, bob)["wallet"]
        timestamp = accounting_outcomes.schedule_surplus_rounding(self)
        receipt = self.send("composed-lp-increase", INCREASE,
                            self.position, self.pool, (delta, cap, cap, run.deadline()), sender=bob)
        require(accounting_outcomes.mined_timestamp(run, receipt) == timestamp
                and int(self.view(coverage_markets.STREAM, self.pool, 1)[10]) == 0,
                "liquidity resize did not reset the old denominator at the selected WETH checkpoint")
        increased = self.balances(bob)
        debit = [initial - updated for initial, updated in zip(before, increased)]
        require(all(0 < paid <= cap for paid in debit), "composed liquidity addition did not debit both capped inputs")
        self.check_liquidity_change(receipt, indexed, original_leg, original_liquidity, original_liquidity + delta,
                                    bob, [-paid for paid in debit], (cap, cap))

        liquidity = original_liquidity + delta
        accounting_outcomes.reject(run, "accounting-decrease-entire",
                                   (self.position, self.pool, (liquidity, 1, 1, run.deadline())),
                                   (self.position, self.pool), self.managed_state, sender=bob)
        receipt = self.send("composed-lp-decrease", accounting_outcomes.DECREASE,
                            self.position, self.pool, (delta, 1, 1, run.deadline()), sender=bob)
        withdrawn = [updated - prior for updated, prior in zip(self.balances(bob), increased)]
        # v4 rounds the two deposit amounts up and the same withdrawal amounts down.
        require(all(amount > 0 and 0 <= paid - amount <= 1 for amount, paid in zip(withdrawn, debit)),
                "composed liquidity withdrawal did not return the added principal within rounding")
        self.check_liquidity_change(receipt, indexed, original_leg, original_liquidity + delta, original_liquidity,
                                    ZERO, withdrawn, (0, 0))

    def fund_global_rewards(self, *, record=True):
        run = self.run
        pending_staker_rewards = "pendingStakerRewards(address)(uint256)"
        remaining = []
        for index, token in enumerate(self.assets):
            unfunded = self.amount(UNFUNDED, token)
            require(unfunded > self.unfunded_baseline[index], "composed swap did not create a global funding liability")
            require(int(run.scalar(self.hook, pending_staker_rewards, token)) > 0,
                    "composed General V2 hook has no pending staker fees")
            self.send(f"composed-global-fund-currency{index}" if record else None, accounting_outcomes.SETTLE_PUBLIC,
                      token, MAX, sender=run.liquidator)
            remaining.append(self.amount(UNFUNDED, token))
            require(remaining[-1] <= self.unfunded_baseline[index], "composed swap rewards remain unfunded")
            require(int(run.scalar(self.hook, pending_staker_rewards, token)) == 0,
                    "composed General V2 hook staker fees remain unsettled")
        # Funding can also clear liabilities inherited at the original fork block.
        # Later trades must add to the settled balance, which begins a new round.
        self.unfunded_baseline = remaining

    def managed_state(self):
        run = self.run
        leg = self.view(LP_LEG, self.position, self.pool)
        posm = run.scalar(leg[0], "positionManager()(address)")
        return dict(leg=leg, gauge=self.view(accounting_outcomes.GAUGE, self.pool),
                    streams=[self.view(coverage_markets.STREAM, self.pool, slot) for slot in (0, 1)],
                    binding=self.view(POSM_BINDING, self.posm_id), posmOwner=run.scalar(posm, OWNER, self.posm_id),
                    posmLiquidity=run.scalar(posm, "getPositionLiquidity(uint256)(uint128)", self.posm_id),
                    poolLiquidity=run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", self.pool),
                    approvals=accounting_outcomes.position_approvals(run, leg[0], posm, self.assets, self.posm_id,
                                                                    payer=run.bob),
                    holdings=[self.balances(account) for account in (run.bob, run.diamond, leg[0], run.pool_manager)])

    def exit_managed_liquidity(self):
        run = self.run
        liquidity = int(self.view(LP_LEG, self.position, self.pool)[4])
        expected = accounting_outcomes.in_range_currency0(self, liquidity, deposit=False)
        args = (self.position, self.pool, expected + 1, 1, run.deadline())
        accounting_outcomes.reject(run, "accounting-exit-minimum", args, (expected + 1, expected), self.managed_state,
                                   sender=run.bob,
                                   required_calls=[accounting_outcomes.successful_call(run.diamond, "checkpointGaugePool(bytes32)")])
        before = self.balances(run.bob)
        fees = list(map(int, run.call(run.diamond, NATIVE_FEES, self.position, self.pool)))
        pool_liquidity = int(run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", self.pool))
        receipt = self.send("composed-lp-exit", accounting_outcomes.EXIT, self.position, self.pool, expected, 1,
                            args[-1], sender=run.bob)
        received = [after - prior for after, prior in zip(self.balances(run.bob), before)]
        require(received[0] == expected + fees[0] and received[1] > fees[1]
                and int(run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", self.pool)) == pool_liquidity - liquidity
                and int(self.view(POSM_BINDING, self.posm_id), 16) == 0
                and int(self.view(LP_LEG, self.position, self.pool)[4]) == 0
                and list(event_words(receipt, run.diamond,
                    "ManagedLiquidityExited(uint256,bytes32,uint256,(uint128,uint128,address,address,uint256,uint256,uint256,uint256))",
                    [hex(self.position), self.pool, hex(self.posm_id)], 8))
                == [[liquidity, 0, 0, int(run.bob, 16), 0, received[0], 0, received[1]]],
                "composed LP exit did not settle fees, return principal and remove the original range")

    def staking_state(self):
        run = self.run
        account = self.view("stakingCustodyAccount()(bytes32)")
        return dict(stake=self.view(STAKE_POSITION, self.position), totalStake=self.amount("totalStaked()(uint256)"),
                    allocation=run.call(run.diamond, ALLOCATIONS, self.position),
                    stakingCustody=self.amount(RESERVED, account, run.statics),
                    globalReserve=self.amount(accounting_outcomes.GLOBAL_RESERVE, run.statics),
                    wallet=self.balance(run.statics, run.bob), diamond=self.balance(run.statics, run.diamond),
                    pendingGlobal=self.global_rewards())

    def check_allocation_and_unstake(self):
        run = self.run
        signature = accounting_outcomes.SET_ALLOCATION

        def state():
            weight = self.view(coverage_markets.POOL_WEIGHT, self.pool)
            # The preview at index 5 accrues with time. The stored weight and
            # checkpoint cursor must roll back together with the reward books.
            return self.staking_state() | dict(weight=weight[:5] + weight[6:], reserve=self.view(GAUGE_RESERVE),
                                               allocatorStream=self.view(ALLOCATOR_STREAM, self.pool, 1),
                                               lpStreams=[self.view(coverage_markets.STREAM, self.pool, s) for s in (0, 1)])

        prior_global, prior_allocator = self.global_rewards(), self.allocator_reward()
        require(min(prior_global) > 0 and prior_allocator > 0, "allocation retry needs earned rewards")
        self.send(None, signature, self.position, [self.pool], [STAKE], sender=run.bob)
        cutoff = int(run.call(run.diamond, ALLOCATIONS, self.position)[0])
        reduced, increased = STAKE // 2, STAKE * 3 // 4
        self.send("accounting-allocation-reduce", signature, self.position, [self.pool], [reduced], sender=run.bob)
        for label, amount in (("reduction", reduced), ("increase", increased)):
            if label == "increase":
                require(self.now() < cutoff - 1, "allocation reduction missed the cooldown window")
                run.rpc("evm_setNextBlockTimestamp", [cutoff - 1])
                args = (self.position, [self.pool], [increased])
                receipt = accounting_outcomes.reject(run, "accounting-allocation-cooldown", args,
                    (self.pool, reduced, increased), state, sender=run.bob)
                require(accounting_outcomes.mined_timestamp(run, receipt) == cutoff - 1,
                        "gauge allocation rejection missed the pre-boundary block")
                run.rpc("evm_setNextBlockTimestamp", [cutoff])
                receipt = self.send("accounting-allocation-increase", signature, *args, sender=run.bob)
                require(accounting_outcomes.mined_timestamp(run, receipt) == cutoff,
                        "gauge allocation retry missed the cooldown boundary")
            next_at, allocated, active, locked = run.call(run.diamond, ALLOCATIONS, self.position)
            expected = cutoff if label == "reduction" else cutoff + self.amount("gaugeAllocationCooldown()(uint40)")
            require(int(next_at) == expected and int(allocated) == int(locked) == amount and len(active) == 1
                    and active[0][0].lower() == self.pool.lower() and int(active[0][1]) == amount
                    and int(self.view(coverage_markets.POOL_WEIGHT, self.pool)[0]) == amount
                    and self.global_rewards() == prior_global and self.allocator_reward() >= prior_allocator,
                    f"allocation {label} changed historical earnings or recorded the wrong weight")

        free = STAKE - increased
        accounting_outcomes.reject(run, "accounting-unstake-locked", (self.position, free + 1, run.bob),
                                   (free + 1, free), self.staking_state, sender=run.bob)
        self.withdraw_stake("accounting-unstake-free", free, increased)
        require(int(run.call(run.diamond, ALLOCATIONS, self.position)[3]) == increased,
                "withdrawing free stake changed the locked allocation")
        return increased

    def withdraw_stake(self, label, amount, remaining):
        run = self.run
        before = self.staking_state()
        receipt = self.pay(label, run.bob, accounting_outcomes.UNSTAKE, (self.position, amount, run.bob),
                           run.bob, [run.statics], [amount])
        after = self.staking_state()
        require(int(after["stake"][0]) == remaining
                and all(before[key] - after[key] == amount
                        for key in ("totalStake", "stakingCustody", "globalReserve", "diamond"))
                and after["pendingGlobal"] == before["pendingGlobal"]
                and list(event_words(receipt, run.diamond, "Unstaked(uint256,address,uint256,uint256)",
                                     [hex(self.position), run.bob], 2)) == [[amount, remaining]],
                f"{label} did not reconcile principal, custody and earned rewards")

    def unwind_position(self):
        run = self.run
        self.adjust_managed_liquidity()
        fee_lifecycle.check_zero_public_settlement(self, self.assets[0])
        self.fund_global_rewards()
        remaining_stake = self.check_allocation_and_unstake()
        self.send("composed-deallocate", "setGaugeAllocations(uint256,bytes32[],uint256[])",
                  self.position, [], [], sender=run.bob)
        run.govern("composed-decommission-start", "beginGeneralPoolDecommission(bytes32)", self.pool)
        self.reject_finalization("accounting-decommission-active-pol", (self.pool, 1))
        self.exit_managed_liquidity()
        accounting_outcomes.reconcile_surplus(self, reject_unpaid=True)
        self.send(None, accounting_outcomes.EXIT, self.reward_leg, self.pool, 1, 1, run.deadline())
        accounting_outcomes.reject_unresolved_position(self, self.reward_leg)
        supplemental_reward = coverage_markets.settle_reward_leg(run, self.pool, self.reward_leg)
        self.send("coverage-statics-forfeit-exit", accounting_outcomes.EXIT, self.protocol_forfeit_leg,
                  self.pool, 1, 1, run.deadline())
        self.protocol_forfeit = coverage_markets.settle_protocol_reward_leg(self, self.protocol_forfeit_leg)
        settlement = accounting_outcomes.BatchSettlement(self)
        settlement.reject_late_minimum()
        lp = settlement.claim_lp()
        self.protocol_reward_paid = lp[0] + supplemental_reward
        allocator = [self.allocator_reward()]
        self.pay("composed-allocator-claim", run.bob, "claimGaugeAllocatorRewards(uint256,bytes32,uint8[],uint256[],address)",
                 (self.position, self.pool, [1], allocator, run.bob), run.bob, [run.weth], allocator)
        self.send("composed-allocator-dust", "forfeitGaugeAllocatorReward(uint256,bytes32,uint8)",
                  self.position, self.pool, 1, sender=run.bob)
        settlement.claim_global()
        self.send("composed-slot-reconcile-0", accounting_outcomes.RECONCILE, self.pool, 0, sender=run.liquidator)
        accounting_outcomes.reconcile_surplus(self, reject_unpaid=False)
        self.withdraw_stake("composed-unstake", remaining_stake, 0)
        self.reconcile_position()
        self.send("composed-position-close", "closePosition(uint256)", self.position, sender=run.bob)
        require(not self.view(POSITION_STATE, self.position)[0], "composed position still exists after close")

    def reconcile_position(self):
        run = self.run
        _, allocated, active, locked = run.call(run.diamond, ALLOCATIONS, self.position)
        require(int(allocated) == int(locked) == 0 and not active, "composed gauge allocation remains")
        for view in ("positionGaugePools", "positionGaugeAllocatorPools"):
            require(not self.view(f"{view}(uint256,uint256,uint256)(bytes32[],uint256)", self.position, 0, 10),
                    f"composed position remains in {view}")
        account = self.view("stakingCustodyAccount()(bytes32)")
        state = self.view(POSITION_STATE, self.position)
        require(state[0] and int(state[2]) == int(state[3]) == 0
                and self.view("isPositionClosable(uint256)(bool)", self.position)
                and self.amount(RESERVED, account, run.statics) == self.staking_baseline
                and int(self.view("posmBinding(uint256)(bytes32)", self.posm_id), 16) == 0,
                "composed position has outstanding legs, POSM binding, or custody")

    def finish_pool(self):
        run = self.run
        before_close = self.finalization_state()
        receipt = run.govern("composed-pol-close", "closeProtocolPolPosition(uint256,uint256,uint256,uint256)",
                             self.pol_id, 0, 0, run.deadline())
        (returned,) = list(event_words(receipt, run.diamond, "ProtocolPolPositionClosed(bytes32,uint256,uint256,uint256)",
                                      [self.pool, hex(self.pol_id)], 2))
        before = self.finalization_state()
        require(min(returned) > 0 and not before["polPosition"][7]
                and [after - prior for after, prior in zip(before["polCustody"], before_close["polCustody"])] == returned,
                "closing the active POL position did not return its principal to reserved inventory")
        receipt = run.govern("composed-decommission-finish", accounting_outcomes.FINALIZE, self.pool)
        after = self.finalization_state()
        routed = before["polCustody"]
        require(min(routed) > 0 and before["pendingPol"] == [0, 0]
                and all(tuple(map(int, revenue)) == (0, 0, 0, 0) for revenue in before["hookRevenue"])
                and after["polCustody"] == [0, 0] and after["diamond"] == before["diamond"]
                and after["globalReserve"] == before["globalReserve"]
                and all([new - old for new, old in zip(after[key], before[key])] == routed
                        for key in ("feeCustody", "treasury"))
                and list(event_words(receipt, run.diamond, "GeneralPoolDecommissionFinalized(bytes32,address,address,uint256,uint256)",
                                     [self.pool, *self.assets], 2)) == [routed],
                "decommission finalization did not move all retained POL into Treasury exactly once")
        self.reject_finalization("accounting-decommission-finalized", (self.pool,))
        treasury = self.view("treasury()(address)")
        for index, token in enumerate(self.assets):
            credit = self.creator_credit(token)
            self.pay(f"composed-creator-claim-currency{index}", run.liquidator,
                     "claimCreatorRevenue(bytes32,address,address,uint256)",
                     (self.pool, token, run.bob, credit), run.bob, [token], [credit])
            accrued = self.amount("treasuryAccrued(address)(uint256)", token)
            self.pay(f"composed-treasury-distribute-currency{index}", run.liquidator,
                     "distributeTreasuryFees(address)", (token,), treasury, [token], [accrued])
            require(self.creator_credit(token) == self.amount(RESERVED, self.pol_account, token) == 0
                    and all(int(amount) == 0 for amount in run.scalar(self.hook, REVENUE, self.pool, token))
                    and int(run.scalar(self.hook, "pendingProtocolPol(bytes32,address)(uint256)", self.pool, token)) == 0
                    and self.amount("treasuryAccrued(address)(uint256)", token) == 0
                    and self.amount("totalCreatorRevenue(address)(uint256)", token) == self.creator_baseline[index]
                    and self.amount("globalReservedByToken(address)(uint256)", token) <= self.balance(token, run.diamond),
                    "composed terminal pool fee or custody accounting mismatch")
        self.reconcile_gauge()
        self.reconcile_custody()
        pool = self.view(POOL, self.pool)
        require(pool[3] and pool[6].lower() == run.bob.lower() and int(pool[10]) == 0
                and not self.view(POL_POSITION, self.pol_id)[7]
                and int(run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", self.pool)) == 0,
                "composed pool still has active liquidity or POL")

    def finalization_state(self):
        run = self.run
        fee_account = self.view(FEE_ACCOUNT)
        return dict(pool=self.view(POOL, self.pool), polIds=self.view(POL_IDS, self.pool),
                    polPosition=self.view(POL_POSITION, self.pol_id),
                    polCustody=[self.amount(RESERVED, self.pol_account, asset) for asset in self.assets],
                    feeCustody=[self.amount(RESERVED, fee_account, asset) for asset in self.assets],
                    treasury=[self.amount(coverage_markets.TREASURY, asset) for asset in self.assets],
                    hookRevenue=[run.scalar(self.hook, REVENUE, self.pool, asset) for asset in self.assets],
                    pendingPol=[int(run.scalar(self.hook, PENDING_POL, self.pool, asset)) for asset in self.assets],
                    diamond=self.balances(run.diamond),
                    globalReserve=[self.amount(accounting_outcomes.GLOBAL_RESERVE, asset) for asset in self.assets])

    def reject_finalization(self, label, args):
        accounting_outcomes.reject(self.run, label, (self.pool,), args, self.finalization_state)

    def reconcile_gauge(self):
        gauge = self.view("gaugePool(bytes32)((bool,bool,uint40,int24,uint128,uint64,uint64))", self.pool)
        require(gauge[1] and all(int(amount) == 0 for amount in gauge[4:7]), "composed gauge is not empty and stopped")
        for slot, token in enumerate((self.run.statics, self.run.weth)):
            stream = self.view(coverage_markets.STREAM, self.pool, slot)
            account, assigned = self.run.call(self.run.diamond, coverage_markets.REWARD_ACCOUNT, self.pool, slot)
            require(assigned and all(int(amount) == 0 for amount in stream[10:13])
                    and self.amount(RESERVED, account, token) == 0, "composed LP stream has residual liability")
        allocator = self.view(ALLOCATOR_STREAM, self.pool, 1)
        account = accounting_outcomes.allocator_account(self.pool)
        require(allocator[11] and int(allocator[6]) == int(allocator[7])
                and int(allocator[9]) == int(allocator[10]) == 0
                and self.amount(RESERVED, account, self.run.weth) == 0,
                "composed allocator stream has residual liability")

    def fee_custody_difference(self):
        account = self.view(FEE_ACCOUNT)
        differences = []
        for token in self.assets:
            custody = self.amount(RESERVED, account, token)
            # Funded rewards include the Treasury balance and exclude hook claims awaiting settlement.
            booked = (self.amount("fundedGlobalRewards(address)(uint256)", token)
                      + self.amount("totalCreatorRevenue(address)(uint256)", token))
            require(booked <= custody <= self.amount("globalReservedByToken(address)(uint256)", token),
                    "composed fee custody does not cover the funded reward and creator books")
            differences.append(custody - booked)
        return differences

    def gauge_custody(self):
        token = self.run.statics
        reserve = self.view(GAUGE_RESERVE)
        available, deferred, committed = map(int, reserve[11:14])
        custody = self.amount(RESERVED, self.view(GAUGE_ACCOUNT), token)
        tracked = available + deferred + committed
        require(custody <= min(tracked, self.amount("globalReservedByToken(address)(uint256)", token)),
                "composed gauge custody exceeds the STATICS reserve book")
        return tracked, custody

    def reconcile_custody(self):
        require(self.fee_custody_difference() == self.fee_baseline,
                "composed fee custody did not reconcile to the funded reward and creator books")
        booked, custody = self.gauge_custody()
        booked_before, custody_before = self.gauge_baseline
        # Other gauge pools can hold part of the committed reserve in their own reward accounts.
        retained = GAUGE_FUNDING - self.protocol_reward_paid
        require(booked == booked_before + retained and custody == custody_before + retained,
                "composed gauge custody did not reconcile funding, routed rewards and payouts")


def exercise(run, handover):
    lifecycle = ComposedLifecycle(run)
    lifecycle.open()
    lifecycle.accrue()
    require(lifecycle.view(OWNER, lifecycle.position).lower() == run.alice.lower(),
            "composed funded position is not owned by Alice at handover")
    handover(run, lifecycle.position, lifecycle.pool, lifecycle.key)
    require(lifecycle.view(OWNER, lifecycle.position).lower() == run.bob.lower(),
            "composed funded position did not reach Bob at handover")
    accounting_outcomes.settle_initial_batch(lifecycle)
    fee_lifecycle.exercise(lifecycle)
    lifecycle.settle_pool_fees()
    lifecycle.transfer_creator()
    lifecycle.unwind_position()
    lifecycle.finish_pool()
    coverage_markets.checkpoint_protocol_forfeit_maturity(lifecycle, lifecycle.protocol_forfeit)
