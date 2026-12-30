"""Verify that aggregated evidence rejects drift in each custody book."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"))

from accounting_outcomes import check_batch_custody, check_schedule_boundary


class AccountingOutcomesTest(unittest.TestCase):
    def test_batch_payout_debits_sources_and_clears_temporary_custody(self):
        before = dict(receiver=[100, 300], diamond=[2000, 3000], globalReserve=[1500, 2000],
                      globalFunded=[300, 400], fees=[600, 700], lp=[80, 90], allocator=200, staged=[0, 0])
        after = dict(receiver=[110, 350], diamond=[1990, 2950], globalReserve=[1490, 1950],
                     globalFunded=[290, 380], fees=[590, 680], lp=[95, 89], allocator=171, staged=[0, 0])
        check_batch_custody(before, after, [10, 20], 1, 29, [10, 50])
        for key in after:
            with self.subTest(key=key):
                bad = deepcopy(after)
                if key == "allocator":
                    bad[key] += 1
                else:
                    bad[key][1] += 1
                with self.assertRaisesRegex(ValueError, "aggregated batch"):
                    check_batch_custody(before, bad, [10, 20], 1, 29, [10, 50])


    def test_rollover_checks_mined_times_and_reads_the_new_budget(self):
        starting = [0] * 19
        starting[1] = 400
        starting[6:10] = [119, 0, 120, 3]
        starting[11:15] = [1000, 0, 40, 40]
        before = starting.copy()
        before[15] = 39
        at = before.copy()
        at[6:10] = [120, 120, 240, 4]
        at[11:16] = [960, 40, 40, 40, 0]
        after = at.copy()
        after[6] = 121

        for timestamp in (120, 121):
            with self.subTest(at=timestamp):
                run = Mock()
                run.rpc.side_effect = [None, {"timestamp": hex(119)}, None, {"timestamp": hex(timestamp)},
                                       None, {"timestamp": hex(121)}]
                run.send.return_value = {"blockHash": "0xab"}
                cycle = Mock(run=run)
                cycle.view.side_effect = ["reserve", starting, before, at, after]
                cycle.amount.return_value = 1040
                cycle.balance.return_value = 1060
                cycle.now.return_value = 100
                with (patch("accounting_outcomes.data", return_value="0x01"),
                      patch("accounting_outcomes.event_words", return_value=[[400, 40, 0]])):
                    if timestamp == 120:
                        check_schedule_boundary(cycle, 52)
                        self.assertEqual(run.rpc.call_args_list[::2], [
                            call("evm_setNextBlockTimestamp", [119]), call("evm_setNextBlockTimestamp", [120]),
                            call("evm_setNextBlockTimestamp", [121]),
                        ])
                    else:
                        with self.assertRaisesRegex(ValueError, "mined outside"):
                            check_schedule_boundary(cycle, 52)
