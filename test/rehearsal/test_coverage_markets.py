"""Check the Market Tape assertion against independent canonical and historical data."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch

HELPERS = Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"
sys.path.insert(0, str(HELPERS))

import coverage_markets as markets
from phase_two_runtime import keccak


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

    def test_reward_position_close_requires_exact_owner_index_and_receipt(self):
        position = 3
        run = Mock(diamond=f"0x{1:040x}", alice=f"0x{2:040x}")
        log = dict(address=run.diamond, data="0x", topics=[
            "0x" + keccak(b"PositionClosed(uint256)").hex(), f"0x{position:064x}",
        ])
        for positions_after, exists, logs, succeeds in (
            ([2, 4], False, [log], True),
            ([2, 5], False, [log], False),
            ([2, 4], True, [log], False),
            ([2, 4], False, [], False),
        ):
            with (
                self.subTest(positions_after=positions_after, exists=exists, has_receipt=bool(logs)),
                patch.object(markets, "owner_index", side_effect=[(3, [2, 3, 4]), (2, positions_after)]),
                patch.object(markets, "data", return_value="close-calldata"),
            ):
                run.send.reset_mock()
                run.send.return_value = {"logs": logs}
                run.scalar.return_value = (exists, 0, 0, 0)
                if succeeds:
                    markets.close_reward_position(run, "close-case", position)
                    run.send.assert_called_once_with("close-case", run.diamond, "close-calldata", sender=run.alice)
                else:
                    with self.assertRaisesRegex(ValueError, "close did not reconcile"):
                        markets.close_reward_position(run, "close-case", position)

    def test_forfeited_statics_funds_the_next_period_only_at_the_boundary(self):
        cutoff, period, forfeited = 100, 4, 10
        before = [0] * 19
        at = [0] * 19
        before[1], before[4], before[8], before[9] = 2_000, cutoff, cutoff, period
        before[11:16] = [80, forfeited, 100, 20, 17]
        before[18] = 6
        at[1], at[7], at[8], at[9] = 2_000, cutoff, 200, period + 1
        at[11], at[13], at[14], at[16], at[18] = 73, 117, 18, 123, 8
        for final_state, message in (
            (at, None), ([*at[:12], 1, *at[13:]], "did not mature into the next period"),
        ):
            cycle = Mock()
            cycle.now.return_value = cutoff - 2
            cycle.view.side_effect = ["gauge reserve", before, final_state]
            cycle.amount.return_value = 20
            cycle.balance.return_value = 50
            cycle.run.rpc.side_effect = [None, {"timestamp": hex(cutoff - 1)}, None, {"timestamp": hex(cutoff)}]
            cycle.send.side_effect = [dict(blockHash="prior"), dict(blockHash="boundary")]
            with patch.object(markets, "event_words", return_value=iter([[2_000, 18, 123]])):
                if message:
                    with self.assertRaisesRegex(ValueError, message):
                        markets.checkpoint_protocol_forfeit_maturity(cycle, (cutoff, period, forfeited))
                else:
                    markets.checkpoint_protocol_forfeit_maturity(cycle, (cutoff, period, forfeited))
                    self.assertEqual(cycle.send.call_args_list, [
                        call(f"coverage-statics-forfeit-{phase}", markets.GAUGE_CHECKPOINT, 20,
                             sender=cycle.run.liquidator) for phase in ("before-maturity", "maturity")
                    ])
