"""Exercise a live WETH/STATICS General V2 position inside the caller's snapshot."""
from execution_evidence import require
from phase_two_runtime import GENERAL, MAX, POOL, Q96, ZERO, command, data, keccak

UNIT = 10**18
DAY = 86400
STAKE = 1000 * UNIT
REWARD_FUNDING = 7 * UNIT
ALLOCATOR_SHARE_BPS = 2500
ALLOCATIONS = "gaugePositionAllocations(uint256)(uint40,uint256,(bytes32,uint256,bytes32)[],uint256)"
GAUGE_RESERVE = (
    "gaugeReserve()((bool,uint16,uint16,uint40,uint40,uint40,uint40,uint40,uint40,uint64,"
    "uint40,uint256,uint256,uint256,uint256,uint256,uint256,uint256,uint256))"
)
LP_LEG = "lpLeg(uint256,bytes32)((address,uint256,int24,int24,uint128,uint256[5],uint256[5],uint256[5]))"
LP_REWARDS = "previewLpRewards(uint256,bytes32)((uint8,address[5],uint256[5]))"
ALLOCATOR_REWARDS = "previewGaugeAllocatorRewards(uint256,bytes32,uint8[])((uint8,address,uint256,uint256)[])"
ALLOCATOR_STREAM = (
    "gaugeAllocatorReward(bytes32,uint8)((address,bytes32,uint64,uint40,uint40,uint40,"
    "uint256,uint256,uint256,uint256,uint256,bool))"
)
POL_POSITION = "protocolPolPosition(uint256)((uint256,bytes32,address,uint256,int24,int24,uint128,bool))"
REVENUE = "pendingFeeDistribution(bytes32,address)((uint256,uint256,uint256,uint256))"
POSITION_STATE = "positionState(uint256)((bool,uint256,uint256,uint256))"
OWNER = "ownerOf(uint256)(address)"
STAKE_POSITION = "stakePosition(uint256)((uint256,uint16,uint256,uint256))"
RESERVED = "reservedByAccount(bytes32,address)(uint256)"
UNFUNDED = "unfundedSwapRewards(address)(uint256)"

