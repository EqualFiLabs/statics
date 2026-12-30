"""Check the Market Tape assertion against independent canonical and historical data."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

HELPERS = Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"
sys.path.insert(0, str(HELPERS))

import coverage_markets as markets


class MarketObservationsTest(unittest.TestCase):
    def test_market_observation_reconciles_committed_and_current_tape(self):
        canonical = [1, 2, 3, 4, 5, 6, 2, 0, 2, -20, 100, -2, 3000, 1, 0]
        history = [100, -2, 3000, 1, 2, -20, *canonical[:8]]
        current = [160, -2, 3000, 1, 2, -140, *canonical[:8]]
        config = [True, True, 60, 1, 8, 1, 2, 100, 0, 0]
        for fault in (None, "history", "current"):
            returned = ([*current[:5], 0, *current[6:]] if fault == "current" else current,
                        [99, *history[1:]] if fault == "history" else history)
            run = Mock()
            run.rpc.return_value = {"timestamp": hex(160)}
            run.scalar.side_effect = [config, history, returned, canonical]
            if fault:
                with self.subTest(fault=fault), self.assertRaisesRegex(ValueError, "disagrees"):
                    markets.observations(run, "pool")
            else:
                markets.observations(run, "pool")
                self.assertEqual(run.scalar.call_args_list[2].args[2:], ("pool", [0, 60]))
