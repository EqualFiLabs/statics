"""Exercise selector discovery, installer cases, and Safe dispatch offline."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch

HELPERS = Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"
sys.path.insert(0, str(HELPERS))

import coverage_configuration as configuration
from phase_two_runtime import Rehearsal


def address(number):
    return f"0x{number:040x}"


class SelectorConfigurationTest(unittest.TestCase):
    def test_installer_attempts_require_all_live_bindings_and_exact_errors(self):
        contracts = [address(number) for number in range(1, 10)]
        pool, general, manager, hook, router, posm, quoter, basket, factory = contracts
        run = Mock(pool_manager=pool, candidate=dict(generalHookV2=general, manager=manager,
                                                     basketHook=basket, basketTokenFactory=factory))
        bindings = ([pool, general, True], [manager, True], [hook, router, posm, quoter, True], [basket, factory])
        for installed in (False, True):
            permissioned = [*bindings[2][:-1], installed]
            with patch.object(configuration, "installed_bindings", return_value=(
                bindings[0], bindings[1], permissioned, bindings[3]
            )):
                if installed:
                    configuration.reject_installers(run)
                else:
                    with self.assertRaisesRegex(ValueError, "original installed state"):
                        configuration.reject_installers(run)
                    run.govern.assert_not_called()
        self.assertEqual(run.govern.call_args_list, [
            call(label, signature, *args, error=error, exact_error=True)
            for (label, signature, error), args in zip(
                configuration.INSTALLERS, (bindings[0][:-1], [manager], bindings[2][:-1], bindings[3]))
        ])

    def test_installer_drift_is_rejected_even_after_expected_revert(self):
        pool, general, manager, basket, factory = (address(number) for number in range(1, 6))
        run = Mock(pool_manager=pool, candidate=dict(generalHookV2=general, manager=manager,
                                                     basketHook=basket, basketTokenFactory=factory))
        bindings = ([pool, general, True], [manager, True], [general, pool, manager, factory, True], [basket, factory])
        changed = (*bindings[:3], [basket, manager])
        with patch.object(configuration, "installed_bindings", side_effect=[bindings, changed]):
            with self.assertRaisesRegex(ValueError, "changed after coverage-canonical"):
                configuration.reject_installers(run)


class SafeDispatchTest(unittest.TestCase):
    def test_alternate_safe_queries_and_executes_through_its_threshold_signers(self):
        run = object.__new__(Rehearsal)
        run.owner, run.executor = address(1), address(2)
        alternate, first, second, third = map(address, (10, 20, 30, 40))
        run.owners, run.threshold = [address(50)], 1
        run.candidate = {"batch": address(3)}
        run.scalar = Mock(side_effect=[[third, first, second], "2", "7", "0xdigest"])
        run.rpc = Mock(side_effect=[hex(10**18), "0x0", None])
        run.send = Mock()
        with patch("phase_two_runtime.data", side_effect=lambda signature, *args: (signature, args)):
            run.safe("alternate", [address(99)], ["0xabab"], safe_account=alternate)

        self.assertEqual(run.rpc.call_args_list, [
            call("eth_getBalance", [first, "latest"]),
            call("eth_getBalance", [second, "latest"]),
            call("anvil_setBalance", [second, hex(10**18)]),
        ])
        self.assertEqual([attempt.args[1] for attempt in run.send.call_args_list], [alternate] * 3)
        self.assertEqual([attempt.kwargs["sender"] for attempt in run.send.call_args_list],
                         [first, second, run.executor])
        self.assertTrue(all(attempt.args[0] == alternate for attempt in run.scalar.call_args_list))
        self.assertEqual(run.threshold, 1)
