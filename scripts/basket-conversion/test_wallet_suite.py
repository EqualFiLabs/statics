"""Check isolation and the local execution boundary for wallet cases."""

from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, call

from wallet_cases.local import impersonated
from wallet_cases.suite import isolated, run_cases


class WalletIsolationTest(TestCase):
    def test_nested_snapshot_is_restored_when_case_raises(self):
        run = Mock()
        post_upgrade = {"number": "0x10", "hash": "0x10"}
        market = {"number": "0x20", "hash": "0x20"}
        run.rpc.side_effect = [post_upgrade, "0x1", market, "0x2", True, market, True, post_upgrade]

        with self.assertRaisesRegex(ValueError, "case failed"):
            with isolated(run):
                with isolated(run):
                    raise ValueError("case failed")

        self.assertEqual(run.rpc.call_args_list, [
            call("eth_getBlockByNumber", ["latest", False]),
            call("evm_snapshot", []),
            call("eth_getBlockByNumber", ["latest", False]),
            call("evm_snapshot", []),
            call("evm_revert", ["0x2"]),
            call("eth_getBlockByNumber", ["latest", False]),
            call("evm_revert", ["0x1"]),
            call("eth_getBlockByNumber", ["latest", False]),
        ])

    def test_rejects_revert_to_different_block(self):
        run = Mock()
        run.rpc.side_effect = [
            {"number": "0x10", "hash": "0x10"}, "0x1", True, {"number": "0x10", "hash": "0x11"},
        ]

        with self.assertRaisesRegex(RuntimeError, "failed to restore"):
            with isolated(run):
                pass

    def test_refuses_non_loopback_before_using_rpc(self):
        run = Mock(url="https://example.invalid")
        with self.assertRaisesRegex(ValueError, "loopback Anvil"):
            run_cases(run, Path("unused"))
        run.rpc.assert_not_called()


    def test_stops_impersonation_if_setting_up_another_actor_fails(self):
        run = Mock()
        run.rpc.side_effect = [None, RuntimeError("actor unavailable"), None]

        with self.assertRaisesRegex(RuntimeError, "actor unavailable"):
            with impersonated(run, ("first", "second")):
                self.fail("Should not enter a partially initialized actor scope")

        self.assertEqual(run.rpc.call_args_list, [
            call("anvil_impersonateAccount", ["first"]),
            call("anvil_impersonateAccount", ["second"]),
            call("anvil_stopImpersonatingAccount", ["first"]),
        ])
