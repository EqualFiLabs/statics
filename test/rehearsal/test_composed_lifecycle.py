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
        cycle = Mock(position=17, pool="0x" + "21" * 32, key=(*self.cycle.assets, 3000, 60, self.cycle.hook))
        owner = self.run.alice

        def lookup(signature, position):
            self.assertEqual((signature, position), (composed.OWNER, cycle.position))
            return owner

        def transfer(run, position, pool, key):
            nonlocal owner
            self.assertIs(run, self.run)
            self.assertEqual((position, pool, key), (cycle.position, cycle.pool, cycle.key))
            self.assertEqual(cycle.method_calls, [
                call.open(), call.accrue(), call.settle_pool_fees(), call.view(composed.OWNER, cycle.position),
            ])
            owner = self.run.bob

        cycle.view.side_effect = lookup
        handover = Mock(side_effect=transfer)
        with patch.object(composed, "ComposedLifecycle", return_value=cycle):
            composed.exercise(self.run, handover)
        handover.assert_called_once_with(self.run, cycle.position, cycle.pool, cycle.key)
        self.assertEqual(cycle.method_calls[-4:], [
            call.view(composed.OWNER, cycle.position), call.transfer_creator(), call.unwind_position(), call.finish_pool(),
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
        ):
            self.cycle.prepare_schedule()
        return warp, send

    def test_inactive_schedule_funds_the_reserve_and_activates(self):
        steps = Mock()
        steps.attach_mock(self.run.govern, "govern")
        with (
            patch.object(self.cycle, "amount", return_value=52),
            patch.object(self.cycle, "view", side_effect=[
                gauge_reserve(active=False), gauge_reserve(active=True, finish=700, budget=100),
            ]),
            patch.object(self.cycle, "send", steps.send),
        ):
            self.cycle.prepare_schedule()
        self.assertEqual(steps.mock_calls, [
            call.send("composed-gauge-fund", "fundGaugeReserve(uint256)", 100 * composed.UNIT),
            call.govern(None, "activateGaugeSchedule()"),
            call.send("composed-gauge-schedule", "checkpointGaugeSchedule(uint16)", 52, sender=self.run.liquidator),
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
