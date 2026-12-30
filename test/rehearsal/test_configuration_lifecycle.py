"""Exercise the governance composition and its assertions without a fork."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

HELPERS = Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"
sys.path.insert(0, str(HELPERS))
import configuration_lifecycle as lifecycle


def address(number):
    return f"0x{number:040x}"


POOL_ID = f"0x{9:064x}"
PERMISSIONED = "permissionedLiquidityIntegration()(address,address,address,address,bool)"
POSITION = 34
STAKE = 10**18
SCALAR_SETTERS = {
    "setGuardian(address)": "guardian()(address)",
    "setTreasury(address)": "treasury()(address)",
    "setPositionCreationFee(uint256)": "positionCreationFee()(uint256)",
    "setNonSwapStakerShareBps(uint16)": "nonSwapStakerShareBps()(uint16)",
    "setProtocolPolActivationFee(uint256)": "protocolPolActivationFee()(uint256)",
    "setGaugeRewardDuration(uint40)": "gaugeRewardDuration()(uint40)",
    "setGaugeAllocationCooldown(uint40)": "gaugeAllocationCooldown()(uint40)",
    "setProtocolPoolMaintenanceConfig((uint16))": "protocolPoolMaintenanceConfig()((uint16))",
    "increaseMaxRewardAssetsPerPosition(uint8)": "maxRewardAssetsPerPosition()(uint256)",
}


class LocalRun:
    def __init__(self, *, activated=True, at_limit=False, permissioned=True):
        self.diamond, self.owner, self.executor, self.alice, self.bob = map(address, range(1, 6))
        self.liquidator = address(20)
        self.weth, self.statics, self.state_view, hook = map(address, range(6, 10))
        self.candidate = {"generalHookV2": hook, "router": address(21)}
        self.current_hook = hook
        self.live_liquidity = 100
        self.paused = 1
        self.global_pause = False
        self.quarantine = False
        self.stuck_blocked_after_release = False
        self.pool_released = False
        self.writes_ignored = set()
        self.permissioned = permissioned
        self.permissioned_hook, self.permissioned_router = address(11), address(12)
        self.trusted = True
        self.position_owner = self.bob
        self.bob_balance, self.diamond_balance, self.reserved, self.total_staked = (100 * STAKE,) * 4
        self.bob_weth = self.weth_allowance = 0
        self.stake_balance = self.allowance = 0
        self.reward_assets = []
        self.restrictions = {self.weth: False, self.statics: False}
        self.restriction_nonce = 7
        self.reward_liability = 700
        self.staking_account = f"0x{31:064x}"
        self.settings = {
            "guardian()(address)": self.executor,
            "treasury()(address)": self.alice,
            "positionCreationFee()(uint256)": 2 * 10**15,
            "nonSwapStakerShareBps()(uint16)": 6000,
            "protocolPolActivationFee()(uint256)": 0,
            "gaugeRewardDuration()(uint40)": 7 * 86400,
            "gaugeAllocationCooldown()(uint40)": 7200,
            "protocolPoolMaintenanceConfig()((uint16))": (750,),
            "maxRewardAssetsPerPosition()(uint256)": 64 if at_limit else 17,
            "hardMaxRewardAssetsPerPosition()(uint256)": 64,
            "maxWeeklyGaugeReleaseBps()(uint16)": 1000,
        }
        self.reserve = [activated, 500, 750 if activated else 0, 900 if activated else 0,
                        0, 100, 200, 100, 900, 1, 7200, *([0] * 8)]
        self.calls = []

    def scalar(self, target, signature, *args):
        if target == self.current_hook and signature == lifecycle.REVENUE:
            return (0, 0, 1, 2)
        if target == self.weth:
            if signature == "balanceOf(address)(uint256)" and args == (self.bob,):
                return self.bob_weth
            assert signature == "allowance(address,address)(uint256)" and args == (self.bob, self.diamond)
            return self.weth_allowance
        if target == self.statics:
            if signature == "balanceOf(address)(uint256)":
                return {self.bob: self.bob_balance, self.diamond: self.diamond_balance}[args[0]]
            assert signature == "allowance(address,address)(uint256)" and args == (self.bob, self.diamond)
            return self.allowance
        if signature == "getLiquidity(bytes32)(uint128)" and target == self.state_view and args == (POOL_ID,):
            return self.live_liquidity
        if signature == "trustedPeriphery(address)(bool)" and target == self.permissioned_hook:
            assert args == (self.permissioned_router,)
            return self.trusted
        assert target == self.diamond
        if signature == lifecycle.POOL and args == (POOL_ID,):
            return (POOL_ID, [self.weth, self.statics, 3000, 60, self.current_hook], 2, False)
        if signature == "pausedActions()(uint256)":
            return self.paused
        if signature == "isPaused(uint256)(bool)":
            return bool(self.paused & args[0])
        if signature == "protocolSwapsPaused()(bool)":
            return self.global_pause
        if signature == "isProtocolPoolQuarantined(bytes32)(bool)" and args == (POOL_ID,):
            return self.quarantine
        if signature == "protocolPoolSwapsBlocked(bytes32)(bool)" and args == (POOL_ID,):
            return self.global_pause or self.quarantine or (self.pool_released and self.stuck_blocked_after_release)
        if signature == lifecycle.GAUGE_RESERVE:
            return self.reserve.copy()
        if signature == "nextPositionId()(uint256)":
            return POSITION + 1
        if signature == "ownerOf(uint256)(address)" and args == (POSITION,):
            return self.position_owner
        if signature == "isPositionClosable(uint256)(bool)" and args == (POSITION,):
            return self.stake_balance == 0 and not self.reward_assets
        if signature == "stakingCustodyAccount()(bytes32)":
            return self.staking_account
        if signature == "reservedByAccount(bytes32,address)(uint256)" and args == (self.staking_account, self.statics):
            return self.reserved
        if signature == "totalStaked()(uint256)":
            return self.total_staked
        if signature == "outstandingGlobalRewardLiability(address)(uint256)" and args[0] in self.restrictions:
            return self.reward_liability
        if signature == "unfundedSwapRewards(address)(uint256)" and args[0] in self.restrictions:
            return 100
        if signature == "globalReservedByToken(address)(uint256)" and args[0] in self.restrictions:
            return self.reserved + self.reward_liability if args[0] == self.statics else self.reward_liability
        if signature == "rewardRestricted(address)(bool)":
            return self.restrictions[args[0]]
        if signature == "rewardRestrictionNonce(address)(uint64)" and args == (self.weth,):
            return self.restriction_nonce
        if signature == "canAccrueStakerRewards(address)(bool)" and args == (self.weth,):
            return not self.restrictions[self.weth]
        if signature == "stakePosition(uint256)((uint256,uint16,uint256,uint256))" and args == (POSITION,):
            return (self.stake_balance, 10000, 0, len(self.reward_assets))
        if signature == "rewardSelection(uint256,address)((bool,uint256,uint256,uint256,uint256,uint40))":
            position, asset = args
            assert position == POSITION and asset in self.reward_assets
            return (True, 0, 0, self.stake_balance, self.stake_balance, 90000)
        if signature == "positionRewardAssets(uint256)(address[])" and args == (POSITION,):
            return self.reward_assets.copy()
        return self.settings[signature]

    def call(self, target, signature):
        assert target == self.diamond and signature == PERMISSIONED
        hook, router = (self.permissioned_hook, self.permissioned_router) if self.permissioned else (address(0), address(0))
        return [hook, router, address(0), address(0), self.permissioned]

    def deadline(self):
        return 99999

    def govern(self, label, signature, *args):
        self.calls.append((label, self.owner, signature, args))
        if signature in self.writes_ignored:
            return
        if signature in SCALAR_SETTERS:
            self.settings[SCALAR_SETTERS[signature]] = args[0]
        elif signature == "pause(uint256)":
            self.paused |= args[0]
        elif signature == "unpause(uint256)":
            self.paused &= ~args[0]
        elif signature == "unpauseProtocolSwaps()":
            self.global_pause = False
        elif signature == "releaseProtocolPoolQuarantine(bytes32)" and args == (POOL_ID,):
            self.quarantine = False
            self.pool_released = True
        elif signature == "scheduleGaugeReleaseBps(uint16)":
            if self.reserve[0]:
                self.reserve[2:4] = [args[0], self.reserve[8]]
            else:
                self.reserve[1:4] = [args[0], 0, 0]
        elif signature == "setPermissionedTrustedPeriphery(address,bool)" and args[0] == self.permissioned_router:
            self.trusted = args[1]
        elif signature == "addRewardRestriction(address)" and args == (self.weth,):
            assert not self.restrictions[self.weth]
            self.restrictions[self.weth] = True
            self.restriction_nonce += 1
        elif signature == "removeRewardRestriction(address)" and args == (self.weth,):
            assert self.restrictions[self.weth]
            self.restrictions[self.weth] = False
        else:
            raise AssertionError(signature)

    def approve(self, token, spender, *, sender, amount):
        assert (spender, sender, amount) == (self.diamond, self.bob, STAKE)
        if token == self.weth:
            self.weth_allowance = amount
        else:
            assert token == self.statics
            self.allowance = amount

    def send(self, label, target, calldata, *, sender):
        signature, *args = calldata
        if signature == "transfer(address,uint256)":
            assert sender == self.alice and args == [self.bob, STAKE]
            self.calls.append((label, sender, signature, tuple(args)))
            if target == self.weth:
                self.bob_weth += STAKE
            else:
                assert target == self.statics
                self.bob_balance += STAKE
            return
        assert target == self.diamond and sender != self.owner
        if signature.startswith(("pause", "quarantine")):
            assert sender == self.settings["guardian()(address)"]
        else:
            assert sender == self.bob and args[0] == POSITION
        self.calls.append((label, sender, signature, tuple(args)))
        if signature in self.writes_ignored:
            return
        if signature == "pause(uint256)":
            self.paused |= args[0]
        elif signature == "pauseProtocolSwaps()":
            self.global_pause = True
        elif signature == "quarantineProtocolPool(bytes32)" and args == [POOL_ID]:
            self.quarantine = True
        elif signature == "optInRewardAssets(uint256,address[])":
            assert not any(self.restrictions.values())
            self.reward_assets = args[1].copy()
        elif signature == "stake(uint256,uint256)" and args[1] == self.allowance == STAKE:
            self.allowance = 0
            self.stake_balance += STAKE
            self.bob_balance -= STAKE
            self.diamond_balance += STAKE
            self.reserved += STAKE
            self.total_staked += STAKE
        elif signature == "optOutRewardAssets(uint256,address[])" and args[1] == self.reward_assets:
            assert ((self.restrictions[self.weth] and self.stake_balance == STAKE)
                    or (not self.restrictions[self.weth] and self.stake_balance == 0))
            self.reward_assets.clear()
        elif signature == "unstake(uint256,uint256,address)" and args[1:] == [STAKE, self.bob]:
            assert self.restrictions[self.weth] and self.stake_balance == STAKE and not self.reward_assets
            self.stake_balance -= STAKE
            self.bob_balance += STAKE
            self.diamond_balance -= STAKE
            self.reserved -= STAKE
            self.total_staked -= STAKE
        else:
            raise AssertionError(signature)


class CreateStakeTraceTests(unittest.TestCase):
    def test_requires_position_return_and_fee_forwarding_inside_successful_self_call(self):
        diamond, bob, treasury = map(address, range(1, 4))
        position, fee = 35, 2 * 10**15
        module = "0x" + lifecycle.keccak(b"statics.position.module.staking").hex()
        payload = lifecycle.data(lifecycle.CREATE_MODULE_POSITION, bob, module, f"0x{1:064x}")
        forward = {"type": "CALL", "from": diamond, "to": treasury, "input": "0x", "value": hex(fee)}
        created = {"type": "CALL", "from": diamond, "to": diamond, "input": payload, "value": hex(fee),
                   "output": f"0x{position:064x}", "calls": [forward]}

        def check(creation, *siblings):
            frame = {"error": "execution reverted", "calls": [{"type": "DELEGATECALL", "calls": [creation, *siblings]}]}
            lifecycle.check_create_stake_progress(frame, diamond, bob, treasury, fee, position)

        check(created)
        with self.assertRaisesRegex(ValueError, "did not complete position creation"):
            check(created | {"output": f"0x{position+1:064x}"})
        with self.assertRaisesRegex(ValueError, "did not forward the position fee"):
            check(created | {"calls": [forward | {"value": "0x0"}]})
        with self.assertRaisesRegex(ValueError, "did not forward the position fee"):
            check(created | {"calls": []}, forward)


class ConfigurationLifecycleTests(unittest.TestCase):
    def setUp(self):
        encoder = patch.object(lifecycle, "data", side_effect=lambda *args: args)
        encoder.start()
        self.addCleanup(encoder.stop)
        rejection = patch.object(lifecycle, "reject")
        self.reject = rejection.start()
        self.addCleanup(rejection.stop)
        resume = patch.object(lifecycle, "require_swap_resume")
        self.resume = resume.start()
        self.addCleanup(resume.stop)
        retry = patch.object(lifecycle, "CreateStakeRetry", side_effect=self.record_create_stake)
        retry.start()
        self.addCleanup(retry.stop)

    @staticmethod
    def record_create_stake(run, *_):
        class Retry:
            def reject(self):
                assert run.restrictions[run.weth] and run.stake_balance == 0 and not run.reward_assets
                run.calls.append(("accounting-create-stake-restricted", run.bob, lifecycle.CREATE_STAKE, ()))

            def retry(self):
                assert not run.restrictions[run.weth]
                run.calls.append(("accounting-create-stake-retry", run.bob, lifecycle.CREATE_STAKE, ()))

        return Retry()

    def test_governance_and_configuration_record_every_mandatory_case(self):
        run = LocalRun()
        lifecycle.controls(run, POOL_ID, POSITION)
        self.assertEqual(run.settings["guardian()(address)"], run.executor)
        self.assertEqual(run.paused, 1)
        self.assertFalse(run.global_pause or run.quarantine)
        self.assertEqual((run.bob_weth, run.weth_allowance, run.allowance), (STAKE, STAKE, STAKE))
        self.assertEqual([sig for _, _, sig, _ in run.calls[:2]], ["transfer(address,uint256)"] * 2)
        self.assertEqual([args[0] for _, _, sig, args in run.calls if sig == "pause(uint256)"], [32, 64, 128])
        lifecycle.exercise_reward_policy(run)
        labels = [label for label, *_ in run.calls]
        self.assertLess(labels.index("config-unstake"), labels.index("accounting-create-stake-restricted"))
        self.assertLess(labels.index("accounting-create-stake-restricted"), labels.index("config-reward-restriction-remove"))
        self.assertLess(labels.index("config-reward-restriction-remove"), labels.index("accounting-create-stake-retry"))
        self.assertEqual({sender for label, sender, sig, _ in run.calls
                          if label and sig.startswith(("pause", "quarantine"))}, {run.alice})
        self.assertEqual([item.args[1] for item in self.reject.call_args_list], [
            "policy-guardian-pause-denied", "policy-guardian-unpause-denied", "policy-liquidity-pause-denied",
            "policy-treasury-pause-denied", "policy-quarantine-swap-denied", "policy-global-pause-swap-denied",
            "policy-stake-pause-denied", "policy-reward-opt-in-restricted",
        ])
        self.assertEqual([item.args[1] for item in self.resume.call_args_list], [
            "policy-quarantine-swap-resumed", "policy-global-pause-swap-resumed",
        ])
        lifecycle.configure(run)
        named = [label for label, _, _, _ in run.calls if label and not label.startswith("policy-")]
        supplemental = {"accounting-create-stake-restricted", "accounting-create-stake-retry"}
        self.assertEqual(tuple(label for label in named if label not in supplemental),
                         lifecycle.CONTROLS + lifecycle.REWARD_POLICY + lifecycle.CONFIGURE)
        self.assertEqual(run.settings["treasury()(address)"], run.bob)
        self.assertEqual(run.settings["maxRewardAssetsPerPosition()(uint256)"], 18)
        self.assertFalse(run.trusted)
        self.assertEqual(run.reserve[1:4], [500, 1000, 900])
        self.assertEqual(run.bob_balance, 101 * STAKE)
        self.assertEqual(run.reserved, 100 * STAKE)
        self.assertEqual(run.stake_balance, 0)
        self.assertEqual(run.reward_assets, [])
        self.assertFalse(run.restrictions[run.weth])
        self.assertEqual(run.restriction_nonce, 8)
        self.assertEqual(run.reward_liability, 700)

    def test_missing_liquidity_approval_stops_before_pausing(self):
        run = LocalRun()
        with patch.object(run, "approve"), self.assertRaisesRegex(ValueError, "funded and approved inputs"):
            lifecycle.controls(run, POOL_ID, POSITION)
        self.assertTrue(all(sig == "transfer(address,uint256)" for _, _, sig, _ in run.calls))
        self.reject.assert_not_called()

    def test_inactive_gauge_at_reward_limit_without_permissioned_integration(self):
        run = LocalRun(activated=False, at_limit=True, permissioned=False)
        lifecycle.configure(run)
        self.assertTrue(all(label for label, _, _, _ in run.calls))
        self.assertEqual(run.reserve[1:4], [1000, 0, 0])

    def test_wrong_hook_or_missing_liquidity_blocks_controls(self):
        for field, replacement, message in (
            ("current_hook", address(13), "General V2 pool"), ("live_liquidity", 0, "live pool liquidity"),
        ):
            with self.subTest(field=field):
                run = LocalRun()
                setattr(run, field, replacement)
                with self.assertRaisesRegex(ValueError, message):
                    lifecycle.controls(run, POOL_ID, POSITION)
                self.assertEqual(run.calls, [])

    def test_checks_action_and_quarantine_recovery(self):
        for signature, message in (
            ("unpause(uint256)", "liquidity action pause remains set"),
            ("releaseProtocolPoolQuarantine(bytes32)", "pool quarantine readback mismatch"),
            ("unpauseProtocolSwaps()", "global swap pause readback mismatch"),
        ):
            with self.subTest(signature=signature):
                run = LocalRun()
                run.writes_ignored.add(signature)
                with self.assertRaisesRegex(ValueError, message):
                    lifecycle.controls(run, POOL_ID, POSITION)

    def test_rejects_pool_still_blocked_after_quarantine_release(self):
        run = LocalRun()
        run.stuck_blocked_after_release = True
        with self.assertRaisesRegex(ValueError, "pool swap availability readback mismatch"):
            lifecycle.controls(run, POOL_ID, POSITION)

    def test_checks_treasury_update_and_active_gauge_schedule_readback(self):
        for signature, message in (
            ("setTreasury(address)", "treasury update missing"),
            ("scheduleGaugeReleaseBps(uint16)", "next period boundary"),
        ):
            with self.subTest(signature=signature):
                run = LocalRun()
                run.writes_ignored.add(signature)
                with self.assertRaisesRegex(ValueError, message):
                    lifecycle.configure(run)

    def test_reward_policy_requires_bobs_empty_position(self):
        for field, replacement in (("position_owner", address(99)), ("stake_balance", STAKE)):
            with self.subTest(field=field):
                run = LocalRun()
                setattr(run, field, replacement)
                with self.assertRaisesRegex(ValueError, "Bob's last issued empty position"):
                    lifecycle.exercise_reward_policy(run)
                self.assertFalse(any(label == "config-reward-opt-in" for label, *_ in run.calls))

    def test_reward_policy_checks_stake_opt_out_unstake_and_restriction_readbacks(self):
        for signature, message in (
            ("stake(uint256,uint256)", "reserve Bob's exact principal"),
            ("addRewardRestriction(address)", "restriction did not take effect"),
            ("optOutRewardAssets(uint256,address[])", "did not clear selections"),
            ("unstake(uint256,uint256,address)", "did not return Bob's principal"),
            ("removeRewardRestriction(address)", "restriction was not removed"),
        ):
            with self.subTest(signature=signature):
                run = LocalRun()
                run.writes_ignored.add(signature)
                with self.assertRaisesRegex(ValueError, message):
                    lifecycle.exercise_reward_policy(run)

    def test_reward_policy_checks_existing_liabilities_after_restoration(self):
        run = LocalRun()
        govern = run.govern

        def record_liability_change(label, signature, *args):
            govern(label, signature, *args)
            if signature == "removeRewardRestriction(address)":
                run.reward_liability -= 1

        with patch.object(run, "govern", side_effect=record_liability_change):
            with self.assertRaisesRegex(ValueError, "changed existing liabilities"):
                lifecycle.exercise_reward_policy(run)

    def test_reward_policy_requires_active_accrual_before_and_after_restriction(self):
        for initially_enabled, message in (
            (False, "accrual unavailable before restriction"),
            (True, "accrual did not resume after removal"),
        ):
            with self.subTest(initially_enabled=initially_enabled):
                run = LocalRun()
                scalar = run.scalar
                nonce = run.restriction_nonce

                def disabled_accrual(target, signature, *args):
                    if signature == "canAccrueStakerRewards(address)(bool)" and args == (run.weth,):
                        return initially_enabled and run.restriction_nonce == nonce
                    return scalar(target, signature, *args)

                with patch.object(run, "scalar", side_effect=disabled_accrual):
                    with self.assertRaisesRegex(ValueError, message):
                        lifecycle.exercise_reward_policy(run)
