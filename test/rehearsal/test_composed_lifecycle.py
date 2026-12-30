"""Offline regressions for the composed rehearsal's ordering and checks."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

HELPERS = Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"
with patch.object(sys, "path", [str(HELPERS), *sys.path]):
    import composed_lifecycle as composed


def address(number):
    return f"0x{number:040x}"


def gauge_reserve(*, active, finish=0, budget=0):
    reserve = [0] * 19
    reserve[0] = active
    reserve[1] = 400
    reserve[8] = finish
    reserve[14] = budget
    return reserve


class ComposedLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.run = SimpleNamespace(
            diamond=address(1), weth=address(3), statics=address(2), alice=address(4), bob=address(5),
            liquidator=address(6), candidate={"generalHookV2": address(7)}, govern=Mock(),
        )
        self.cycle = composed.ComposedLifecycle(self.run)

    def test_live_handover_precedes_creator_transfer_and_unwind(self):
        forfeit = (100, 4, 10)
        cycle = Mock(position=17, pool="0x" + "21" * 32, key=(*self.cycle.assets, 3000, 60, self.cycle.hook),
                     protocol_forfeit=forfeit)
        owner = self.run.alice

        def lookup(signature, position):
            self.assertEqual((signature, position), (composed.OWNER, cycle.position))
            return owner

        def transfer(run, position, pool, key):
            nonlocal owner
            self.assertIs(run, self.run)
            self.assertEqual((position, pool, key), (cycle.position, cycle.pool, cycle.key))
            self.assertEqual(cycle.method_calls, [
                call.open(), call.accrue(), call.view(composed.OWNER, cycle.position),
            ])
            owner = self.run.bob

        cycle.view.side_effect = lookup
        handover = Mock(side_effect=transfer)
        with (patch.object(composed, "ComposedLifecycle", return_value=cycle),
              patch.object(composed.accounting_outcomes, "settle_initial_batch",
                           side_effect=lambda active: active.settle_initial_batch()),
              patch.object(composed.fee_lifecycle, "exercise", side_effect=lambda active: active.configure_fees()),
              patch.object(composed.coverage_markets, "checkpoint_protocol_forfeit_maturity",
                           side_effect=lambda active, state: active.check_maturity(state)) as checkpoint):
            composed.exercise(self.run, handover)
        handover.assert_called_once_with(self.run, cycle.position, cycle.pool, cycle.key)
        checkpoint.assert_called_once_with(cycle, forfeit)
        self.assertEqual(cycle.method_calls[-8:], [
            call.view(composed.OWNER, cycle.position), call.settle_initial_batch(), call.configure_fees(),
            call.settle_pool_fees(),
            call.transfer_creator(), call.unwind_position(), call.finish_pool(), call.check_maturity(forfeit),
        ])

    def test_handover_must_deliver_the_funded_position_to_bob(self):
        cycle = Mock()
        cycle.view.return_value = self.run.alice
        handover = Mock()
        with patch.object(composed, "ComposedLifecycle", return_value=cycle):
            with self.assertRaisesRegex(ValueError, "did not reach Bob"):
                composed.exercise(self.run, handover)
        handover.assert_called_once()
        cycle.transfer_creator.assert_not_called()
        cycle.unwind_position.assert_not_called()

    def prepare_schedule(self, *reserve_reads):
        with (
            patch.object(self.cycle, "amount", return_value=52),
            patch.object(self.cycle, "view", side_effect=reserve_reads),
            patch.object(self.cycle, "now", return_value=600),
            patch.object(self.cycle, "warp_to") as warp,
            patch.object(self.cycle, "send") as send,
            patch.object(composed.accounting_outcomes, "reject_schedule_limit") as reject,
            patch.object(composed.accounting_outcomes, "check_schedule_boundary") as boundary,
        ):
            self.cycle.prepare_schedule()
        reject.assert_called_once_with(self.cycle, 52)
        boundary.assert_called_once_with(self.cycle, 52)
        return warp, send

    def test_pool_uses_the_verified_quote_and_checks_registration(self):
        pool = "0x" + "21" * 32
        key = (*self.cycle.assets, 3000, 60, self.cycle.hook)
        digest = "0x" + "12" * 32
        self.run.deadline = Mock(return_value=250)
        self.run.pool_id = Mock(return_value=pool)
        self.run.state_view = address(8)
        self.run.call = Mock(return_value=[composed.Q96, 0, 0, 0])
        responses = [
            [key, pool, composed.Q96, 7, 0, 7, digest], False, True,
            [pool, key, 2, False, 0, composed.ZERO, self.run.alice],
        ]
        with (
            patch.object(self.cycle, "amount", return_value=7),
            patch.object(self.cycle, "view", side_effect=responses) as view,
            patch.object(self.cycle, "send") as send,
        ):
            self.cycle.create_pool()
        params = (*reversed(self.cycle.assets), 3000, 60, composed.Q96,
                  (500, 500), self.run.alice, False, 9401, 250)
        self.run.pool_id.assert_called_once_with(key)
        self.run.call.assert_called_once_with(
            self.run.state_view, "getSlot0(bytes32)(uint160,int24,uint24,uint24)", pool,
        )
        self.assertEqual(view.call_args_list, [
            call(composed.QUOTE, params), call(composed.REGISTERED, pool),
            call(composed.REGISTERED, pool), call(composed.POOL, pool),
        ])
        send.assert_called_once_with("composed-pool-create", f"createPool({composed.GENERAL},bytes)",
                                     params, "0x", value=7)

    def test_pool_creation_rejects_a_quote_with_different_terms(self):
        pool = "0x" + "21" * 32
        key = (*self.cycle.assets, 3000, 60, self.cycle.hook)
        self.run.deadline = Mock(return_value=250)
        self.run.pool_id = Mock(return_value=pool)
        bad_quote = [key, pool, composed.Q96, 7, 0, 8, "0x" + "12" * 32]
        with (
            patch.object(self.cycle, "amount", return_value=7),
            patch.object(self.cycle, "view", return_value=bad_quote),
            patch.object(self.cycle, "send") as send,
            self.assertRaisesRegex(ValueError, "pool quote disagrees"),
        ):
            self.cycle.create_pool()
        send.assert_not_called()

    def test_inactive_schedule_funds_the_reserve_and_activates(self):
        steps = Mock()
        steps.attach_mock(self.run.govern, "govern")
        with (
            patch.object(self.cycle, "amount", return_value=52),
            patch.object(self.cycle, "view", side_effect=[
                gauge_reserve(active=False), gauge_reserve(active=True, finish=700, budget=100),
            ]),
            patch.object(self.cycle, "send", steps.send),
            patch.object(composed.accounting_outcomes, "reject_schedule_limit", steps.reject_schedule),
            patch.object(composed.accounting_outcomes, "check_schedule_boundary", steps.check_boundary),
        ):
            self.cycle.prepare_schedule()
        self.assertEqual(steps.mock_calls, [
            call.send("composed-gauge-fund", "fundGaugeReserve(uint256)", 100 * composed.UNIT),
            call.govern(None, "activateGaugeSchedule()"),
            call.send("composed-gauge-schedule", "checkpointGaugeSchedule(uint16)", 52, sender=self.run.liquidator),
            call.reject_schedule(self.cycle, 52),
            call.check_boundary(self.cycle, 52),
        ])

    def test_active_schedule_warps_to_maturity_only_when_current_budget_is_empty(self):
        for budget in (0, 100):
            with self.subTest(budget=budget):
                warp, send = self.prepare_schedule(
                    gauge_reserve(active=True, finish=700, budget=budget),
                    gauge_reserve(active=True, finish=1400, budget=100),
                )
                if budget:
                    warp.assert_not_called()
                else:
                    warp.assert_called_once_with(700)
                self.run.govern.assert_not_called()
                self.assertEqual([entry.args[0] for entry in send.call_args_list],
                                 ["composed-gauge-fund", "composed-gauge-schedule"])

    def test_overdue_schedule_catches_up_before_accepting_gauge_reserve_funding(self):
        _, send = self.prepare_schedule(
            gauge_reserve(active=True, finish=500),
            gauge_reserve(active=True, finish=590),
            gauge_reserve(active=True, finish=700, budget=100),
            gauge_reserve(active=True, finish=700, budget=100),
        )
        self.assertEqual(send.call_args_list[:2],
                         [call(None, "checkpointGaugeSchedule(uint16)", 52, sender=self.run.liquidator)] * 2)
        self.assertEqual(send.call_args_list[2].args[0], "composed-gauge-fund")
        self.run.govern.assert_not_called()

    def test_second_reward_funding_round_compares_to_the_first_rounds_settled_balance(self):
        self.cycle.unfunded_baseline = [100, 200]
        self.run.scalar = Mock(side_effect=[60, 0, 70, 0, 12, 0, 18, 0])
        with (patch.object(self.cycle, "amount", side_effect=[150, 0, 260, 0, 12, 0, 18, 0]),
              patch.object(self.cycle, "send") as send):
            self.cycle.fund_global_rewards(record=False)
            self.assertEqual(self.cycle.unfunded_baseline, [0, 0])
            # A smaller second trading round creates fresh liabilities below the initial live baseline.
            self.cycle.fund_global_rewards()
            self.assertEqual(self.cycle.unfunded_baseline, [0, 0])
        self.assertEqual(send.call_args_list, [
            call(label, "settlePublicSwapRewards(address,uint256)", token, composed.MAX, sender=self.run.liquidator)
            for label, token in ((None, self.cycle.assets[0]), (None, self.cycle.assets[1]),
                                 ("composed-global-fund-currency0", self.cycle.assets[0]),
                                 ("composed-global-fund-currency1", self.cycle.assets[1]))
        ])

    def test_bob_collects_fees_and_restores_liquidity_via_the_same_posm(self):
        bob = self.run.bob
        self.run.deadline = Mock(return_value=250)
        self.run.call = Mock(side_effect=[[9, 8], [0, 0]])
        self.run.send = Mock()
        self.run.approve = Mock()
        self.cycle.position, self.cycle.posm_id = 17, 42
        self.cycle.pool = "0x" + "21" * 32
        leg = [address(8), self.cycle.posm_id, -1200, 1200, 100 * composed.UNIT]
        increased = [*leg[:4], 110 * composed.UNIT]
        cap = composed.UNIT
        self.run.scalar = Mock(return_value=cap)
        event_data = [
            [[int(bob, 16), 9, 8]],
            [[leg[4], increased[4], int(bob, 16), int(bob, 16), cap, cap - 10, cap, cap - 11]],
            [[increased[4], leg[4], 0, int(bob, 16), 0, 9, 0, 10]],
        ]
        with (
            patch.object(self.cycle, "view", side_effect=[leg, leg, [0] * 14, increased, leg]),
            patch.object(self.cycle, "balances", side_effect=[[cap - 10, cap - 11], [cap - 1, cap - 1]]),
            patch.object(self.cycle, "pay", return_value="collect-receipt") as pay,
            patch.object(self.cycle, "send", side_effect=["increase-receipt", "decrease-receipt"]) as send,
            patch.object(composed.accounting_outcomes, "reject") as reject,
            patch.object(composed.accounting_outcomes, "schedule_surplus_rounding", return_value=120),
            patch.object(composed.accounting_outcomes, "mined_timestamp", return_value=120),
            patch.object(composed, "data", side_effect=lambda signature, *args: (signature, *args)),
            patch.object(composed, "event_words", side_effect=event_data) as events,
        ):
            self.cycle.adjust_managed_liquidity()
        self.assertEqual(pay.call_args.args[:2], ("composed-lp-fees", bob))
        self.assertEqual(pay.call_args.args[3], (self.cycle.position, self.cycle.pool, 9, 8, 250))
        self.run.approve.assert_not_called()
        self.run.send.assert_not_called()
        reject.assert_called_once_with(self.run, "accounting-decrease-entire",
            (self.cycle.position, self.cycle.pool, (increased[4], 1, 1, 250)),
            (self.cycle.position, self.cycle.pool), self.cycle.managed_state, sender=bob)
        self.assertEqual(self.run.scalar.call_args_list, [
            *[call(token, "balanceOf(address)(uint256)", bob) for token in self.cycle.assets],
            *[call(token, "allowance(address,address)(uint256)", bob, self.run.diamond) for token in self.cycle.assets],
        ])
        self.assertEqual([entry.args[0] for entry in send.call_args_list],
                         ["composed-lp-increase", "composed-lp-decrease"])
        self.assertEqual([entry.kwargs["sender"] for entry in send.call_args_list], [bob, bob])
        indexed = [hex(self.cycle.position), self.cycle.pool, hex(self.cycle.posm_id)]
        self.assertEqual(events.call_args_list, [
            call("collect-receipt", self.run.diamond, composed.FEES_COLLECTED, indexed, 3),
            call("increase-receipt", self.run.diamond, composed.LP_CHANGED, indexed, 8),
            call("decrease-receipt", self.run.diamond, composed.LP_CHANGED, indexed, 8),
        ])

    def test_liquidity_receipt_rejects_wrong_gross_amounts_even_when_net_matches(self):
        bob = self.run.bob
        indexed = [hex(17), "0x" + "21" * 32, hex(42)]
        leg = [address(8), 42, -1200, 1200, 100]
        cases = (
            ("increase", 100, 110, bob, [-10, -11], (20, 20), [19, 9, 20, 9]),
            ("decrease", 110, 100, composed.ZERO, [9, 10], (0, 0), [1, 10, 0, 10]),
        )
        for action, previous, updated, payer, deltas, expected, gross in cases:
            with self.subTest(action=action):
                paid0, received0, paid1, received1 = gross
                self.assertEqual([received0 - paid0, received1 - paid1], deltas)
                receipt_words = [previous, updated, int(payer, 16), int(bob, 16), *gross]
                with (
                    patch.object(composed, "event_words", return_value=[receipt_words]),
                    self.assertRaisesRegex(ValueError, "incorrect gross payments or receipts"),
                ):
                    self.cycle.check_liquidity_change(
                        {}, indexed, leg, previous, updated, payer, deltas, expected,
                    )

    def test_fee_account_covers_funded_rewards_and_creator_revenue(self):
        account = "0x" + "21" * 32
        with (
            patch.object(self.cycle, "view", return_value=account) as view,
            patch.object(self.cycle, "amount", side_effect=[51, 30, 9, 62, 76, 42, 0, 90]) as amount,
        ):
            self.assertEqual(self.cycle.fee_custody_difference(), [12, 34])
        view.assert_called_once_with(composed.FEE_ACCOUNT)
        self.assertEqual([entry for entry in amount.call_args_list if entry.args[0] == composed.RESERVED],
                         [call(composed.RESERVED, account, token) for token in self.cycle.assets])
        with (
            patch.object(self.cycle, "view", return_value=account),
            patch.object(self.cycle, "amount", side_effect=[38, 30, 9, 62]),
            self.assertRaisesRegex(ValueError, "fee custody does not cover"),
        ):
            self.cycle.fee_custody_difference()

    def test_custody_reconciles_without_zeroing_background_balances(self):
        self.cycle.fee_baseline = [12, 34]
        self.cycle.gauge_baseline = (90, 83)
        self.cycle.protocol_reward_paid = 3
        retained = composed.GAUGE_FUNDING - self.cycle.protocol_reward_paid
        with (
            patch.object(self.cycle, "fee_custody_difference", return_value=[12, 34]),
            patch.object(self.cycle, "gauge_custody", side_effect=[
                (90 + retained, 83 + retained), (90 + retained, 83 + retained - 1),
            ]),
        ):
            self.cycle.reconcile_custody()
            with self.assertRaisesRegex(ValueError, "gauge custody did not reconcile"):
                self.cycle.reconcile_custody()

    def test_global_funding_drains_the_new_hook_in_both_currencies(self):
        self.cycle.unfunded_baseline = [100, 200]
        self.run.scalar = Mock(side_effect=[12, 0, 24, 0])
        with (
            patch.object(self.cycle, "amount", side_effect=[112, 0, 224, 0]),
            patch.object(self.cycle, "send") as send,
        ):
            self.cycle.fund_global_rewards()
        pending = "pendingStakerRewards(address)(uint256)"
        self.assertEqual(self.run.scalar.call_args_list,
                         [call(self.cycle.hook, pending, token) for token in self.cycle.assets for _ in range(2)])
        self.assertEqual(send.call_args_list, [
            call(f"composed-global-fund-currency{index}", "settlePublicSwapRewards(address,uint256)",
                 token, composed.MAX, sender=self.run.liquidator)
            for index, token in enumerate(self.cycle.assets)
        ])

    def test_legacy_funding_cannot_mask_a_pending_new_hook_balance(self):
        self.cycle.unfunded_baseline = [100, 200]
        self.run.scalar = Mock(side_effect=[12, 12])
        # The aggregate fell as legacy debt drained, while the V2 hook still owes its fees.
        with (
            patch.object(self.cycle, "amount", side_effect=[112, 12]),
            patch.object(self.cycle, "send"),
            self.assertRaisesRegex(ValueError, "General V2 hook staker fees remain unsettled"),
        ):
            self.cycle.fund_global_rewards()

    def test_finalize_reconciles_treasury_with_cast_decimal_revenue(self):
        self.cycle.pool, self.cycle.pol_id = "0x" + "21" * 32, 43
        self.cycle.pol_account = "0x" + "22" * 32
        self.cycle.creator_baseline = [0, 0]
        self.run.deadline = Mock(return_value=250)
        self.run.scalar = Mock(side_effect=lambda _target, signature, *_args:
                               ["0"] * 4 if signature == composed.REVENUE else "0")
        active, inactive = [None] * 7 + [True], [None] * 7 + [False]
        retired = [None, None, None, True, None, None, self.run.bob, None, None, None, "0"]

        for pending in ("0", "1"):
            with self.subTest(pending=pending):
                before_close = dict(polPosition=active, polCustody=[50, 70])
                before = dict(polPosition=inactive, polCustody=[53, 75], pendingPol=[0, 0],
                              hookRevenue=[["0", "0", pending, "0"], ["0"] * 4],
                              diamond=[200, 400], globalReserve=[200, 400], feeCustody=[100, 200], treasury=[40, 70])
                after = before | dict(polCustody=[0, 0], feeCustody=[153, 275], treasury=[93, 145])
                with (
                    patch.object(self.cycle, "finalization_state", side_effect=[before_close, before, after]),
                    patch.object(self.cycle, "reject_finalization") as reject_replay,
                    patch.object(self.cycle, "view", side_effect=[address(10), retired, inactive]),
                    patch.object(self.cycle, "amount", return_value=0),
                    patch.object(self.cycle, "balance", return_value=0),
                    patch.object(self.cycle, "pay"),
                    patch.object(self.cycle, "reconcile_gauge"),
                    patch.object(self.cycle, "reconcile_custody"),
                    patch.object(composed, "event_words", side_effect=[[[3, 5]], [[53, 75]]]),
                ):
                    self.run.state_view = address(11)
                    if pending == "0":
                        self.cycle.finish_pool()
                        reject_replay.assert_called_once_with("accounting-decommission-finalized", (self.cycle.pool,))
                    else:
                        with self.assertRaisesRegex(ValueError, "did not move all retained POL"):
                            self.cycle.finish_pool()
                        reject_replay.assert_not_called()

    def test_credit_requires_exact_wallet_delta_after_the_mined_claim(self):
        sender, receiver, token = self.run.liquidator, self.run.bob, self.run.weth
        args = ("0x" + "21" * 32, token, receiver, 12)
        signature = "claimCreatorRevenue(bytes32,address,address,uint256)"
        label = "composed-creator-claim-currency0"
        with patch.object(self.cycle, "send") as send:
            with patch.object(self.cycle, "balance", side_effect=[100, 112]):
                self.cycle.pay(label, sender, signature, args, receiver, [token], [12])
            send.assert_called_once_with(label, signature, *args, sender=sender)
            with patch.object(self.cycle, "balance", side_effect=[100, 111]):
                with self.assertRaisesRegex(ValueError, "payout did not match"):
                    self.cycle.pay(label, sender, signature, args, receiver, [token], [12])
