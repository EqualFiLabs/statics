"""Check lifecycle rejection data and boundary actions without an RPC."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from eth_abi import decode, encode

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"))
import coverage_configuration
import lifecycle_outcomes as policy
from phase_two_runtime import keccak


def signature_id(signature):
    return "0x" + keccak(signature.encode())[:4].hex()


class LifecycleOutcomeTests(unittest.TestCase):
    def test_wrapped_swap_records_the_exact_inner_guard_and_pool(self):
        run = Mock()
        hook, trader, router = ("0x" + byte * 20 for byte in ("11", "22", "33"))
        pool = bytes.fromhex("44" * 32)
        args = policy.public_swap_args((trader, router, 3000, 60, hook), True, -10**15)
        state = lambda: {"pool": pool.hex()}

        def encode_call(signature, *values):
            if signature == policy.WRAPPED_ERROR:
                types = ["address", "bytes4", "bytes", "bytes"]
                address, callback, inner, context = values
                values = (address, bytes.fromhex(callback[2:]), bytes.fromhex(inner[2:]), bytes.fromhex(context[2:]))
            elif signature == "SwapsQuarantined(bytes32)":
                types = ["bytes32"]
            else:
                return (signature, *values)
            return signature_id(signature) + encode(types, values).hex()

        with patch.object(policy, "data", side_effect=encode_call), patch.object(policy, "selector", signature_id):
            policy.reject(run, "policy-quarantine-swap-denied", args, (pool,), state,
                          target=router, sender=trader, hook=hook)
        position, kwargs = run.send.call_args
        self.assertEqual(position, ("policy-quarantine-swap-denied", router, (policy.PUBLIC_SWAP, *args)))
        self.assertEqual(kwargs["sender"], trader)
        self.assertIs(kwargs["rollback_state"], state)
        self.assertTrue(kwargs["exact_error"])
        wrapped = kwargs["error"]
        self.assertEqual(wrapped[:10], signature_id(policy.WRAPPED_ERROR))
        address, callback, inner, context = decode(["address", "bytes4", "bytes", "bytes"], bytes.fromhex(wrapped[10:]))
        self.assertEqual(address, hook)
        self.assertEqual("0x" + callback.hex(), signature_id(policy.BEFORE_SWAP))
        self.assertEqual("0x" + inner[:4].hex(), signature_id("SwapsQuarantined(bytes32)"))
        self.assertEqual(inner[4:], pool)
        self.assertEqual("0x" + context.hex(), signature_id("HookCallFailed()"))

    def test_fee_limits_restore_prior_configuration_after_exact_and_over_boundary(self):
        run = Mock(diamond="diamond")
        getters = {
            policy.SET_RATE: "defaultProtocolPoolFeeRate()((uint16,uint16))",
            policy.SET_TIP: "protocolPoolMaintenanceConfig()((uint16))",
            policy.SET_SHARE: "nonSwapStakerShareBps()(uint16)",
        }
        original = dict(zip(getters.values(), [(500, 500), (750,), 6001]))
        expected = dict(zip(getters, [(10_000, 10_000), (2000,), 10_000]))
        invalid = dict(zip(getters, [(10_000, 10_001), (2001,), 10_001]))
        current = original.copy()
        attempts = []

        def govern(label, signature, value, **kwargs):
            if kwargs:
                self.assertTrue(kwargs["exact_error"])
                self.assertEqual(value, invalid[signature])
                self.assertEqual(kwargs["rollback_state"](), {"setting": expected[signature]})
                attempts.append(label)
            else:
                current[getters[signature]] = value

        run.govern.side_effect = govern
        run.scalar.side_effect = lambda _, signature: current[signature]
        with patch.object(policy, "data", side_effect=lambda signature, *args: (signature, args)):
            coverage_configuration.fee_limits(run)
        self.assertEqual(current, original)
        self.assertEqual(attempts, [
            "policy-fee-rate-over-limit", "policy-maintenance-tip-over-limit", "policy-staker-share-over-limit",
        ])

    def test_retried_swap_must_debit_exact_input_and_credit_output(self):
        run = Mock(alice="trader")
        key = ("token0", "token1", 3000, 60, "hook")
        run.scalar.side_effect = [100, 200, 95, 200]
        with self.assertRaisesRegex(ValueError, "failed to trade both currencies"):
            policy.require_swap_resume(run, "policy-quarantine-swap-resumed", key, 5)
        run.swap.assert_called_once_with("policy-quarantine-swap-resumed", key, True, -5)
