"""Require one continuous post-upgrade lifecycle and validated receipt evidence."""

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
        self.cases = {name: self.case.copy() for name in phase.LIFECYCLE}
        self.cases.update({
            "upgrade-cut": dict(status="0x1", blockNumber="0x10"),
            "pol-zero-activation-fee": dict(status="0x1", blockNumber="0x12", blockHash="0x1234"),
        })

    def test_release_requires_success_after_the_exact_checkpoint(self):
        self.assertLessEqual(phase.LIFECYCLE, phase.MANDATORY)
        phase.check_lifecycle(self.cases, self.start)
        with self.assertRaisesRegex(ValueError, "checkpoint drift"):
            phase.check_lifecycle(self.cases, self.start | {"hash": "0x4567"})
        for group in (phase.composed_lifecycle, phase.position_lifecycle, phase.configuration_lifecycle):
            name = next(iter(group.MANDATORY))
            for changes in ({"blockNumber": "0x12"}, {"status": "0x0"}, None):
                rows = dict(self.cases)
                if changes:
                    rows[name] = self.case | changes
                else:
                    del rows[name]
                with self.subTest(name=name, changes=changes), self.assertRaisesRegex(ValueError, name):
                    phase.check_lifecycle(rows, self.start)

    def test_transfer_and_controls_share_the_live_pool_before_settlement(self):
        events = []
        run = Mock(required={"upgrade-cut": {"status": "0x1"}})
        run.govern.side_effect = lambda label, *_: run.required.update({label: self.case})
        run.rpc.side_effect = [self.start, "0x1", True, self.start]

        def record(group, event):
            events.append(event)
            run.required.update(dict.fromkeys(group.MANDATORY, self.case))

        def exercise(active, transfer):
            events.append("open")
            transfer(active, 19, "pool", "key")
            record(phase.composed_lifecycle, "settle")

        with (patch.object(phase.composed_lifecycle, "exercise", side_effect=exercise),
              patch.object(phase.position_lifecycle, "handover",
                           side_effect=lambda *_: record(phase.position_lifecycle, "transfer")) as handover,
              patch.object(phase.configuration_lifecycle, "controls",
                           side_effect=lambda *_: events.append("controls")) as controls,
              patch.object(phase.configuration_lifecycle, "configure",
                           side_effect=lambda *_: record(phase.configuration_lifecycle, "configure"))):
            self.assertEqual(phase.retained_lifecycle(run), self.start)
        handover.assert_called_once_with(run, 19, "pool", "key")
        controls.assert_called_once_with(run, "pool")
        self.assertEqual(events, ["open", "transfer", "controls", "settle", "configure"])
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
        with (patch.object(phase.composed_lifecycle, "exercise"), patch.object(phase.configuration_lifecycle, "configure"),
              self.assertRaisesRegex(ValueError, "incomplete successful lifecycle")):
            phase.retained_lifecycle(run)
        self.assertEqual(run.rpc.call_args_list[-2].args, ("evm_revert", ["0x1"]))
