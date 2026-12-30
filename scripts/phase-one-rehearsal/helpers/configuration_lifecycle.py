"""Exercise the deployed Safe's governance and configuration paths."""

from accounting_outcomes import ALLOWANCE, GLOBAL_RESERVE, REWARD_BOOK, successful_call
from execution_evidence import calls, read_inside, require
from lifecycle_outcomes import (
    LIQUIDITY_INCREMENT, LIQUIDITY_INPUT_CAP, balances, liquidity_inputs, public_swap_args, public_swap_state,
    reject, require_swap_resume,
)
from phase_two_runtime import (
    GAUGE_RESERVE, LP_LEG, OWNER, POOL, POSITION_STATE, RESERVED, REVENUE, STAKE_POSITION, data, event_words, keccak,
)
from position_lifecycle import _owner_positions

GUARDIAN = "guardian()(address)"
PAUSED_ACTIONS = "pausedActions()(uint256)"
SWAPS_PAUSED = "protocolSwapsPaused()(bool)"
QUARANTINED = "isProtocolPoolQuarantined(bytes32)(bool)"
SWAPS_BLOCKED = "protocolPoolSwapsBlocked(bytes32)(bool)"
CREATE_STAKE = "createAndStake(uint256,address,address[])"
CREATE_MODULE_POSITION = "createPositionForModule(address,bytes32,bytes32)"
CREATE_STAKE_RESTRICTION = "RewardAssetRestricted(address)"
POSITION_FEE = "positionCreationFee()(uint256)"
SET_POSITION_FEE = "setPositionCreationFee(uint256)"
POSITION_REWARDS = "positionRewardAssets(uint256)(address[])"
REWARD_SELECTION = "rewardSelection(uint256,address)((bool,uint256,uint256,uint256,uint256,uint40))"
REWARD_RESTRICTED = "rewardRestricted(address)(bool)"
RESTRICTION_NONCE = "rewardRestrictionNonce(address)(uint64)"
PAUSE_ACTIONS = (("liquidity", 1 << 5), ("treasury", 1 << 6), ("stake", 1 << 7))
SETTINGS = (
    ("position-fee", "setPositionCreationFee(uint256)", "positionCreationFee()(uint256)", 2 * 10**15, 3 * 10**15),
    ("non-swap-share", "setNonSwapStakerShareBps(uint16)", "nonSwapStakerShareBps()(uint16)", 6000, 6001),
    ("pol-fee", "setProtocolPolActivationFee(uint256)", "protocolPolActivationFee()(uint256)", 2 * 10**17, 3 * 10**17),
    ("gauge-duration", "setGaugeRewardDuration(uint40)", "gaugeRewardDuration()(uint40)", 8 * 86400, 9 * 86400),
    ("gauge-cooldown", "setGaugeAllocationCooldown(uint40)", "gaugeAllocationCooldown()(uint40)", 7200, 3600),
)
CONTROLS = (
    "config-guardian",
    *(f"config-{verb}-{action}" for action, _ in PAUSE_ACTIONS for verb in ("pause", "resume")),
    "config-pool-quarantine", "config-pool-release", "config-swap-pause", "config-swap-resume",
    "config-guardian-restore",
)
CONFIGURE = (
    *(f"config-{name}" for name, *_ in SETTINGS),
    "config-maintenance", "config-treasury", "config-gauge-release",
)
REWARD_POLICY = (
    "config-reward-opt-in", "config-stake", "config-reward-restriction-add",
    "config-reward-opt-out", "config-unstake", "config-reward-restriction-remove",
)


def _expect_swaps(run, pool_id, paused, quarantined):
    diamond = run.diamond
    require(run.scalar(diamond, SWAPS_PAUSED) is paused, "global swap pause readback mismatch")
    require(run.scalar(diamond, QUARANTINED, pool_id) is quarantined, "pool quarantine readback mismatch")
    require(run.scalar(diamond, SWAPS_BLOCKED, pool_id) is (paused or quarantined),
            "pool swap availability readback mismatch")


