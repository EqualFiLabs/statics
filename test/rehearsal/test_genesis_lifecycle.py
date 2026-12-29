"""Unit checks for the accounting assertions shared by the Genesis fork scenarios."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"))

from genesis_lifecycle import verify_payout, verify_reward_reserve


class GenesisLifecycleTest(unittest.TestCase):
    def test_reserve_covers_uncrystallized_claimable_treasury_and_deferred_recovery(self):
        book = (150, 0, 120, 100, 70, 30, 20)
        verify_reward_reserve(book, 125, 15)
        with self.assertRaisesRegex(ValueError, "custody"):
            verify_reward_reserve(book, 110, 15)

    def test_reserve_rejects_crystallized_rewards_missing_from_liabilities(self):
        mismatched = (150, 0, 120, 100, 68, 30, 20)
        with self.assertRaisesRegex(ValueError, "reward book"):
            verify_reward_reserve(mismatched, 125, 15)

    def test_claim_balances_cover_both_assets(self):
        before = {"statics": (20, 100, 1000), "weth": (30, 90, 900)}
        amounts = {"statics": 10, "weth": 0}
        after = {"statics": (30, 90, 990), "weth": (30, 90, 900)}
        verify_payout(before, after, amounts)
        after["weth"] = (30, 90, 899)
        with self.assertRaisesRegex(ValueError, "reconcile"):
            verify_payout(before, after, amounts)

    def test_zero_value_claim_does_not_count(self):
        state = {"statics": (20, 100, 1000)}
        with self.assertRaisesRegex(ValueError, "paid zero"):
            verify_payout(state, state, {"statics": 0})


if __name__ == "__main__":
    unittest.main()
