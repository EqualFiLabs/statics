"""Require one continuous post-upgrade lifecycle and validated receipt evidence."""

from contextlib import ExitStack, contextmanager
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

HELPERS = Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"
sys.path.insert(0, str(HELPERS))
spec = importlib.util.spec_from_file_location("phase_two", HELPERS / "phase-two.py")
phase = importlib.util.module_from_spec(spec)
spec.loader.exec_module(phase)


class RetainedLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.start = {"number": "0x12", "hash": "0x1234"}
        self.case = dict(status="0x1", blockNumber="0x13")
        self.cases = {name: dict(self.case, blockNumber=hex(height))
                      for height, name in enumerate(phase.LIFECYCLE, 0x13)}
        self.cases.update({name: dict(self.case, blockNumber=hex(height))
                           for height, name in enumerate(phase.ADDITIONAL_LIFECYCLE | phase.LATE_OUTCOMES, 0x100)})
        self.cases.update({
            "upgrade-cut": dict(status="0x1", blockNumber="0x10", to="diamond", sender="safe"),
            "pol-zero-activation-fee": dict(status="0x1", blockNumber="0x12", blockHash="0x1234"),
        })
        for name, (signature, error) in phase.SUPPLEMENTAL_OUTCOMES.items():
            self.cases[name].update(
                status="0x0" if error else "0x1",
                selector="0x" + phase.keccak(signature.encode())[:4].hex(),
            )
            if error:
                self.cases[name].update(
                    expectedError="0x" + phase.keccak(error.encode())[:4].hex(),
                    exactError=True, requiredState=["caseState"],
                )
        for name, signature, error in phase.coverage_configuration.INSTALLERS:
            self.cases[name].update(
                status="0x0", to="diamond", sender="safe",
                selector="0x" + phase.keccak(signature.encode())[:4].hex(),
                expectedError="0x" + phase.keccak(error.encode())[:4].hex(),
            )

    def test_release_rejects_an_installer_revert_from_the_wrong_caller_or_error(self):
        name = phase.coverage_configuration.INSTALLERS[0][0]
        for changes in ({"sender": "wallet"}, {"expectedError": "0x11111111"}, {"status": "0x1"}):
            rows = self.cases | {name: self.cases[name] | changes}
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "installed-state rejection"):
                phase.check_lifecycle(rows, self.start)

    def test_release_requires_success_after_the_exact_checkpoint(self):
        self.assertLessEqual(set(phase.LIFECYCLE), phase.MANDATORY)
        phase.check_lifecycle(self.cases, self.start)
        with self.assertRaisesRegex(ValueError, "checkpoint drift"):
            phase.check_lifecycle(self.cases, self.start | {"hash": "0x4567"})
        for name in ("composed-pool-create", "position-live-transfer", "config-treasury",
                     phase.composed_lifecycle.fee_lifecycle.FEES[0], phase.native_lifecycle.NATIVE[0],
                     phase.permissioned_lifecycle.PERMISSIONED[0]):
            for changes in ({"blockNumber": "0x12"}, {"status": "0x0"}, None):
                rows = dict(self.cases)
                if changes:
                    rows[name] = rows[name] | changes
                else:
                    del rows[name]
                with self.subTest(name=name, changes=changes), self.assertRaisesRegex(ValueError, name):
                    phase.check_lifecycle(rows, self.start)

    def test_release_rejects_shared_heights_or_transfer_after_exit(self):
        transfer = "position-live-transfer"
        for other in ("position-token-approve", "composed-lp-exit"):
            cases = self.cases | {transfer: self.cases[other]}
            with self.subTest(other=other), self.assertRaisesRegex(ValueError, "out-of-order"):
                phase.check_lifecycle(cases, self.start)

    def test_all_market_steps_must_be_unique_and_precede_final_configuration(self):
        self.assertEqual(len(set(phase.LIFECYCLE)), len(phase.LIFECYCLE))
        groups = (phase.position_lifecycle.HANDOVER, phase.composed_lifecycle.fee_lifecycle.FEES,
                  phase.configuration_lifecycle.REWARD_POLICY, phase.native_lifecycle.NATIVE,
                  phase.permissioned_lifecycle.PERMISSIONED, phase.configuration_lifecycle.CONFIGURE)
        for previous, following in zip(groups, groups[1:]):
            earlier, later = previous[-1], following[0]
            self.assertLess(phase.LIFECYCLE.index(earlier), phase.LIFECYCLE.index(later))
            cases = self.cases | {earlier: self.cases[later], later: self.cases[earlier]}
            with self.subTest(earlier=earlier, later=later), self.assertRaisesRegex(ValueError, "out-of-order"):
                phase.check_lifecycle(cases, self.start)

    def test_supplemental_outcomes_require_checkpoint_status_selector_and_scoped_revert(self):
        name = "accounting-batch-late-allocator-minimum"
        for changes in ({"blockNumber": self.start["number"]}, {"status": "0x1"}, {"selector": "0x11111111"},
                        {"expectedError": "0x11111111"}, {"exactError": False}, {"requiredState": []}):
            rows = self.cases | {name: self.cases[name] | changes}
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, name):
                phase.check_lifecycle(rows, self.start)

    def test_late_outcomes_are_required_after_the_retained_branch(self):
        for name in phase.LATE_OUTCOMES:
            rows = self.cases.copy()
            del rows[name]
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                phase.check_lifecycle(rows, self.start)

    @contextmanager
    def supplement(self, run, events):
        def record(group, event, status="0x1"):
            events.append(event)
            run.required.update({name: self.case | {"status": status} for name in group})

        with ExitStack() as patches:
            for module, member, group, event, status in (
                (phase.coverage_configuration, "discover", (), "discovery", "0x1"),
                (phase.coverage_configuration, "reject_installers", phase.INSTALLER_CASES, "installers", "0x0"),
                (phase.coverage_baskets, "cancel_staged_launch", (phase.coverage_baskets.CANCEL,), "cancel", "0x1"),
                (phase.credit_composition_lifecycle, "run_credit_composition",
                 phase.credit_composition_lifecycle.MANDATORY, "credit", "0x1"),
                (phase.coverage_configuration, "governance", phase.coverage_configuration.GOVERNANCE, "governance", "0x1"),
                (phase.genesis_lifecycle, "run_genesis", phase.genesis_lifecycle.MANDATORY, "genesis", "0x1"),
            ):
                def exercise(active, group=group, event=event, status=status, **_):
                    self.assertIs(active, run)
                    record(group, event, status)
                patches.enter_context(patch.object(module, member, side_effect=exercise))
            yield

    def test_transfer_and_controls_share_the_live_pool_before_settlement(self):
        events = []
        run = Mock(required={"upgrade-cut": {"status": "0x1"}})
        def govern(label, *_):
            if label is not None:
                run.required[label] = self.case
        run.govern.side_effect = govern
        run.scalar.return_value = "treasury"
        run.rpc.side_effect = [self.start, "0x1", True, self.start]

        def record(group, event):
            events.append(event)
            run.required.update(dict.fromkeys(group, self.case))

        def exercise(active, transfer):
            record(phase.composed_lifecycle.OPEN, "open")
            transfer(active, 19, "pool", "key")
            record(phase.composed_lifecycle.SETTLE, "settle")
            run.required.update(dict.fromkeys(phase.coverage_markets.MARKET_CASES, self.case))
            run.required.update({name: self.cases[name]
                                 for name in phase.SUPPLEMENTAL_OUTCOMES.keys() - phase.LATE_OUTCOMES})

        with (self.supplement(run, events),
              patch.object(phase.composed_lifecycle, "exercise", side_effect=exercise),
              patch.object(phase.position_lifecycle, "handover",
                           side_effect=lambda *_, **__: record(phase.position_lifecycle.HANDOVER, "transfer")) as handover,
              patch.object(phase.configuration_lifecycle, "controls",
                           side_effect=lambda *_, **__: record(phase.configuration_lifecycle.CONTROLS, "controls")) as controls,
              patch.object(phase.configuration_lifecycle, "exercise_reward_policy",
                           side_effect=lambda *_, **__: record(phase.configuration_lifecycle.REWARD_POLICY, "policy")),
              patch.object(phase.native_lifecycle, "exercise",
                           side_effect=lambda *_, **__: record(phase.native_lifecycle.NATIVE, "native")) as native,
              patch.object(phase.permissioned_lifecycle, "exercise",
                           side_effect=lambda *_, **__: record(phase.permissioned_lifecycle.PERMISSIONED, "venue")) as venue,
              patch.object(phase.configuration_lifecycle, "configure",
                           side_effect=lambda *_, **__: record(phase.configuration_lifecycle.CONFIGURE, "configure"))):
            self.assertEqual(phase.retained_lifecycle(run), self.start)
        handover.assert_called_once_with(run, 19, "pool", "key")
        controls.assert_called_once_with(run, "pool", 19)
        native.assert_called_once_with(run)
        venue.assert_called_once_with(run)
        run.govern.assert_any_call(None, "setTreasury(address)", "treasury")
        self.assertEqual(events, ["discovery", "installers", "cancel", "credit", "open", "transfer", "controls",
                                  "settle", "policy", "native", "venue", "configure", "governance", "genesis"])
        self.assertEqual([c.args[0] for c in run.rpc.call_args_list],
                         ["eth_getBlockByNumber", "evm_snapshot", "evm_revert", "eth_getBlockByNumber"])

    def test_rejects_missing_upgrade_before_changing_chain_state(self):
        run = Mock(required={})
        with self.assertRaisesRegex(ValueError, "mined upgrade"):
            phase.retained_lifecycle(run)
        run.rpc.assert_not_called()

    def test_skipped_lifecycle_stops_before_matrix_and_restores_state(self):
        run = Mock(required={"upgrade-cut": {"status": "0x1"}})
        run.rpc.side_effect = [self.start, "0x1", True, self.start]
        with (self.supplement(run, []),
              patch.object(phase.composed_lifecycle, "exercise"),
              patch.object(phase.configuration_lifecycle, "exercise_reward_policy"),
              patch.object(phase.native_lifecycle, "exercise"),
              patch.object(phase.permissioned_lifecycle, "exercise"),
              patch.object(phase.configuration_lifecycle, "configure"),
              self.assertRaisesRegex(ValueError, "incomplete or out-of-order lifecycle")):
            phase.retained_lifecycle(run)
        self.assertEqual(run.rpc.call_args_list[-2].args, ("evm_revert", ["0x1"]))