def _pause_operation(run, action, mask, pool_id, key, position_id):
    diamond = run.diamond
    if action == "liquidity":
        def state():
            return {
                "leg": run.scalar(diamond, LP_LEG, position_id, pool_id),
                "liquidity": run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", pool_id),
                **liquidity_inputs(run, key[:2], run.bob),
            }

        args = (position_id, pool_id, (LIQUIDITY_INCREMENT, LIQUIDITY_INPUT_CAP, LIQUIDITY_INPUT_CAP, run.deadline()))
        reject(run, "policy-liquidity-pause-denied", args, (mask,), state, target=diamond, sender=run.bob)
    elif action == "treasury":
        hook, asset = key[4], key[0]

        def state():
            return {
                "pending": run.scalar(hook, REVENUE, pool_id, asset),
                "creator": run.scalar(diamond, "creatorRevenue(bytes32,address)(uint256)", pool_id, asset),
                "treasury": run.scalar(diamond, "treasuryAccrued(address)(uint256)", asset),
                "custody": balances(run, (asset,), diamond),
                "caller": balances(run, (asset,), run.liquidator),
            }

        require(sum(map(int, run.scalar(hook, REVENUE, pool_id, asset))) > 0,
                "treasury pause needs accrued pool revenue")
        reject(run, "policy-treasury-pause-denied", (pool_id, asset), (mask,), state,
               target=diamond, sender=run.liquidator)


