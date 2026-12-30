"""Offline checks for reconciliations used by the General V2 fee rehearsal."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

HELPERS = Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"
with patch.object(sys, "path", [str(HELPERS), *sys.path]):
    import fee_lifecycle as fees
    from phase_two_runtime import keccak


def address(number):
    return f"0x{number:040x}"


def log(emitter, signature, indices, words):
    return {
        "address": emitter,
        "topics": ["0x" + keccak(signature.encode()).hex(),
                   *[f"0x{int(index, 16):064x}" for index in indices]],
        "data": "0x" + "".join(f"{word:064x}" for word in words),
    }


class FeeLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.run = SimpleNamespace(alice=address(1), liquidator=address(2), diamond=address(3),
                                   legacy_hook=address(4), scalar=Mock(), govern=Mock(), call=Mock(), swap=Mock(),
                                   reward_source_state=Mock())
        self.cycle = Mock(run=self.run, assets=[address(5), address(6)], hook=address(7), pool="0x" + "bb" * 32)
        self.cycle.key = (*self.cycle.assets, 3000, 60, self.cycle.hook)

    def run_swap(self, direction, *, wrong_event=None, wrong_wallet=False, wrong_book=False, wrong_claim=None):
        before = (100, 200, 300, 400, 500, 600, 2100, 2100)
        currencies = self.cycle.assets
        restricted = currencies[1]
        rates, shares = (1000, 2000), (3000, 4000)
        input_fee = 10**14
        output_realized = fees.TRADE - 11
        output_fee = 2 * 10**14  # Ceiling applies to the fractional output fee.
        records, after = [], []
        end_wallet = [10**19, 10**19]
        for index, token in enumerate(currencies):
            specified = direction == (index == 0)
            realized, charged = (fees.TRADE, input_fee) if specified else (output_realized, output_fee)
            pol = charged * 3 // 10
            staker = 0 if token == restricted else charged * 4 // 10
            creator = charged // 20
            treasury = charged - pol - staker - creator
            end_wallet[index] += -fees.TRADE if specified else realized - charged
            words = [realized, charged, pol, 0, staker, creator, treasury]
            if wrong_event == "rate":
                words[1] -= 1
            if wrong_event == "allocation":
                words[4] += 1
                words[6] -= 1
            event = log(self.cycle.hook, fees.FEE_ACCRUED, [self.cycle.pool, token, hex(int(specified))], words)
            records.append(event)
            if wrong_event == "duplicate":
                records.append(event)
            if wrong_event == "wrong-leg":
                records.append(log(self.cycle.hook, fees.FEE_ACCRUED,
                                   [self.cycle.pool, token, hex(int(not specified))], words))
            deltas = (pol, staker, staker, staker if not wrong_book else staker + 1, creator, treasury,
                      charged - int(wrong_claim == "liability"), charged - int(wrong_claim == "inventory"))
            after.append(tuple(prior + delta for prior, delta in zip(before, deltas)))
        if wrong_wallet:
            end_wallet[0] += 1
        self.run.swap.return_value = {"logs": records}
        self.cycle.balances.side_effect = [[10**19, 10**19], end_wallet]
        states = [before, before, *after]
        self.run.reward_source_state.side_effect = [
            dict(pending=state[1], liability=state[6], claims=state[7]) for state in states
        ]
        self.run.scalar.side_effect = [value for state in states for value in ((0, 0, state[4], state[5]), state[0])]
        self.cycle.amount.side_effect = [value for state in states for value in state[2:4]]
        fees.swap_and_check(self.cycle, "fees-test", direction, rates, shares, restricted=restricted)
        self.run.swap.assert_called_with("fees-test", self.cycle.key, direction, -fees.TRADE)

    def test_bilateral_receipts_check_fee_rates_rounding_allocation_and_books(self):
        for direction in (True, False):
            with self.subTest(direction=direction):
                self.run_swap(direction)

    def test_rejects_wrong_or_duplicated_swap_evidence(self):
        for changes, failure in (
            ({"wrong_event": "rate"}, "fee rate or realized trader settlement"),
            ({"wrong_event": "allocation"}, "fee allocation mismatch"),
            ({"wrong_event": "duplicate"}, "one fee event"),
            ({"wrong_event": "wrong-leg"}, "one fee event"),
            ({"wrong_wallet": True}, "fee rate or realized trader settlement"),
            ({"wrong_book": True}, "fee credits or global reward books"),
        ):
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(ValueError, failure):
                    self.run_swap(True, **changes)

    def test_rejects_claim_inventory_or_liability_that_does_not_match_fee(self):
        for wrong_claim in ("liability", "inventory"):
            with self.subTest(wrong_claim=wrong_claim):
                with self.assertRaisesRegex(ValueError, "hook claim liability or PoolManager inventory"):
                    self.run_swap(True, wrong_claim=wrong_claim)

    def test_late_stake_spends_only_its_own_allowance(self):
        self.run.bob = address(8)
        self.run.statics = self.cycle.assets[0]
        self.run.send, self.run.approve = Mock(), Mock()
        cap = fees.LIQUIDITY_INPUT_CAP
        self.cycle.amount.side_effect = [22, 900, 3, 4, 900 + fees.LATE_STAKE, 900, 3, 4]
        self.cycle.balance.side_effect = [5 * cap, 2 * cap, 5 * cap - fees.LATE_STAKE, 5 * cap, 2 * cap]
        self.cycle.view.side_effect = [self.run.bob, True, [0, 0], True, []]
        self.cycle.global_rewards.return_value = [12, 18]
        self.run.scalar.side_effect = [cap, cap]
        with patch.object(fees, "data", side_effect=lambda signature, *args: (signature, *args)):
            fees.check_late_staker(self.cycle)
        self.run.approve.assert_called_once_with(self.run.statics, self.run.diamond,
                                                 sender=self.run.bob, amount=cap + fees.LATE_STAKE)
        self.assertEqual(self.run.scalar.call_args_list,
                         [call(self.run.statics, fees.ERC20_ALLOWANCE, self.run.bob, self.run.diamond)] * 2)

    def run_settlement(self, original_rate, *, wrong_tip=False, wrong_unfunded=False):
        token = self.cycle.assets[0]
        creator, treasury = (12_000, 30_000)
        gross = creator + treasury
        tip = treasury * (original_rate or 100) // 10_000
        receipt = {"logs": [log(self.run.diamond, fees.FEE_SETTLED,
                                [self.cycle.pool, token, self.run.liquidator], [gross, tip])]}
        self.run.scalar.side_effect = [("0", "0", str(creator), str(treasury)), ("0", "0", "0", "0")]
        self.cycle.view.side_effect = [(original_rate,), "0x" + "aa" * 32, (original_rate,)]
        self.cycle.amount.side_effect = [
            101, 501, 1101, 101 + treasury - tip, 1101 + gross - tip, 501 + int(wrong_unfunded),
        ]
        self.cycle.creator_credit.side_effect = [99, 99 + creator]
        self.cycle.balance.side_effect = [89, 89 + tip + int(wrong_tip)]
        self.cycle.send.return_value = receipt
        self.assertIs(fees.settle_revenue(self.cycle, "fees-test", token), receipt)
        self.cycle.send.assert_called_once_with("fees-test", "settleProtocolPoolRevenue(bytes32,address)",
                                                self.cycle.pool, token, sender=self.run.liquidator)

    def test_settlement_reconciles_treasury_funded_tip_and_preserves_unfunded_rewards(self):
        self.run_settlement(450)
        self.run.govern.assert_not_called()

    def test_tip_is_enabled_temporarily_when_live_rate_is_zero(self):
        self.run_settlement(0)
        self.assertEqual(self.run.govern.call_args_list,
                         [call(None, fees.SET_MAINTENANCE, (100,)), call(None, fees.SET_MAINTENANCE, (0,))])

    def test_rejects_wrong_tip_transfer_or_early_reward_funding(self):
        for changes in ({"wrong_tip": True}, {"wrong_unfunded": True}):
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(ValueError, "did not reconcile gross public revenue"):
                    self.run_settlement(450, **changes)


if __name__ == "__main__":
    unittest.main()
