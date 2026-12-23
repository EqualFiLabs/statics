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
        self.weth, self.statics, self.state_view, hook = map(address, range(6, 10))
        self.candidate = {"generalHookV2": hook}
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
        return self.settings[signature]

    def call(self, target, signature):
        assert target == self.diamond and signature == PERMISSIONED
        hook, router = (self.permissioned_hook, self.permissioned_router) if self.permissioned else (address(0), address(0))
        return [hook, router, address(0), address(0), self.permissioned]

    def govern(self, label, signature, *args):
        self.calls.append((label, self.owner, signature, args))
        if signature in self.writes_ignored:
            return
        if signature in SCALAR_SETTERS:
            self.settings[SCALAR_SETTERS[signature]] = args[0]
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
        else:
            raise AssertionError(signature)

    def send(self, label, target, calldata, *, sender):
        signature, *args = calldata
        assert target == self.diamond and sender == self.settings["guardian()(address)"] and sender != self.owner
        self.calls.append((label, sender, signature, tuple(args)))
        if signature == "pause(uint256)":
            self.paused |= args[0]
        elif signature == "pauseProtocolSwaps()":
            self.global_pause = True
        elif signature == "quarantineProtocolPool(bytes32)" and args == [POOL_ID]:
            self.quarantine = True
        else:
            raise AssertionError(signature)


class ConfigurationLifecycleTests(unittest.TestCase):
    def setUp(self):
        encoder = patch.object(lifecycle, "data", side_effect=lambda *args: args)
        encoder.start()
        self.addCleanup(encoder.stop)

    def test_governance_and_configuration_record_every_mandatory_case(self):
        run = LocalRun()
        lifecycle.controls(run, POOL_ID)
        self.assertEqual(run.settings["guardian()(address)"], run.executor)
        self.assertEqual(run.paused, 1)
        self.assertFalse(run.global_pause or run.quarantine)
        self.assertEqual([args[0] for _, _, sig, args in run.calls if sig == "pause(uint256)"], [32, 64, 128])
        self.assertEqual({sender for _, sender, sig, _ in run.calls if sig.startswith(("pause", "quarantine"))},
                         {run.alice})
        lifecycle.configure(run)
        named = [label for label, _, _, _ in run.calls if label]
        self.assertEqual(len(named), len(lifecycle.MANDATORY))
        self.assertEqual(set(named), lifecycle.MANDATORY)
        self.assertEqual(run.settings["treasury()(address)"], run.bob)
        self.assertEqual(run.settings["maxRewardAssetsPerPosition()(uint256)"], 18)
        self.assertFalse(run.trusted)
        self.assertEqual(run.reserve[1:4], [500, 1000, 900])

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
                    lifecycle.controls(run, POOL_ID)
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
                    lifecycle.controls(run, POOL_ID)

    def test_rejects_pool_still_blocked_after_quarantine_release(self):
        run = LocalRun()
        run.stuck_blocked_after_release = True
        with self.assertRaisesRegex(ValueError, "pool swap availability readback mismatch"):
            lifecycle.controls(run, POOL_ID)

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