def controls(run, pool_id, position_id):
    """Exercise the guardian and Safe while the owned General V2 position is active."""
    diamond = run.diamond
    registered_id, key, kind, decommissioned, *_ = run.scalar(diamond, POOL, pool_id)
    require(registered_id.lower() == pool_id.lower() and int(kind) == 2 and not decommissioned
            and {asset.lower() for asset in key[:2]} == {run.weth.lower(), run.statics.lower()}
            and key[4].lower() == run.candidate["generalHookV2"].lower(),
            "governance controls need the active WETH/STATICS General V2 pool")
    require(int(run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", pool_id)) > 0,
            "governance controls need live pool liquidity")
    _expect_swaps(run, pool_id, paused=False, quarantined=False)

    baseline = int(run.scalar(diamond, PAUSED_ACTIONS))
    require(all(baseline & mask == 0 for _, mask in PAUSE_ACTIONS),
            "governance controls need liquidity, treasury and stake actions available")
    require(run.scalar(diamond, OWNER, position_id).lower() == run.bob.lower(),
            "liquidity pause requires Bob to own the live position")
    for token in key[:2]:
        run.send(None, token, data("transfer(address,uint256)", run.bob, LIQUIDITY_INPUT_CAP), sender=run.alice)
        run.approve(token, diamond, sender=run.bob, amount=LIQUIDITY_INPUT_CAP)
    liquidity_inputs(run, key[:2], run.bob)
    previous_guardian = run.scalar(diamond, GUARDIAN)
    guardian = next(actor for actor in (run.executor, run.alice, run.bob)
                    if actor.lower() not in (previous_guardian.lower(), run.owner.lower()))
    run.govern("config-guardian", "setGuardian(address)", guardian)
    require(run.scalar(diamond, GUARDIAN).lower() == guardian.lower(), "guardian update missing")

    def pause_state():
        return {"guardian": run.scalar(diamond, GUARDIAN), "actions": run.scalar(diamond, PAUSED_ACTIONS)}

    reject(run, "policy-guardian-pause-denied", (PAUSE_ACTIONS[0][1],), (run.liquidator,), pause_state,
           target=diamond, sender=run.liquidator)
    for action, mask in PAUSE_ACTIONS:
        run.send(f"config-pause-{action}", diamond, data("pause(uint256)", mask), sender=guardian)
        require(run.scalar(diamond, "isPaused(uint256)(bool)", mask) is True
                and int(run.scalar(diamond, PAUSED_ACTIONS)) == baseline | mask,
                f"{action} action pause readback mismatch")
        if action == "liquidity":
            reject(run, "policy-guardian-unpause-denied", (mask,), (guardian, run.owner), pause_state,
                   target=diamond, sender=guardian)
        _pause_operation(run, action, mask, pool_id, key, position_id)
        run.govern(f"config-resume-{action}", "unpause(uint256)", mask)
        require(run.scalar(diamond, "isPaused(uint256)(bool)", mask) is False
                and int(run.scalar(diamond, PAUSED_ACTIONS)) == baseline,
                f"{action} action pause remains set")

    def reject_swap(label):
        reject(run, label, public_swap_args(tuple(key), True, -10**15), (pool_id,),
               lambda: public_swap_state(run, key, pool_id, run.alice),
               target=run.candidate["router"], sender=run.alice, hook=key[4])

    run.send("config-pool-quarantine", diamond, data("quarantineProtocolPool(bytes32)", pool_id), sender=guardian)
    _expect_swaps(run, pool_id, paused=False, quarantined=True)
    reject_swap("policy-quarantine-swap-denied")
    run.govern("config-pool-release", "releaseProtocolPoolQuarantine(bytes32)", pool_id)
    _expect_swaps(run, pool_id, paused=False, quarantined=False)
    require_swap_resume(run, "policy-quarantine-swap-resumed", tuple(key), 10**15)

    run.send("config-swap-pause", diamond, data("pauseProtocolSwaps()"), sender=guardian)
    _expect_swaps(run, pool_id, paused=True, quarantined=False)
    reject_swap("policy-global-pause-swap-denied")
    run.govern("config-swap-resume", "unpauseProtocolSwaps()")
    _expect_swaps(run, pool_id, paused=False, quarantined=False)
    require_swap_resume(run, "policy-global-pause-swap-resumed", tuple(key), 10**15)

    run.govern("config-guardian-restore", "setGuardian(address)", previous_guardian)
    require(run.scalar(diamond, GUARDIAN).lower() == previous_guardian.lower(), "guardian restore missing")


def configure(run):
    """Verify setter readbacks after settlement, before the wrapper restores the fork."""
    diamond = run.diamond
    for name, setter, getter, preferred, alternative in SETTINGS:
        updated = alternative if int(run.scalar(diamond, getter)) == preferred else preferred
        run.govern(f"config-{name}", setter, updated)
        require(int(run.scalar(diamond, getter)) == updated, f"{name} configuration readback mismatch")

    maintenance = "protocolPoolMaintenanceConfig()((uint16))"
    tip = 751 if int(run.scalar(diamond, maintenance)[0]) == 750 else 750
    run.govern("config-maintenance", "setProtocolPoolMaintenanceConfig((uint16))", (tip,))
    require(int(run.scalar(diamond, maintenance)[0]) == tip, "maintenance tip readback mismatch")

    previous_treasury = run.scalar(diamond, "treasury()(address)")
    treasury = run.bob if previous_treasury.lower() == run.alice.lower() else run.alice
    run.govern("config-treasury", "setTreasury(address)", treasury)
    require(run.scalar(diamond, "treasury()(address)").lower() == treasury.lower(), "treasury update missing")

    reward_limit = "maxRewardAssetsPerPosition()(uint256)"
    current_limit = int(run.scalar(diamond, reward_limit))
    hard_limit = int(run.scalar(diamond, "hardMaxRewardAssetsPerPosition()(uint256)"))
    require(current_limit <= hard_limit, "position reward asset limit exceeds its hard cap")
    if current_limit < hard_limit:
        run.govern(None, "increaseMaxRewardAssetsPerPosition(uint8)", current_limit + 1)
        require(int(run.scalar(diamond, reward_limit)) == current_limit + 1, "position reward asset limit did not grow")

    hook, router, _, _, installed = run.call(diamond, "permissionedLiquidityIntegration()(address,address,address,address,bool)")
    if installed:
        trusted = run.scalar(hook, "trustedPeriphery(address)(bool)", router)
        run.govern(None, "setPermissionedTrustedPeriphery(address,bool)", router, not trusted)
        require(run.scalar(hook, "trustedPeriphery(address)(bool)", router) is (not trusted),
                "permissioned periphery trust readback mismatch")

    # An active schedule applies the new rate at the next period boundary.
    active, current_bps, pending_bps, *_ = run.scalar(diamond, GAUGE_RESERVE)
    maximum = int(run.scalar(diamond, "maxWeeklyGaugeReleaseBps()(uint16)"))
    updated = next(rate for rate in (maximum // 2, maximum, 0) if rate not in (int(current_bps), int(pending_bps)))
    run.govern("config-gauge-release", "scheduleGaugeReleaseBps(uint16)", updated)
    reserve = run.scalar(diamond, GAUGE_RESERVE)
    require(reserve[0] is active, "gauge schedule activation changed")
    if active:
        require(int(reserve[2]) == updated and int(reserve[3]) == int(reserve[8]) > int(reserve[6]),
                "gauge release was not scheduled at the next period boundary")
    else:
        require(int(reserve[1]) == updated and int(reserve[2]) == int(reserve[3]) == 0,
                "pre-activation gauge release readback mismatch")


def check_create_stake_progress(frame, diamond, receiver, treasury, fee, position):
    """Check the position allocation and ETH forwarding inside the reverted call."""
    module = "0x" + keccak(b"statics.position.module.staking").hex()
    local_position = f"0x{1:064x}"
    creation = data(CREATE_MODULE_POSITION, receiver, module, local_position).lower()
    created = [call for _, call, _ in calls(frame)
               if call.get("type") == "CALL" and call.get("from", "").lower() == diamond.lower()
               and call.get("to", "").lower() == diamond.lower() and call.get("input", "").lower() == creation]
    require(fee > 0 and len(created) == 1 and not created[0].get("error") and int(created[0]["value"], 16) == fee
            and created[0].get("output", "").lower() == f"0x{position:064x}",
            "restricted create-and-stake did not complete position creation")
    forwarding = [call for _, call, _ in calls(created[0])
                  if call.get("type") == "CALL" and call.get("from", "").lower() == diamond.lower()
                  and call.get("to", "").lower() == treasury.lower() and call.get("input") == "0x"]
    require(len(forwarding) == 1 and not forwarding[0].get("error") and int(forwarding[0]["value"], 16) == fee,
            "restricted create-and-stake did not forward the position fee before reverting")


class CreateStakeRetry:
    def __init__(self, run, existing, amount, principal):
        self.run, self.existing, self.amount, self.principal = run, existing, amount, principal
        self.diamond, self.bob = run.diamond, run.bob
        self.assets = [run.statics, run.weth]  # Exercise the restriction on the second reward asset.
        self.position = int(self.view("nextPositionId()(uint256)"))
        self.treasury = self.view("treasury()(address)")
        require(self.treasury.lower() != self.bob.lower(), "create-and-stake needs a treasury separate from the payer")
        self.original_fee = int(self.view(POSITION_FEE))
        self.fee = self.original_fee or 2 * 10**15
        self.payload = data(CREATE_STAKE, amount, self.bob, self.assets)

    def view(self, signature, *args):
        return self.run.scalar(self.diamond, signature, *args)

    def native(self, account):
        return int(self.run.rpc("eth_getBalance", [account, "latest"]), 16)

    def allowance(self):
        return int(self.run.scalar(self.run.statics, ALLOWANCE, self.bob, self.diamond))

    def state(self):
        return dict(
            position=dict(id=self.position, next=int(self.view("nextPositionId()(uint256)")),
                          state=self.view(POSITION_STATE, self.position),
                          existingStake=self.view(STAKE_POSITION, self.existing),
                          existingAssets=self.view(POSITION_REWARDS, self.existing),
                          existingSelections=[self.view(REWARD_SELECTION, self.existing, asset) for asset in self.assets]),
            ownerIndex=sorted(_owner_positions(self.run, self.bob)), principal=self.principal(), allowance=self.allowance(),
            rewardPolicy={asset: dict(restricted=self.view(REWARD_RESTRICTED, asset),
                                       nonce=int(self.view(RESTRICTION_NONCE, asset)),
                                       reserve=int(self.view(GLOBAL_RESERVE, asset)),
                                       book=self.view(REWARD_BOOK, asset)) for asset in self.assets},
            fee=dict(amount=int(self.view(POSITION_FEE)), treasury=self.treasury,
                     treasuryBalance=self.native(self.treasury), diamondBalance=self.native(self.diamond)),
        )

    def reject(self):
        run = self.run
        if self.original_fee != self.fee:
            run.govern(None, SET_POSITION_FEE, self.fee)
        require(int(self.view(POSITION_FEE)) == self.fee and self.native(self.bob) > self.fee,
                "create-and-stake must carry the configured positive position fee")
        run.approve(run.statics, self.diamond, sender=self.bob, amount=self.amount)
        require(self.allowance() == self.amount and self.view(POSITION_STATE, self.position)[0] is False
                and self.view(REWARD_RESTRICTED, self.assets[0]) is False
                and self.view(REWARD_RESTRICTED, self.assets[-1]) is True,
                "create-and-stake rollback fixture is missing its approval, empty ID or late restriction")
        error = data(CREATE_STAKE_RESTRICTION, self.assets[-1])
        receipt = run.send("accounting-create-stake-restricted", self.diamond, self.payload, sender=self.bob,
                           value=self.fee, error=error, exact_error=True, rollback_state=self.state,
                           required_calls=(successful_call(self.diamond, CREATE_MODULE_POSITION),))
        require(not receipt["logs"], "reverted create-and-stake emitted receipt logs")
        frame = read_inside(run.root, f'execution/{receipt["blockHash"]}-{receipt["transactionHash"]}-trace.json')
        check_create_stake_progress(frame, self.diamond, self.bob, self.treasury, self.fee, self.position)

    def retry(self):
        run, diamond, bob = self.run, self.diamond, self.bob
        before = self.state()
        require(before["allowance"] == self.amount and before["position"]["next"] == self.position
                and all(not entry["restricted"] for entry in before["rewardPolicy"].values()),
                "create-and-stake retry lost its restored reward access, position ID or approval")
        receipt = run.send("accounting-create-stake-retry", diamond, self.payload, sender=bob, value=self.fee)
        position_word = hex(self.position)
        for signature, indexed, words in (
            ("PositionCreated(uint256,address)", [position_word, bob], []),
            ("PositionCreationFeePaid(uint256,address,uint256)", [position_word, self.treasury], [self.fee]),
            ("StakingPositionCreated(uint256,address,uint256)", [position_word, bob], [self.amount]),
            ("Staked(uint256,address,uint256,uint256)", [position_word, bob], [self.amount, self.amount]),
        ):
            require(list(event_words(receipt, diamond, signature, indexed, len(words))) == [words],
                    "create-and-stake retry receipt mismatch for " + signature)
        require(list(event_words(receipt, run.statics, "Transfer(address,address,uint256)", [bob, diamond], 1))
                == [[self.amount]], "create-and-stake retry receipt lacks the exact STATICS transfer")
        after = self.state()
        require(after["position"]["next"] == self.position + 1 and after["position"]["state"][0] is True
                and after["ownerIndex"] == sorted([*before["ownerIndex"], self.position])
                and self.view(OWNER, self.position).lower() == bob.lower(), "create-and-stake retry did not mint one position")
        before_fee = before["fee"]
        require(after["fee"] == (before_fee | {"treasuryBalance": before_fee["treasuryBalance"] + self.fee}),
                "create-and-stake retry did not pay the configured fee to treasury")
        require(after["allowance"] == 0
                and after["principal"] == tuple(a + b for a, b in zip(before["principal"], (-self.amount,) + (self.amount,) * 3))
                and after["rewardPolicy"][run.statics]["reserve"] == before["rewardPolicy"][run.statics]["reserve"] + self.amount
                and after["rewardPolicy"][run.weth]["reserve"] == before["rewardPolicy"][run.weth]["reserve"],
                "create-and-stake retry did not reserve and consume exactly the staking principal")
        balance, _, claims, selected = map(int, self.view(STAKE_POSITION, self.position))
        require((balance, claims, selected) == (self.amount, 0, len(self.assets))
                and list(map(str.lower, self.view(POSITION_REWARDS, self.position))) == list(map(str.lower, self.assets)),
                "create-and-stake retry lost a stake or reward asset")
        for asset in self.assets:
            opted_in, eligible, _, pending, *_ = self.view(REWARD_SELECTION, self.position, asset)
            require(opted_in is True and int(eligible) + int(pending) == self.amount,
                    "create-and-stake retry did not enroll the exact staked amount")

        run.send(None, diamond, data("unstake(uint256,uint256,address)", self.position, self.amount, bob), sender=bob)
        require(self.view("isPositionClosable(uint256)(bool)", self.position) is True,
                "create-and-stake retry left an encumbered position after unstaking")
        run.send(None, diamond, data("closePosition(uint256)", self.position), sender=bob)
        require(self.view(POSITION_STATE, self.position)[0] is False and self.principal() == before["principal"]
                and self.allowance() == 0 and sorted(_owner_positions(run, bob)) == before["ownerIndex"],
                "create-and-stake retry did not restore principal, allowance and owner index after cleanup")
        if self.original_fee != self.fee:
            run.govern(None, SET_POSITION_FEE, self.original_fee)
            require(int(self.view(POSITION_FEE)) == self.original_fee, "position creation fee was not restored")


def exercise_reward_policy(run):
    diamond, bob, statics, weth = run.diamond, run.bob, run.statics, run.weth
    assets = [weth, statics]
    # Handover minted two empty positions for Bob. Settlement closed the original funded position.
    position = int(run.scalar(diamond, "nextPositionId()(uint256)")) - 1
    closable = "isPositionClosable(uint256)(bool)"
    require(position > 0 and run.scalar(diamond, OWNER, position).lower() == bob.lower()
            and run.scalar(diamond, closable, position) is True,
            "reward policy rehearsal needs Bob's last issued empty position")
    restricted = "rewardRestricted(address)(bool)"
    nonce_view = "rewardRestrictionNonce(address)(uint64)"
    require(all(run.scalar(diamond, restricted, asset) is False for asset in assets),
            "reward policy rehearsal needs both reward assets available")
    nonce = int(run.scalar(diamond, nonce_view, weth))
    staking = run.scalar(diamond, "stakingCustodyAccount()(bytes32)")

    def principal():
        return (
            int(run.scalar(statics, "balanceOf(address)(uint256)", bob)),
            int(run.scalar(statics, "balanceOf(address)(uint256)", diamond)),
            int(run.scalar(diamond, "reservedByAccount(bytes32,address)(uint256)", staking, statics)),
            int(run.scalar(diamond, "totalStaked()(uint256)")),
        )

    def liabilities():
        return tuple(int(run.scalar(diamond, signature, asset)) for asset in assets for signature in (
            "outstandingGlobalRewardLiability(address)(uint256)", "unfundedSwapRewards(address)(uint256)",
            "globalReservedByToken(address)(uint256)",
        ))

    before = principal()
    reward_baseline = liabilities()
    amount = 10**18
    require(before[0] >= amount, "Bob has insufficient STATICS returned from settlement")
    run.approve(statics, diamond, sender=bob, amount=amount)
    allowance = "allowance(address,address)(uint256)"
    require(int(run.scalar(statics, allowance, bob, diamond)) == amount, "stake approval readback mismatch")
    run.send("config-reward-opt-in", diamond, data("optInRewardAssets(uint256,address[])", position, assets), sender=bob)
    stake_mask = PAUSE_ACTIONS[-1][1]
    run.govern(None, "pause(uint256)", stake_mask)
    reject(run, "policy-stake-pause-denied", (position, amount), (stake_mask,),
           lambda: {"principal": principal(), "stake": run.scalar(diamond, STAKE_POSITION, position),
                    "allowance": run.scalar(statics, allowance, bob, diamond)},
           target=diamond, sender=bob)
    run.govern(None, "unpause(uint256)", stake_mask)
    run.send("config-stake", diamond, data("stake(uint256,uint256)", position, amount), sender=bob)
    balance, _, claims, selected = map(int, run.scalar(diamond, STAKE_POSITION, position))
    require((balance, claims, selected) == (amount, 0, len(assets))
            and principal() == (before[0] - amount, before[1] + amount, before[2] + amount, before[3] + amount)
            and int(run.scalar(statics, allowance, bob, diamond)) == 0,
            "stake did not consume the allowance and reserve Bob's exact principal")
    for asset in assets:
        selected, eligible, _, pending, *_ = run.scalar(
            diamond, "rewardSelection(uint256,address)((bool,uint256,uint256,uint256,uint256,uint40))", position, asset)
        require(selected is True and int(eligible) + int(pending) == amount, "stake did not enroll the reward asset")

    accrual = "canAccrueStakerRewards(address)(bool)"
    require(run.scalar(diamond, accrual, weth) is True, "WETH staker reward accrual unavailable before restriction")
    run.govern("config-reward-restriction-add", "addRewardRestriction(address)", weth)
    require(run.scalar(diamond, restricted, weth) is True
            and int(run.scalar(diamond, nonce_view, weth)) == nonce + 1
            and run.scalar(diamond, accrual, weth) is False,
            "reward restriction did not take effect")
    run.send("config-reward-opt-out", diamond, data("optOutRewardAssets(uint256,address[])", position, assets), sender=bob)
    balance, _, claims, selected = map(int, run.scalar(diamond, STAKE_POSITION, position))
    require((balance, claims, selected) == (amount, 0, 0)
            and not run.scalar(diamond, "positionRewardAssets(uint256)(address[])", position),
            "reward opt-out did not clear selections while preserving stake")
    reject(run, "policy-reward-opt-in-restricted", (position, [weth]), (weth,),
           lambda: {"principal": principal(), "liabilities": liabilities(),
                    "assets": run.scalar(diamond, "positionRewardAssets(uint256)(address[])", position)},
           target=diamond, sender=bob)
    run.send("config-unstake", diamond, data("unstake(uint256,uint256,address)", position, amount, bob), sender=bob)
    require(principal() == before and run.scalar(diamond, closable, position) is True,
            "unstake did not return Bob's principal and restore the empty position")

    create_stake = CreateStakeRetry(run, position, amount, principal)
    create_stake.reject()
    run.govern("config-reward-restriction-remove", "removeRewardRestriction(address)", weth)
    require(run.scalar(diamond, restricted, weth) is False
            and int(run.scalar(diamond, nonce_view, weth)) == nonce + 1, "reward restriction was not removed")
    require(run.scalar(diamond, accrual, weth) is True, "WETH staker reward accrual did not resume after removal")
    create_stake.retry()
    run.send("policy-reward-opt-in-restored", diamond,
             data("optInRewardAssets(uint256,address[])", position, [weth]), sender=bob)
    enrolled = run.scalar(diamond, "positionRewardAssets(uint256)(address[])", position)
    require([asset.lower() for asset in enrolled] == [weth.lower()], "restored reward asset did not enroll")
    run.send(None, diamond, data("optOutRewardAssets(uint256,address[])", position, [weth]), sender=bob)
    require(run.scalar(diamond, closable, position) is True and principal() == before,
            "restored reward enrollment left an empty position encumbered")
    require(liabilities() == reward_baseline, "reward policy rehearsal changed existing liabilities")
