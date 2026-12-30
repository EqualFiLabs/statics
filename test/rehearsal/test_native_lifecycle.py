"""Offline checks for native lifecycle attribution and exact mined payouts."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

HELPERS = Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"
with patch.object(sys, "path", [str(HELPERS), *sys.path]):
    import native_lifecycle as native
    from phase_two_runtime import keccak


def address(number):
    return f"0x{number:040x}"


def event_log(emitter, signature, indexed, words):
    return dict(address=emitter,
                topics=["0x" + keccak(signature.encode()).hex(), *(f"0x{int(value, 16):064x}" for value in indexed)],
                data="0x" + "".join(f"{word:064x}" for word in words))


class NativeLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.run = SimpleNamespace(
            diamond=address(1), statics=address(2), weth=address(3), alice=address(4),
            candidate={"manager": address(5), "generalHookV2": address(6), "router": address(7)},
            call=Mock(return_value=[address(8)]), rpc=Mock(return_value="0x0"),
            pool_id=Mock(return_value="0x" + "21" * 32), warp=Mock(), govern=Mock(),
            reward_source_state=Mock(),
        )
        self.cycle = native.NativeLifecycle(self.run)

    def test_decodes_native_receipt_from_the_diamond_and_position(self):
        topic = "0x" + keccak(native.FEES_COLLECTED.encode()).hex()
        log = dict(address=self.run.diamond, topics=[topic, *(f"0x{word:064x}" for word in (1, 2, 3))],
                   data="0x" + "".join(f"{word:064x}" for word in (4, 15, 16)))
        receipt = dict(logs=[log, dict(log, address=self.cycle.manager)])
        self.assertEqual(self.cycle.event(receipt, native.FEES_COLLECTED, ["0x1", "0x2", "0x3"], 3),
                         [4, 15, 16])
        with self.assertRaisesRegex(ValueError, "expected one"):
            self.cycle.event(receipt, native.FEES_COLLECTED, ["0x1", "0x2", "0x4"], 3)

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

    def test_pol_settlement_state_reuses_custody_and_hook_claim_reads(self):
        cycle = self.cycle
        self.run.pool_manager = address(9)
        self.run.reward_source_state.side_effect = [dict(claims=9, liability=8), dict(claims=7, liability=6)]
        with (
            patch.object(cycle, "pending_pol", return_value=(1, 2)),
            patch.object(cycle, "pol_custody", return_value=((3, 4), (20, 30))),
            patch.object(cycle, "balances", return_value=(40, 50)) as balances,
            patch.object(cycle, "view", side_effect=[60, 70]),
            patch.object(cycle, "supply", return_value=100),
        ):
            self.assertEqual(cycle.pol_settlement_state(), dict(
                pending=(1, 2), inventory=(3, 4), diamond=(20, 30), manager=(40, 50), reserved=(60, 70),
                claim=(9, 7), liability=(8, 6), weth_supply=100,
            ))
        balances.assert_called_once_with(self.run.pool_manager)
        self.assertEqual(self.run.reward_source_state.call_args_list, [call(cycle.hook, asset) for asset in cycle.assets])

    def test_pol_currency_settlement_reconciles_deltas_and_a_zero_replay(self):
        cycle = self.cycle
        manager = self.run.pool_manager = address(9)
        asset = self.run.statics
        before = dict(pending=(7, 8), inventory=(10, 20), diamond=(200, 300), manager=(500, 600),
                      reserved=(20, 30), claim=(10, 11), liability=(10, 11), weth_supply=99)
        after = before | dict(pending=(7, 4), inventory=(10, 24), diamond=(200, 304), manager=(500, 596),
                              reserved=(20, 34), claim=(10, 7), liability=(10, 7))
        settled_logs = [event_log(self.run.diamond, native.POL_SETTLED, [cycle.pool, asset], [4]),
                        event_log(cycle.hook, native.HOOK_POL_SETTLED, [cycle.pool, asset, self.run.diamond], [4]),
                        event_log(manager, native.CLAIM_TRANSFER, [cycle.hook, native.ZERO, asset], [int(cycle.hook, 16), 4]),
                        event_log(asset, "Transfer(address,address,uint256)", [manager, self.run.diamond], [4])]
        replay = event_log(self.run.diamond, native.POL_SETTLED, [cycle.pool, asset], [0])
        exhausted = after | {"pending": (7, 0)}
        for opening, ending, logs, expected, message in (
            (before, after, settled_logs, 4, None),
            (before, after | {"inventory": (11, 24)}, settled_logs, 4, "both currencies of inventory"),
            (before, after, settled_logs[:-1], 4, "ERC20 POL inventory transfer"),
            (exhausted, exhausted, [replay], 0, None),
            (before, before, [replay], 0, "does not match pending inventory"),
        ):
            with (
                self.subTest(ending=ending, expected=expected),
                patch.object(cycle, "pol_settlement_state", side_effect=[opening, ending]),
                patch.object(cycle, "send", return_value={"logs": logs}) as send,
            ):
                if message:
                    with self.assertRaisesRegex(ValueError, message):
                        cycle.settle_pol_currency("settlement", 1, expected, expected)
                else:
                    cycle.settle_pol_currency("settlement", 1, expected, expected)
                    send.assert_called_once_with("settlement", native.SETTLE_POL, cycle.pool, asset, expected)

    def test_mined_bounds_require_the_signed_abi_words(self):
        native.check_mined_range([2**256 - 1200, 1200], -1200, 1200)
        with self.assertRaisesRegex(ValueError, "unexpected signed ticks"):
            native.check_mined_range([1200, 1200], -1200, 1200)

    def test_attached_position_creation_precedes_the_swap_liability_baseline(self):
        cycle = Mock()
        cycle.new_position.return_value = 42
        with patch.object(native, "NativeLifecycle", return_value=cycle):
            native.exercise(self.run)
        self.assertEqual(cycle.attached, 42)
        self.assertEqual(cycle.method_calls[:5], [
            call.open(), call.new_position("native-attached-position"), call.start_staker_accrual(),
            call.managed(), call.attach(),
        ])
        self.assertLess(native.NATIVE.index("native-attached-position"), native.NATIVE.index("native-swap-in-eth"))

    def test_accrual_attributes_the_fee_receipts_to_the_legacy_stake(self):
        cycle = self.cycle
        self.run.reward_source_state.side_effect = [
            {"pending": 0, "claims": 7, "liability": 7},
            {"pending": 20, "claims": 30, "liability": 30},
        ]
        with (
            patch.object(cycle, "view", side_effect=[0, 12, 20, 32]),
            patch.object(cycle, "staker_entitlement", side_effect=[4, 9]),
            patch.object(native, "swap_reward", return_value=20) as swap_reward,
        ):
            cycle.start_staker_accrual()
            cycle.confirm_staker_accrual()
        self.assertEqual(cycle.staker_earned, 5)
        self.assertEqual(cycle.native_staker_fees, 20)
        swap_reward.assert_called_once_with(cycle.swap_receipts, cycle.hook, cycle.pool, native.ZERO)

    def test_accrual_rejects_preexisting_unfunded_weth_or_unbacked_native_claims(self):
        for pending, claims, liability, unfunded, reason in (
            (0, 7, 7, 1, "empty WETH funding queue"),
            (1, 7, 7, 0, "empty WETH funding queue"),
            (0, 8, 7, 0, "not backed by ERC-6909"),
        ):
            with self.subTest(pending=pending, claims=claims, unfunded=unfunded):
                self.run.reward_source_state.return_value = {"pending": pending, "claims": claims, "liability": liability}
                with patch.object(self.cycle, "view", return_value=unfunded), self.assertRaisesRegex(ValueError, reason):
                    self.cycle.start_staker_accrual()

    def test_staker_funding_matches_exact_eth_claim_and_weth_inflow(self):
        cycle = self.cycle
        cycle.native_staker_fees, cycle.staker_baseline, cycle.staker_earned = 20, 4, 5
        for wrap, funded, after_claims in ((20, 20, 7), (21, 20, 7), (20, 21, 7), (20, 20, 8)):
            with self.subTest(wrap=wrap, funded=funded, claims_after=after_claims):
                self.run.reward_source_state.side_effect = [
                    {"pending": 20, "claims": 27, "liability": 27},
                    {"pending": 0, "claims": after_claims, "liability": after_claims},
                ]
                with (
                    patch.object(cycle, "view", side_effect=[20, "fee-account", 70, 60, 0, 90, 80]),
                    patch.object(cycle, "reserves", return_value=(11, 12)),
                    patch.object(cycle, "supply", side_effect=[100, 120]),
                    patch.object(cycle, "balance", side_effect=[80, 100]),
                    patch.object(cycle, "staker_entitlement", return_value=9),
                    patch.object(cycle, "send", return_value="receipt") as send,
                    patch.object(cycle, "event", side_effect=[[wrap], [funded, 0]]) as event,
                ):
                    if (wrap, funded, after_claims) == (20, 20, 7):
                        cycle.fund_staker_rewards()
                    else:
                        with self.assertRaisesRegex(ValueError, "does not reconcile the ETH source"):
                            cycle.fund_staker_rewards()
                send.assert_called_once_with("native-staker-fund", "settlePublicSwapRewards(address,uint256)",
                                             self.run.weth, native.MAX)
                self.assertEqual(event.call_args_list, [
                    call("receipt", native.WETH_WRAPPED, [self.run.weth], 1),
                    call("receipt", native.WETH_FUNDED, [self.run.weth], 2),
                ])

    def test_global_and_lp_rewards_share_one_mined_weth_payment(self):
        cycle = self.cycle
        cycle.stake_position, cycle.position, cycle.attached = 10, 11, 12
        cycle.token_id, cycle.attached_token_id = 13, 14
        cycle.staker_baseline, cycle.staker_earned = 3, 2
        assets = (self.run.statics, self.run.weth)
        views = [[0], [5], (2, assets, [7, 9]), (2, assets, [0, 0]), 0, 0, 0, 0]
        self.run.call.return_value = ("0x" + "42" * 32, True)
        with (
            patch.object(cycle, "view", side_effect=views),
            patch.object(cycle, "send", return_value="receipt") as send,
            patch.object(cycle, "exit") as exit_leg,
            patch.object(cycle, "reject_retired_swap") as reject,
            patch.object(cycle, "balance", side_effect=[100, 100, 107, 114]),
            patch.object(cycle, "event", side_effect=[[7], [14]]) as event,
        ):
            cycle.finish_gauge()
        reject.assert_called_once_with()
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
        cycle.staker_baseline, cycle.staker_earned = 3, 2
        assets = (self.run.statics, self.run.weth)
        views = [[0], [5], (2, assets, [7, 9]), (2, assets, [0, 0])]
        with (
            patch.object(cycle, "view", side_effect=views),
            patch.object(cycle, "send"),
            patch.object(cycle, "exit"),
            patch.object(cycle, "reject_retired_swap"),
            patch.object(cycle, "balance", side_effect=[100, 100, 107, 113]),
            patch.object(cycle, "event", side_effect=[[7], [14]]),
            self.assertRaisesRegex(ValueError, "aggregate payout drifted"),
        ):
            cycle.finish_gauge()


if __name__ == "__main__":
    unittest.main()
