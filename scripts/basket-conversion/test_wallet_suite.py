"""Check fork isolation and wallet evidence capture offline."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from wallet_cases import credit, local
from wallet_cases.local import ViewRecorder, impersonated, mined_evidence
from wallet_cases.model import WalletModel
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


    def test_credit_runner_creates_isolated_setup_and_case_directories(self):
        baseline = {"number": "0x10", "hash": "0x10"}
        opened = {"number": "0x20", "hash": "0x20"}
        closed = {"number": "0x21", "hash": "0x21"}
        steps = [baseline, "0x2", opened, None, None, closed, None, None, True, baseline, baseline]
        rpc = Mock(side_effect=["0x1237", *steps, *steps])
        with TemporaryDirectory() as temp:
            root = Path(temp)
            policy = root / "chain-gas-policy.json"
            policy.write_text('{"source": "test"}')
            output = root / "credit-cases"
            run = SimpleNamespace(url="http://127.0.0.1:1", rpc=rpc, diamond="0xabc",
                                  required={"upgrade-cut": True}, root=root)
            model = Mock(loans={}, seq=1, errors={}, effects={}, peaks={}, checks=1)
            fixture = {"holder": "first", "buyer": "second"}
            with (
                patch.object(credit, "SIZES", (1, 2)),
                patch.object(credit.execution, "read", return_value=0),
                patch.object(credit, "fixture_for", return_value=fixture) as prepare,
                patch.object(credit, "CreditScenarios", return_value=model) as scenarios,
            ):
                credit.run_cases(run, output)

            for index, size in enumerate((1, 2)):
                directory = output / f"credit-{size}"
                setup = directory / "setup"
                staged, recorded_size = prepare.call_args_list[index].args
                self.assertEqual(recorded_size, size)
                self.assertEqual(staged.root, setup)
                self.assertEqual(staged.required, {})
                self.assertEqual(scenarios.call_args_list[index].args[:3], (staged, fixture, directory))
                self.assertEqual((setup / policy.name).read_bytes(), policy.read_bytes())
                summary = json.loads((directory / "summary.json").read_text())
                self.assertEqual(summary["startBlock"], baseline)
                self.assertEqual(summary["openedBlock"], opened)
                self.assertEqual(summary["endBlock"], closed)
            self.assertEqual(run.required, {"upgrade-cut": True})
            self.assertEqual(model.lifecycle.call_args_list, [call(1), call(2)])
            self.assertEqual(rpc.call_args_list.count(call("evm_revert", ["0x2"])), 2)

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


class WalletCaptureTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "edges"
        self.root.mkdir()
        self.core = "0x" + "11" * 20
        self.token = "0x" + "22" * 20
        self.payload = "0x12345678"
        self.header = {"number": "0x15", "hash": "0x" + "33" * 32, "timestamp": "0x100", "transactions": []}
        self.result = "0x" + "00" * 31 + "01"

    def rows(self):
        return [json.loads(line) for line in (self.root / "observed-views.jsonl").read_text().splitlines()]

    def test_first_diamond_read_is_pinned_and_repeated_reads_are_unlogged(self):
        rpc = Mock(side_effect=[self.result, self.header, self.result, self.result])
        views = ViewRecorder(self.root, self.core, rpc)
        for target in (self.token, self.core, self.core):
            self.assertEqual(views.call(target, self.payload), self.result)
        self.assertEqual(rpc.call_args_list, [
            call("eth_call", [{"to": self.token, "data": self.payload}, "latest"]),
            call("eth_getBlockByNumber", ["latest", False]),
            call("eth_call", [{"to": self.core, "data": self.payload}, self.header["number"]]),
            call("eth_call", [{"to": self.core, "data": self.payload}, "latest"]),
        ])
        (row,) = self.rows()
        self.assertEqual(row["blockHash"], self.header["hash"])
        self.assertEqual(json.loads((self.root / row["blockFile"]).read_text()), self.header)

    def test_model_batch_pins_first_read_for_each_diamond_selector(self):
        rpc = Mock(return_value=self.header)
        model = WalletModel.__new__(WalletModel)
        model.url = "http://127.0.0.1:1"
        model.views = ViewRecorder(self.root, self.core, rpc)
        model.http = Mock()
        payloads = (self.payload, self.payload + "00" * 32, "0x11111111", self.payload)
        results = ["0x" + f"{i:064x}" for i in range(4)]
        model.http.post.return_value.json.return_value = [
            {"id": i, "result": results[i]} for i in reversed(range(4))
        ]
        targets = (self.core, self.core, self.core, self.token)
        data = dict(enumerate(zip(targets, payloads)))
        self.assertEqual(model.batch(data), {i: (i,) for i in range(4)})
        rpc.assert_called_once_with("eth_getBlockByNumber", ["latest", False])
        model.http.post.assert_called_once()
        params = [request["params"] for request in model.http.post.call_args.kwargs["json"]]
        self.assertEqual([tag for _, tag in params], [self.header["number"], "latest", self.header["number"], "latest"])
        self.assertEqual([row["result"] for row in self.rows()], [results[0], results[2]])

    def test_mined_evidence_keeps_raw_trace_and_uses_available_block(self):
        tx_hash = "0x" + "44" * 32
        identity = {"blockHash": self.header["hash"], "blockNumber": self.header["number"], "transactionIndex": "0x0"}
        transaction = {"hash": tx_hash, "to": self.core, **identity}
        receipt = {"transactionHash": tx_hash, "status": "0x1", **identity}
        trace = {"type": "CALL", "calls": [{"type": "DELEGATECALL"}]}
        rpc = Mock(side_effect=[transaction, trace])
        request = {"to": self.core, "data": self.payload}
        row = mined_evidence(rpc, tx_hash, request, receipt, block=self.header)
        self.assertEqual(rpc.call_args_list, [
            call("eth_getTransactionByHash", [tx_hash]),
            call("debug_traceTransaction", [tx_hash, {"tracer": "callTracer"}]),
        ])
        self.assertIs(row["transaction"], transaction)
        self.assertIs(row["receipt"], receipt)
        self.assertIs(row["trace"], trace)
        self.assertEqual(row["block"], self.header)

    def mined_transaction(self):
        return {"hash": "0x" + "44" * 32, "blockHash": self.header["hash"],
                "blockNumber": self.header["number"], "transactionIndex": "0x0", "to": self.core}

    def test_mined_evidence_retries_missing_and_pending_transaction_without_changing_rpc_fields(self):
        transaction = self.mined_transaction()
        pending = transaction | dict.fromkeys(("blockHash", "blockNumber", "transactionIndex"))
        receipt = {"transactionHash": transaction["hash"], **{key: transaction[key] for key in
                   ("blockHash", "blockNumber", "transactionIndex")}}
        trace = {"type": "CALL", "calls": [{"type": "DELEGATECALL"}]}
        rpc = Mock(side_effect=[None, pending, transaction, self.header, trace])
        with patch.object(local, "sleep") as sleep:
            row = mined_evidence(rpc, transaction["hash"], {}, receipt)
        self.assertEqual(rpc.call_args_list, [call("eth_getTransactionByHash", [transaction["hash"]])] * 3 + [
            call("eth_getBlockByHash", [receipt["blockHash"], False]),
            call("debug_traceTransaction", [transaction["hash"], {"tracer": "callTracer"}]),
        ])
        self.assertEqual(sleep.call_args_list, [call(0.05), call(0.05)])
        self.assertIs(row["transaction"], transaction)
        self.assertIs(row["receipt"], receipt)
        self.assertIs(row["trace"], trace)
        self.assertEqual({key: pending[key] for key in ("blockHash", "blockNumber", "transactionIndex")},
                         dict.fromkeys(("blockHash", "blockNumber", "transactionIndex")))

    def test_mined_evidence_rejects_permanently_missing_or_pending_transaction(self):
        transaction = self.mined_transaction()
        receipt = {"transactionHash": transaction["hash"], **{key: transaction[key] for key in
                   ("blockHash", "blockNumber", "transactionIndex")}}
        for response in (None, transaction | dict.fromkeys(("blockHash", "blockNumber", "transactionIndex"))):
            rpc = Mock(return_value=response)
            with self.subTest(response=response), patch.object(local, "sleep") as sleep:
                with self.assertRaisesRegex(ValueError, "mined identity"):
                    mined_evidence(rpc, transaction["hash"], {}, receipt, block=self.header)
            self.assertEqual(rpc.call_args_list,
                             [call("eth_getTransactionByHash", [transaction["hash"]])] * local.MINED_TRANSACTION_ATTEMPTS)
            self.assertEqual(sleep.call_count, local.MINED_TRANSACTION_ATTEMPTS - 1)

    def test_mined_evidence_rejects_wrong_mined_identity_without_retrying(self):
        transaction = self.mined_transaction()
        receipt = {"transactionHash": transaction["hash"], **{key: transaction[key] for key in
                   ("blockHash", "blockNumber", "transactionIndex")}}
        for key, value in (("hash", "0xwrong"), ("blockHash", "0xwrong"), ("blockNumber", "0x16"),
                           ("transactionIndex", "0x1"), ("blockNumber", None)):
            rpc = Mock(return_value=transaction | {key: value})
            with self.subTest(field=key, value=value), patch.object(local, "sleep") as sleep:
                with self.assertRaisesRegex(ValueError, "differs.*mined identity"):
                    mined_evidence(rpc, transaction["hash"], {}, receipt, block=self.header)
            rpc.assert_called_once_with("eth_getTransactionByHash", [transaction["hash"]])
            sleep.assert_not_called()

    def test_mined_evidence_rejects_unbound_block_before_capturing_trace(self):
        transaction = self.mined_transaction()
        receipt = {"transactionHash": transaction["hash"], **{key: transaction[key] for key in
                   ("blockHash", "blockNumber", "transactionIndex")}}
        for header in (None, self.header | {"hash": "0xwrong"}, self.header | {"number": "0x16"}):
            rpc = Mock(side_effect=[transaction, header])
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, "block differs"):
                mined_evidence(rpc, transaction["hash"], {}, receipt)
            self.assertEqual(rpc.call_args_list, [
                call("eth_getTransactionByHash", [transaction["hash"]]),
                call("eth_getBlockByHash", [receipt["blockHash"], False]),
            ])
