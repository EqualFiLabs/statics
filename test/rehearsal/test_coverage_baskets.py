"""Exercise the conversion retry assertions without a chain connection."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"))

from coverage_baskets import (
    CREATION_FEE, PAUSE_LIQUIDITY, PAUSED_ACTIONS, SLOT, SUPPLY, create_conversion_after_pause, validate_execution_state,
)
from lifecycle_outcomes import CREATE_CONVERSION
from phase_two_runtime import Q96, data


class ConversionRetryTest(unittest.TestCase):
    def exercise(self, *, overcharge=0, wrong_registry=False):
        run = Mock(diamond="0x" + "11" * 20, owner="0x" + "22" * 20, state_view="0x" + "33" * 20)
        treasury, token, quote, constituent = ("0x" + part * 20 for part in ("44", "55", "66", "77"))
        pool = "0x" + "88" * 32
        market_read = data("basketConversionMarket(bytes32)", pool)
        missing_market = data("InvalidBasketMarket(bytes32)", pool)
        ledger = {run.owner: 10, treasury: 20, run.diamond: 0}
        config = {CREATION_FEE: 0, PAUSED_ACTIONS: 1, SUPPLY: 12, "treasury()(address)": treasury}
        registry = dict(error="execution reverted", output="0x00" if wrong_registry else missing_market)
        slot = [0, 0, 0, 0]
        attempted = []
        run.scalar.side_effect = lambda _, signature, *args: config[signature]

        def govern(_, signature, value):
            if signature == "setPoolCreationFee(uint256)":
                config[CREATION_FEE] = value
            elif signature == "pause(uint256)":
                config[PAUSED_ACTIONS] |= value
            elif signature == "unpause(uint256)":
                config[PAUSED_ACTIONS] &= ~value
            else:
                self.fail(f"unexpected operation {signature}")

        def rpc(method, params):
            if method == "eth_getBalance":
                return hex(ledger[params[0]])
            self.assertEqual(method, "debug_traceCall")
            self.assertEqual(params, [dict(to=run.diamond, data=market_read), "latest", {"tracer": "callTracer"}])
            return registry

        def state_view(address, signature, key):
            self.assertEqual((address, signature, key), (run.state_view, SLOT, pool))
            return tuple(slot)

        def safe(label, targets, payloads, *, values, case_target, case_data, **evidence):
            self.assertEqual(targets, [run.diamond])
            self.assertEqual((payloads, case_target, case_data), ([expected], run.diamond, expected))
            self.assertEqual(values, [1])
            attempted.append(label)
            if label == "lifecycle-conversion-create-paused":
                self.assertTrue(evidence["exact_error"])
                self.assertEqual(evidence["error"], data("ConversionCreationPaused()"))
                self.assertEqual(evidence["rollback_state"](), dict(pause=PAUSE_LIQUIDITY | 1, registry=missing_market,
                    fees=(1, 10, 20, 0), supply=12, backing=(2, 3), custody=(2, 3), slot=(0, 0, 0, 0)))
            else:
                self.assertEqual(config[PAUSED_ACTIONS], 1)
                ledger[run.owner] -= 1 + overcharge
                ledger[treasury] += 1 + overcharge
                slot[0] = Q96
            return {"status": "0x1"}

        run.govern.side_effect, run.rpc.side_effect = govern, rpc
        run.call.side_effect, run.safe.side_effect = state_view, safe
        expected = data(CREATE_CONVERSION, 2, quote, 1, 100)
        with patch("coverage_baskets.backing_state", return_value=((2, 3), (2, 3))):
            receipt = create_conversion_after_pause(run, 2, token, (quote, constituent), quote, pool, 100)
        self.assertEqual(receipt["status"], "0x1")
        self.assertEqual(attempted, ["lifecycle-conversion-create-paused", "conversion-market"])
        self.assertEqual((config[CREATION_FEE], config[PAUSED_ACTIONS]), (0, 1))

    def test_retries_same_calldata_and_restores_pause_and_fee_configuration(self):
        self.exercise()

    def test_rejects_collection_of_more_than_one_conversion_fee(self):
        with self.assertRaisesRegex(ValueError, "pay one fee"):
            self.exercise(overcharge=1)

    def test_rejects_an_unrelated_registry_read_failure(self):
        with self.assertRaisesRegex(ValueError, "unexpectedly registered"):
            self.exercise(wrong_registry=True)


class ConversionExecutionStateTest(unittest.TestCase):
    def test_read_requires_current_active_status_and_constituent_order(self):
        diamond = "0x" + "22" * 20
        assets = ["0x" + "aa" * 20, "0x" + "cc" * 20]
        run = Mock()
        run.call.return_value = (0, assets)
        validate_execution_state(run, diamond, 7, assets)
        run.call.assert_called_once_with(diamond, "basketExecutionState(uint256)(uint8,address[])", 7)

        for state in ((1, assets), (0, assets[::-1]), (0, assets[:1])):
            with self.subTest(state=state):
                run.call.return_value = state
                with self.assertRaisesRegex(ValueError, "conversion basket execution state drift"):
                    validate_execution_state(run, diamond, 7, assets)


if __name__ == "__main__":
    unittest.main()