MANDATORY = {
    "composed-pool-create", "composed-stake", "composed-gauge-fund", "composed-gauge-schedule",
    "composed-allocate", "composed-lp-open", "composed-slot-append", "composed-allocator-share",
    "composed-direct-fund", "composed-pol-activate", "composed-staker-checkpoint",
    "composed-swap-currency0", "composed-swap-currency1", "composed-gauge-checkpoint",
    "composed-pol-open", "composed-creator-propose", "composed-creator-accept", "composed-deallocate",
    "composed-decommission-start", "composed-lp-exit", "composed-lp-claim", "composed-allocator-claim",
    "composed-allocator-dust", "composed-global-claim", "composed-slot-reconcile-0",
    "composed-slot-reconcile-1", "composed-unstake", "composed-position-close",
    "composed-pol-close", "composed-decommission-finish",
} | {
    f"composed-{step}-currency{index}"
    for step in ("pol-settle", "revenue-settle", "global-fund", "creator-claim", "treasury-distribute")
    for index in (0, 1)
}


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
        self.send("composed-gauge-fund", "fundGaugeReserve(uint256)", 100 * UNIT)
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

    def open(self):
        run = self.run
        fee = self.amount("poolCreationFee()(uint256)")
        require(fee > 0, "composed pool creation must be permissionless")
        lp_fee, spacing = 3000, 60
        params = (*self.assets, lp_fee, spacing, Q96, (500, 500), run.alice, False, 9401, run.deadline())
        self.key = (*self.assets, lp_fee, spacing, self.hook)
        self.pool = run.pool_id(self.key)
        self.send("composed-pool-create", f"createPool({GENERAL},bytes)", params, "0x", value=fee)
        pool = self.view(POOL, self.pool)
        require(pool[0].lower() == self.pool.lower() and pool[1][4].lower() == self.hook.lower()
                and int(pool[2]) == 2 and not pool[3] and pool[6].lower() == run.alice.lower(),
                "composed pool was not registered as Alice's active General V2 pool")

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

    def accrue(self):
        run = self.run
        run.govern(None, "setGaugeRewardAssetAllowed(address,bool)", run.weth, True)
        self.send("composed-slot-append", "appendPoolRewardAsset(bytes32,address)", self.pool, run.weth)
        self.send("composed-allocator-share", "setPoolRewardAllocatorShare(bytes32,uint8,uint16)",
                  self.pool, 1, ALLOCATOR_SHARE_BPS)
        duration = self.amount("gaugeRewardDuration()(uint40)")
        self.send("composed-direct-fund", "fundPoolReward(bytes32,uint8,uint256,uint40,uint16)",
                  self.pool, 1, REWARD_FUNDING, duration, ALLOCATOR_SHARE_BPS)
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
        require(all(amount > 0 for amount in self.lp_rewards()), "composed LP slot rewards not live")
        require(self.allocator_reward() > 0, "composed allocator reward not live")
        require(all(amount > 0 for amount in self.global_rewards()), "composed global rewards not live")
        native_fees = run.call(run.diamond, "previewNativeLpFees(uint256,bytes32)(uint256,uint256)",
                               self.position, self.pool)
        require(all(int(amount) > 0 for amount in native_fees), "composed native v4 LP fees not live")

    def settle_pool_fees(self):
        run = self.run
        self.pol_account = self.view("protocolPolCustodyAccount(bytes32)(bytes32)", self.pool)
        self.creator_baseline = [self.amount("totalCreatorRevenue(address)(uint256)", token) for token in self.assets]
        reserves = []
        for index, token in enumerate(self.assets):
            pol = int(run.scalar(self.hook, "pendingProtocolPol(bytes32,address)(uint256)", self.pool, token))
            creator = int(run.scalar(self.hook, REVENUE, self.pool, token)[2])
            require(pol > 0 and creator > 0, "composed swap did not accrue POL and creator fees")
            self.send(f"composed-pol-settle-currency{index}", "settleProtocolPoolPol(bytes32,address,uint256)",
                      self.pool, token, 0, sender=run.liquidator)
            self.send(f"composed-revenue-settle-currency{index}", "settleProtocolPoolRevenue(bytes32,address)",
                      self.pool, token, sender=run.liquidator)
            require(self.amount(RESERVED, self.pol_account, token) == pol and self.creator_credit(token) == creator,
                    "composed pool fee settlement changed the amounts accrued")
            reserves.append(pol)
        run.govern("composed-pol-open", "openProtocolPolPosition((bytes32,int24,int24,uint128,uint256,uint256,uint256))",
                   (self.pool, -600, 600, 10**12, *reserves, run.deadline()))
        ids = self.view("protocolPolPositionIds(bytes32)(uint256[])", self.pool)
        require(len(ids) == 1 and self.view(POL_POSITION, ids[0])[7], "composed POL position did not open")
        self.pol_id = int(ids[0])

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
        self.send(label, signature, *args, sender=sender)
        paid = [self.balance(asset, receiver) - prior for asset, prior in zip(assets, before)]
        require(paid == amounts, f"{label} payout did not match the accrued amounts")

    def unwind_position(self):
        run = self.run
        for index, token in enumerate(self.assets):
            unfunded = self.amount(UNFUNDED, token)
            require(unfunded > self.unfunded_baseline[index], "composed swap did not create a global funding liability")
            self.send(f"composed-global-fund-currency{index}", "settlePublicSwapRewards(address,uint256)",
                      token, MAX, sender=run.liquidator)
            require(self.amount(UNFUNDED, token) <= self.unfunded_baseline[index], "composed swap rewards remain unfunded")
        self.send("composed-deallocate", "setGaugeAllocations(uint256,bytes32[],uint256[])",
                  self.position, [], [], sender=run.bob)
        run.govern("composed-decommission-start", "beginGeneralPoolDecommission(bytes32)", self.pool)
        before = self.balances(run.bob)
        self.send("composed-lp-exit", "exitLiquidity(uint256,bytes32,uint256,uint256,uint256)",
                  self.position, self.pool, 1, 1, run.deadline(), sender=run.bob)
        require(all(after > prior for after, prior in zip(self.balances(run.bob), before)),
                "composed LP exit did not return both currencies to Bob")

        lp = self.lp_rewards()
        self.pay("composed-lp-claim", run.bob, "claimLpRewards(uint256,bytes32,uint8[],uint256[],address)",
                 (self.position, self.pool, [0, 1], lp, run.bob), run.bob, [run.statics, run.weth], lp)
        allocator = [self.allocator_reward()]
        self.pay("composed-allocator-claim", run.bob, "claimGaugeAllocatorRewards(uint256,bytes32,uint8[],uint256[],address)",
                 (self.position, self.pool, [1], allocator, run.bob), run.bob, [run.weth], allocator)
        self.send("composed-allocator-dust", "forfeitGaugeAllocatorReward(uint256,bytes32,uint8)",
                  self.position, self.pool, 1, sender=run.bob)
        pending = self.global_rewards()
        self.pay("composed-global-claim", run.bob, "claimRewards(uint256,address[],address,uint256[])",
                 (self.position, self.assets, run.bob, pending), run.bob, self.assets, pending)
        require(self.global_rewards() == [0, 0], "composed global rewards remain claimable")
        for slot in (0, 1):
            self.send(f"composed-slot-reconcile-{slot}", "reconcilePoolRewardSurplus(bytes32,uint8)",
                      self.pool, slot, sender=run.liquidator)
        self.pay("composed-unstake", run.bob, "unstake(uint256,uint256,address)",
                 (self.position, STAKE, run.bob), run.bob, [run.statics], [STAKE])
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
        run.govern("composed-pol-close", "closeProtocolPolPosition(uint256,uint256,uint256,uint256)",
                   self.pol_id, 0, 0, run.deadline())
        run.govern("composed-decommission-finish", "finalizeGeneralPoolDecommission(bytes32)", self.pool)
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
        pool = self.view(POOL, self.pool)
        require(pool[3] and pool[6].lower() == run.bob.lower() and int(pool[10]) == 0
                and not self.view(POL_POSITION, self.pol_id)[7]
                and int(run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", self.pool)) == 0,
                "composed pool still has active liquidity or POL")

    def reconcile_gauge(self):
        gauge = self.view("gaugePool(bytes32)((bool,bool,uint40,int24,uint128,uint64,uint64))", self.pool)
        require(gauge[1] and all(int(amount) == 0 for amount in gauge[4:7]), "composed gauge is not empty and stopped")
        for slot, token in enumerate((self.run.statics, self.run.weth)):
            stream = self.view(
                "poolRewardStream(bytes32,uint8)((bool,uint8,address,uint40,uint40,uint40,uint256,uint256,"
                "uint256,uint256,uint256,uint256,uint256,uint256))", self.pool, slot)
            account, assigned = self.run.call(self.run.diamond, "poolRewardCustodyAccount(bytes32,uint8)(bytes32,bool)",
                                              self.pool, slot)
            require(assigned and all(int(amount) == 0 for amount in stream[10:13])
                    and self.amount(RESERVED, account, token) == 0, "composed LP stream has residual liability")
        allocator = self.view(ALLOCATOR_STREAM, self.pool, 1)
        domain = "0x" + keccak(b"statics.custody.account.gauge.bribes.v1").hex()
        encoded_account = command("cast", "abi-encode", "f(bytes32,bytes32,uint8)", domain, self.pool, "1")
        account = "0x" + keccak(bytes.fromhex(encoded_account[2:])).hex()
        require(allocator[11] and int(allocator[6]) == int(allocator[7])
                and int(allocator[9]) == int(allocator[10]) == 0
                and self.amount(RESERVED, account, self.run.weth) == 0,
                "composed allocator stream has residual liability")


def exercise(run, handover):
    lifecycle = ComposedLifecycle(run)
    lifecycle.open()
    lifecycle.accrue()
    lifecycle.settle_pool_fees()
    require(lifecycle.view(OWNER, lifecycle.position).lower() == run.alice.lower(),
            "composed funded position is not owned by Alice at handover")
    handover(run, lifecycle.position, lifecycle.pool, lifecycle.key)
    require(lifecycle.view(OWNER, lifecycle.position).lower() == run.bob.lower(),
            "composed funded position did not reach Bob at handover")
    lifecycle.transfer_creator()
    lifecycle.unwind_position()
    lifecycle.finish_pool()
