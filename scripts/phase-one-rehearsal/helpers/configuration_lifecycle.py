"""Exercise the deployed Safe's governance and configuration paths."""

from execution_evidence import require
from phase_two_runtime import GAUGE_RESERVE, OWNER, POOL, STAKE_POSITION, data

GUARDIAN = "guardian()(address)"
PAUSED_ACTIONS = "pausedActions()(uint256)"
SWAPS_PAUSED = "protocolSwapsPaused()(bool)"
QUARANTINED = "isProtocolPoolQuarantined(bytes32)(bool)"
SWAPS_BLOCKED = "protocolPoolSwapsBlocked(bytes32)(bool)"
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
    "config-reward-opt-in", "config-stake", "config-reward-restriction-add",
    "config-reward-opt-out", "config-unstake", "config-reward-restriction-remove",
)


def _expect_swaps(run, pool_id, paused, quarantined):
    diamond = run.diamond
    require(run.scalar(diamond, SWAPS_PAUSED) is paused, "global swap pause readback mismatch")
    require(run.scalar(diamond, QUARANTINED, pool_id) is quarantined, "pool quarantine readback mismatch")
    require(run.scalar(diamond, SWAPS_BLOCKED, pool_id) is (paused or quarantined),
            "pool swap availability readback mismatch")


def controls(run, pool_id):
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
    previous_guardian = run.scalar(diamond, GUARDIAN)
    guardian = next(actor for actor in (run.executor, run.alice, run.bob)
                    if actor.lower() not in (previous_guardian.lower(), run.owner.lower()))
    run.govern("config-guardian", "setGuardian(address)", guardian)
    require(run.scalar(diamond, GUARDIAN).lower() == guardian.lower(), "guardian update missing")

    for action, mask in PAUSE_ACTIONS:
        run.send(f"config-pause-{action}", diamond, data("pause(uint256)", mask), sender=guardian)
        require(run.scalar(diamond, "isPaused(uint256)(bool)", mask) is True
                and int(run.scalar(diamond, PAUSED_ACTIONS)) == baseline | mask,
                f"{action} action pause readback mismatch")
        run.govern(f"config-resume-{action}", "unpause(uint256)", mask)
        require(run.scalar(diamond, "isPaused(uint256)(bool)", mask) is False
                and int(run.scalar(diamond, PAUSED_ACTIONS)) == baseline,
                f"{action} action pause remains set")

    run.send("config-pool-quarantine", diamond, data("quarantineProtocolPool(bytes32)", pool_id), sender=guardian)
    _expect_swaps(run, pool_id, paused=False, quarantined=True)
    run.govern("config-pool-release", "releaseProtocolPoolQuarantine(bytes32)", pool_id)
    _expect_swaps(run, pool_id, paused=False, quarantined=False)

    run.send("config-swap-pause", diamond, data("pauseProtocolSwaps()"), sender=guardian)
    _expect_swaps(run, pool_id, paused=True, quarantined=False)
    run.govern("config-swap-resume", "unpauseProtocolSwaps()")
    _expect_swaps(run, pool_id, paused=False, quarantined=False)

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

    _exercise_reward_policy(run)


def _exercise_reward_policy(run):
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
    run.send("config-unstake", diamond, data("unstake(uint256,uint256,address)", position, amount, bob), sender=bob)
    require(principal() == before and run.scalar(diamond, closable, position) is True,
            "unstake did not return Bob's principal and restore the empty position")

    run.govern("config-reward-restriction-remove", "removeRewardRestriction(address)", weth)
    require(run.scalar(diamond, restricted, weth) is False
            and int(run.scalar(diamond, nonce_view, weth)) == nonce + 1, "reward restriction was not removed")
    require(run.scalar(diamond, accrual, weth) is True, "WETH staker reward accrual did not resume after removal")
    require(liabilities() == reward_baseline, "reward policy rehearsal changed existing liabilities")
