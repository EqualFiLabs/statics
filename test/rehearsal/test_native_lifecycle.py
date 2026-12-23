"""Offline checks for native lifecycle attribution and exact mined payouts."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

HELPERS = Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"
with patch.object(sys, "path", [str(HELPERS), *sys.path]):
    import native_lifecycle as native


def address(number):
    return f"0x{number:040x}"


class NativeLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.run = SimpleNamespace(
            diamond=address(1), statics=address(2), weth=address(3), alice=address(4),
            candidate={"manager": address(5), "generalHookV2": address(6), "router": address(7)},
            call=Mock(return_value=[address(8)]), rpc=Mock(return_value="0x0"),
            pool_id=Mock(return_value="0x" + "21" * 32), warp=Mock(), govern=Mock(),
        )
        self.cycle = native.NativeLifecycle(self.run)

    def test_receipt_adjusts_only_native_delta_for_actual_gas(self):
        receipt = {"gasUsed": "0xa", "effectiveGasPrice": "0x3"}
        with patch.object(self.cycle, "balances", return_value=(63, 77)):
            self.assertEqual(self.cycle.wallet_delta(receipt, (100, 70)), (-7, 7))

    def test_gross_statement_rejects_an_incorrect_payment_even_with_a_matching_net(self):
        owner = self.run.alice
        statement = (10, 20, int(owner, 16), int(owner, 16), 30, 28, 30, 29)
        native.check_statement(statement, (10, 20), owner, owner, (30, 30), (-2, -1))
        with self.assertRaisesRegex(ValueError, "gross liquidity statement"):
            native.check_statement(statement, (10, 20), owner, owner, (31, 30), (-2, -1))

    def test_swap_rejects_rounded_output_and_wrapping(self):
        for deltas, supplies, succeeds in (
            ((-7, 5), (10, 10), True),
            ((-7, 4), (10, 10), False),
            ((-7, 5), (10, 11), False),
        ):
            with (
                self.subTest(deltas=deltas, supplies=supplies),
                patch.object(self.cycle, "balances", return_value=(100, 100)),
                patch.object(self.cycle, "supply", side_effect=supplies),
                patch.object(self.cycle, "send", return_value="receipt") as send,
                patch.object(self.cycle, "wallet_delta", return_value=deltas),
            ):
                if succeeds:
                    self.cycle.swap("native-test", True, 5)
                    self.assertEqual(send.call_args.kwargs, {"target": self.cycle.router, "value": native.UNIT})
                else:
                    with self.assertRaisesRegex(ValueError, "did not realize its amount"):
                        self.cycle.swap("native-test", True, 5)

    def test_pol_checks_diamond_and_book_side_of_both_assets(self):
        before, change = ((10, 20), (100, 200)), (-3, 4)
        with patch.object(self.cycle, "pol_custody", side_effect=[((7, 24), (97, 204)), ((7, 24), (97, 200))]):
            self.cycle.check_pol_custody(before, change)
            with self.assertRaisesRegex(ValueError, "reservation and Diamond balance"):
                self.cycle.check_pol_custody(before, change)

    def test_global_and_lp_rewards_share_one_mined_weth_payment(self):
        cycle = self.cycle
        cycle.stake_position, cycle.position, cycle.attached = 10, 11, 12
        cycle.token_id, cycle.attached_token_id = 13, 14
        assets = (self.run.statics, self.run.weth)
        views = [[0], [5], (2, assets, [7, 9]), (2, assets, [0, 0]), 0, 0, 0, 0]
        self.run.call.return_value = ("0x" + "42" * 32, True)
        with (
            patch.object(cycle, "view", side_effect=views),
            patch.object(cycle, "send", return_value="receipt") as send,
            patch.object(cycle, "exit") as exit_leg,
            patch.object(cycle, "balance", side_effect=[100, 100, 107, 114]),
            patch.object(cycle, "event", side_effect=[[7], [14]]) as event,
        ):
            cycle.finish_gauge()
        self.assertEqual(exit_leg.call_args_list, [
            call("native-managed-exit", 11, 13, 10 * native.UNIT), call("native-attached-exit", 12, 14, native.UNIT),
        ])
        self.assertIn(call("native-aggregate-claim", native.AGGREGATE, [(10, [self.run.weth], [5])],
                           [(11, cycle.pool, [0, 1], [7, 9])], [], self.run.alice), send.call_args_list)
        paid = "AggregatedRewardPaid(address,address,uint256)"
        self.assertEqual(event.call_args_list,
                         [call("receipt", paid, [self.run.alice, token], 1) for token in assets])

    def test_each_aggregate_credit_must_match_the_wallet(self):
        cycle = self.cycle
        cycle.stake_position, cycle.position, cycle.attached = 10, 11, 12
        cycle.token_id, cycle.attached_token_id = 13, 14
        assets = (self.run.statics, self.run.weth)
        views = [[0], [5], (2, assets, [7, 9]), (2, assets, [0, 0])]
        with (
            patch.object(cycle, "view", side_effect=views),
            patch.object(cycle, "send"),
            patch.object(cycle, "exit"),
            patch.object(cycle, "balance", side_effect=[100, 100, 107, 113]),
            patch.object(cycle, "event", side_effect=[[7], [14]]),
            self.assertRaisesRegex(ValueError, "aggregate payout drifted"),
        ):
            cycle.finish_gauge()


if __name__ == "__main__":
    unittest.main()
