import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

from unittest.mock import Mock, call, patch

import execution

spec = importlib.util.spec_from_file_location("conversion_release", Path(__file__).with_name("release.py"))
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)

FORK_BLOCK = 153_000_000
FORK_HASH = "0x" + "a" * 64
PIN = {"chainId": 4663, "number": hex(FORK_BLOCK), "hash": FORK_HASH}
POST_CUT = {"number": hex(FORK_BLOCK + 8), "hash": "0x" + "b" * 64}


class ConversionEvidenceGateTest(unittest.TestCase):
    def test_swapped_immutable_roles_are_rejected(self):
        frozen = {"immutableNames":{"1":"core","2":"hook"}}
        expected = {"core":"0x01","hook":"0x02"}
        actual = {"1":"0x"+"01".zfill(64),"2":"0x"+"02".zfill(64)}
        r.check_bindings(frozen,actual,expected)
        with self.assertRaisesRegex(ValueError,"immutable role"):
            r.check_bindings(frozen,{"1":actual["2"],"2":actual["1"]},expected)

    def test_liquidity_bounds_require_real_paths_and_explicit_zero_hops(self):
        fixture = dict(count=2, assets=["0x01","0x02"], quote="0x02", underlyingPools=["0x10"], routeLengths=[1,0], routeHops=1,
                       underlyingActiveLiquidity=[123], targetQuoteNotional=100_000_000,
                       secondaryActiveLiquidity=0, mode="buy")
        r.check_liquidity(fixture)
        fixture["underlyingActiveLiquidity"][0] = 0
        with self.assertRaisesRegex(ValueError,"underlying liquidity"):
            r.check_liquidity(fixture)
        fixture["underlyingActiveLiquidity"][0] = 123
        fixture["secondaryActiveLiquidity"] = 123
        with self.assertRaisesRegex(ValueError,"secondary liquidity"):
            r.check_liquidity(fixture)

    def test_four_hop_liquidity_requires_every_hop(self):
        fixture = dict(count=16, assets=["0x01"]*16, quote="0x02", routeLengths=[4]*16,
                       routeHops=4, underlyingPools=["0x10"]*64, underlyingActiveLiquidity=[str(10**24)]*64,
                       targetQuoteNotional=100_000_000, secondaryActiveLiquidity=0, mode="buy")
        r.check_liquidity(fixture)
        fixture["underlyingActiveLiquidity"][-1] = 0
        with self.assertRaisesRegex(ValueError, "underlying liquidity"):
            r.check_liquidity(fixture)
        fixture["underlyingActiveLiquidity"][-1] = 123
        fixture["routeLengths"][0] = 3
        with self.assertRaisesRegex(ValueError, "incomplete"):
            r.check_liquidity(fixture)

    def test_deep_matrix_cannot_be_replaced_by_single_hop_receipts(self):
        report = self.report()
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / "manifest.json").write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "route depth"):
                r.check_execution(directory, "candidate", directory, PIN, deep=True)
            report["routeHops"] = 4
            (directory / "manifest.json").write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "incomplete"):
                r.check_execution(directory, "candidate", directory, PIN, deep=True)

    def report(self):
        rows = []
        for count in (2, 3, 4, 7, 16):
            for mode in ("buy", "sell", "premium", "discount"):
                for path in (("hook", "zap") if mode in ("buy", "sell") else ("hook",)):
                    for idle in (0, 3600, 26 * 3600):
                        for repeat in (False, True):
                            rows.append(dict(case=f"{count}-{mode}-{path}-{idle}-{repeat}", count=count, mode=mode,
                                             path=path, idleSeconds=idle, repeat=repeat, routeHops=1, gasUsed=1_000_000))
        return dict(commit="candidate", fork=PIN.copy(), kind="local-anvil-receipts", routeHops=1,
                    results=rows, sourceSha256={}, evidenceSha256={})

    def check(self, report, directory):
        (directory / "manifest.json").write_text(json.dumps(report))
        return r.check_execution(directory, "candidate", directory, PIN)

    def test_fork_cannot_be_replaced_by_another_diamond_or_snapshot(self):
        original = json.loads((execution.ROOT / "test/fixtures/immutable-hooks-phase-one.json").read_text())
        fixture = dict(core=original["diamond"], owner=original["owner"], poolManager=execution.PM,
                       postCutBlockHash=POST_CUT["hash"], postCutBlock=int(POST_CUT["number"], 16),
                       hook="a", router="b", zap="c", facet="d")
        candidate = dict(diamond=fixture["core"], conversionHook="a", conversionRouter="b",
                         conversionZap="c", conversionFacet="d")
        execution.check_candidate(fixture, candidate, POST_CUT)
        for field in ("core", "owner", "poolManager", "hook", "router", "zap", "facet", "postCutBlockHash", "postCutBlock"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                execution.check_candidate(fixture | {field: "changed"}, candidate, POST_CUT)
        with patch.object(execution, "rpc") as rpc, self.assertRaises(ValueError):
            with execution.isolated_fork("https://example.invalid", PIN, fixture, POST_CUT["hash"]):
                self.fail("fork accepted a non-loopback endpoint")
        rpc.assert_not_called()

    def test_pin_is_verified_only_on_selected_local_anvil(self):
        endpoint = "http://127.0.0.1:18549"
        environment = {"STATICS_REHEARSAL_FORK_BLOCK": str(FORK_BLOCK), "STATICS_REHEARSAL_FORK_HASH": FORK_HASH}
        header = {"number": PIN["number"], "hash": FORK_HASH}
        with patch.object(execution.fork, "rpc", side_effect=[{}, hex(PIN["chainId"]), header]) as rpc:
            self.assertEqual(execution.fork.verify_pin(endpoint, environment), PIN)
        self.assertEqual(rpc.call_args_list, [call(endpoint, "anvil_nodeInfo", []), call(endpoint, "eth_chainId", []),
                                             call(endpoint, "eth_getBlockByNumber", [PIN["number"], False])])
        for wrong_header in (header | {"number": hex(FORK_BLOCK - 1)}, header | {"hash": POST_CUT["hash"]}, None):
            with patch.object(execution.fork, "rpc", side_effect=[{}, hex(PIN["chainId"]), wrong_header]):
                with self.assertRaisesRegex(ValueError, "header mismatch"):
                    execution.fork.verify_pin(endpoint, environment)
        with patch.object(execution.fork, "rpc", side_effect=[{}, "0x1"]), self.assertRaisesRegex(ValueError, "wrong chain"):
            execution.fork.verify_pin(endpoint, environment)
        with patch.object(execution.fork, "rpc") as rpc:
            with self.assertRaisesRegex(ValueError, "decimal fork block"):
                execution.fork.verify_pin(endpoint, environment | {"STATICS_REHEARSAL_FORK_BLOCK": hex(FORK_BLOCK)})
            with self.assertRaisesRegex(ValueError, "loopback Anvil"):
                execution.fork.verify_pin("https://example.invalid", environment)
            rpc.assert_not_called()

    def test_existing_code_is_never_replaced_by_fixture_state(self):
        account = {"balance": "0x0", "nonce": "0x1", "code": "0xdead"}
        with patch.object(execution, "batch", return_value=iter(["0xbeef"])) as rpc:
            with self.assertRaisesRegex(ValueError, "deployed contract"):
                execution.install("loopback", {"0x1": account})
        self.assertEqual(rpc.call_count, 1)
        with patch.object(execution, "batch", side_effect=[iter(["0xdead"]), iter([]), iter([])]) as rpc:
            execution.install("loopback", {"0x1": account})
        self.assertEqual(rpc.call_args.args[1], [])

    def test_strategy_suite_rejects_missing_or_skipped_cases(self):
        cases = {str(i): {"status": "Success"} for i in range(18)}
        report = {"suite": {"test_results": cases}}
        execution.fork.check_strategies(report)
        cases["0"]["status"] = "Skipped"
        with self.assertRaises(ValueError):
            execution.fork.check_strategies(report)
        del cases["0"]
        with self.assertRaises(ValueError):
            execution.fork.check_strategies(report)

    def test_only_post_cut_candidate_can_run_matrix_and_retry(self):
        run = Mock()
        run.url = "http://127.0.0.1:18549"
        run.fork_block, run.fork_hash = FORK_BLOCK, FORK_HASH
        run.rpc.return_value = POST_CUT
        with tempfile.TemporaryDirectory() as temporary, patch.object(r, "hook_salt", return_value="salt"):
            run.root = Path(temporary)
            first, second = run.root / "first", run.root / "second"
            first.mkdir()
            second.mkdir()
            with patch.object(r.base, "run_logged", side_effect=RuntimeError("interrupted")):
                with self.assertRaisesRegex(RuntimeError, "interrupted"):
                    r.run_matrix(run, first)
            with patch.object(r.base, "run_logged") as child:
                r.run_matrix(run, second)
            self.assertEqual(child.call_count, 4)
            self.assertEqual(run.verify_conversion_bindings.call_count, 4)
            for call in child.call_args_list:
                args, _, env = call.args
                self.assertEqual(env["STATICS_CONVERSION_POSTCUT_RPC"], run.url)
                self.assertEqual(env["STATICS_CONVERSION_POSTCUT_HASH"], run.rpc.return_value["hash"])
                self.assertEqual(env["STATICS_REHEARSAL_FORK_BLOCK"], str(FORK_BLOCK))
                self.assertEqual(env["STATICS_REHEARSAL_FORK_HASH"], FORK_HASH)
                self.assertEqual(env["STATICS_CONVERSION_CANDIDATE"], str(run.root / "candidate.json"))
                self.assertTrue(Path(args[-1]).is_relative_to(second))
            run.rpc.side_effect = [{"hash": "a"}, {"hash": "b"}]
            with patch.object(r.base, "run_logged"), self.assertRaisesRegex(ValueError, "restore"):
                r.run_matrix(run, first)

    def test_qualification_binds_every_report_to_one_candidate_and_runs_no_child(self):
        with (tempfile.TemporaryDirectory() as temporary,
              patch.object(r, "check_execution", side_effect=lambda *args, **kwargs: {}) as check_execution,
              patch.object(r, "check_wallet_roundtrips", return_value={"receipts": 12}) as check_wallet,
              patch.object(r.base, "run_logged", side_effect=AssertionError("qualification started a child"))):
            directory = Path(temporary)
            candidate = b"{}"
            (directory / "candidate.json").write_bytes(candidate)
            output = directory / "conversion"
            output.mkdir()
            strategy_file = output / "strategy.json"
            strategy = dict(commit="candidate", fork=PIN, postUpgradeBlock=POST_CUT,
                            candidateSha256=hashlib.sha256(candidate).hexdigest(),
                            results={"suite": {"test_results": {str(i): {"status": "Success"} for i in range(18)}}})
            strategy_file.write_text(json.dumps(strategy))
            rehearsal = dict(run=str(directory), forkBlock=FORK_BLOCK, forkBlockHash=FORK_HASH,
                             walletCases={"postUpgradeBlock": POST_CUT})
            result = r.qualify(directory, "candidate", rehearsal)
            self.assertEqual(result["forkBlock"], FORK_BLOCK)
            self.assertEqual(result["forkBlockHash"], FORK_HASH)
            self.assertEqual(result["postUpgradeBlock"], POST_CUT)
            self.assertEqual(check_execution.call_args_list, [call(output / "execution", "candidate", directory, PIN),
                             call(output / "deep-routes", "candidate", directory, PIN, deep=True)])
            check_wallet.assert_called_once_with(output / "wallet-roundtrips", "candidate", directory, PIN)
            for mismatch in ({"fork": PIN | {"hash": POST_CUT["hash"]}}, {"postUpgradeBlock": PIN}, {"candidateSha256": "wrong"}):
                strategy_file.write_text(json.dumps(strategy | mismatch))
                with self.assertRaisesRegex(ValueError, "strategy evidence candidate or fork mismatch"):
                    r.qualify(directory, "candidate", rehearsal)

    def test_missing_or_duplicate_execution_case_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            report = self.report()
            report["results"].pop()
            with self.assertRaisesRegex(ValueError, "incomplete"):
                self.check(report, directory)
            report = self.report()
            report["results"].append(report["results"][0])
            with self.assertRaisesRegex(ValueError, "duplicated"):
                self.check(report, directory)

    def test_wallet_round_trip_cannot_omit_the_established_profile(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            report = self.report()
            report.update(walletRoundTrips=True, routeHops=4,
                          sourceSha256={str(p.relative_to(r.ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                                        for p in (r.ROOT / "src").rglob("*.sol")},
                          results=[dict(case=f"wallet-fresh-{path}-{direction}")
                                   for path in ("hook", "zap") for direction in ("buy", "sell", "claim")])
            (directory / "manifest.json").write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "matrix is incomplete"):
                r.check_wallet_roundtrips(directory, "candidate", directory, PIN)
            report["fork"]["number"] = hex(FORK_BLOCK - 1)
            (directory / "manifest.json").write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "different candidate"):
                r.check_wallet_roundtrips(directory, "candidate", directory, PIN)

    def test_wrong_candidate_and_fork_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            report = self.report()
            report["commit"] = "old-head"
            with self.assertRaisesRegex(ValueError, "candidate or fork"):
                self.check(report, directory)
            report = self.report()
            report["fork"]["hash"] = "0x00"
            with self.assertRaisesRegex(ValueError, "candidate or fork"):
                self.check(report, directory)

    def test_missing_or_modified_source_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            report = self.report()
            with self.assertRaisesRegex(ValueError, "omits source"):
                self.check(report, directory)
            report["sourceSha256"]["src/facets/BasketConversionFacet.sol"] = "wrong-digest"
            with self.assertRaisesRegex(ValueError, "source changed"):
                self.check(report, directory)

    def test_missing_receipts_and_modified_evidence_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            report = self.report()
            report["sourceSha256"] = {str(p.relative_to(r.ROOT)):hashlib.sha256(p.read_bytes()).hexdigest()
                                     for p in (r.ROOT / "src").rglob("*.sol")}
            with self.assertRaisesRegex(ValueError, "omits required"):
                self.check(report, directory)
            (directory / "case.json").write_text("{}")
            report["evidenceSha256"]["case.json"] = "wrong-digest"
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                self.check(report, directory)


if __name__ == "__main__":
    unittest.main()
