"""Verify that aggregated evidence rejects drift in each custody book."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"))

from accounting_outcomes import check_batch_custody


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
