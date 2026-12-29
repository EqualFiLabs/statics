"""Check replay acceptance criteria with synthetic results and pinned inventories."""
import json
from pathlib import Path
import re
import tempfile
import unittest

import replay


class Acceptance(unittest.TestCase):
    def test_requires_assertion_witness_sanity_and_totals(self):
        lines = [
            "Verified: sample-Assertions",
            "Verified: sample-Satisfy_positive",
            "Violated: sample-rule_not_vacuous",
            "RuleCheckResultsStats: numTotal = 1; numVerified = 1; numViolated = 0; numTimeout = 0; numError = 0",
        ]
        replay.check_cvl("\n".join(lines), ["sample"])
        for line in lines:
            with self.subTest(missing=line), self.assertRaises(RuntimeError):
                replay.check_cvl("\n".join(s for s in lines if s != line), ["sample"])

    def test_required_cvl_inventory_keeps_distinct_claim_rules(self):
        inventory = {}
        for label, (_, _, _, expected) in replay.CV.items():
            source = (replay.KIT / "cv" / f"{label}.spec").read_text()
            rules = re.findall(r"^rule (\w+)\(", source, re.M)
            self.assertEqual(len(rules), expected, label)
            self.assertEqual(len(set(rules)), expected, label)
            inventory[label] = set(rules)
        self.assertEqual(sum(map(len, inventory.values())), 22)
        self.assertEqual(inventory["ledger"], {"claimOnce", "dustSeparate", "fundingBook"})
        self.assertEqual(inventory["bounded"], {"claimOnce"})

    def test_rejects_incomplete_symbolic_runs(self):
        case = dict(name="check_sample(bool)", exitcode=0, num_models=0, num_bounded_loops=0, num_paths=[3, 2, 0])

        def check(*cases):
            tests = {".tooling/proof/Sample.t.sol:Sample": list(cases)}
            return replay.check_symbolic("Sample", dict(exitcode=0, test_results=tests), {case["name"]: 2})

        self.assertEqual(check(case), [case["name"]])
        for change in [dict(exitcode=1), dict(num_models=1), dict(num_bounded_loops=1),
                       dict(num_paths=[3, 0, 0]), dict(num_paths=[3, 1, 1])]:
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                check(case | change)
        with self.assertRaises(RuntimeError):
            check()
        with self.assertRaises(RuntimeError):
            check(case, case)
        with self.assertRaises(RuntimeError):
            check(case | {"name": "check_other(bool)"})

    def test_unrestricted_diagnostics_still_require_complete_execution(self):
        case = dict(name="check_amount(uint256)", exitcode=0, num_models=0, num_bounded_loops=0,
                    num_paths=[24, 4, 0])
        data = dict(exitcode=0, test_results={".tooling/proof/Sample.t.sol:Sample": [case]})
        replay.check_symbolic("Sample", data, {case["name"]}, diagnostic=True)
        with self.assertRaises(RuntimeError):
            replay.check_symbolic("Sample", data, {case["name"]: 2})
        for paths in ([1, 0, 0], [24, 4, 1]):
            case["num_paths"] = paths
            with self.assertRaises(RuntimeError):
                replay.check_symbolic("Sample", data, {case["name"]}, diagnostic=True)

    def test_rejects_skipped_or_missing_tests(self):
        log = "[PASS] example()\nRan 1 test suite: 1 tests passed, 0 failed, 0 skipped"
        replay.check_forge(log, 1)
        with self.assertRaises(RuntimeError):
            replay.check_forge(log.replace("0 skipped", "1 skipped"), 1)
        with self.assertRaises(RuntimeError):
            replay.check_forge(log, 2)

    def test_named_forge_coverage_rejects_wrong_suite_signature_or_count(self):
        suite = "test/Example.t.sol:Example"
        expected = {suite: {"test_one()", "testFuzz_two(uint256)"}}
        log = (
            f"Ran 2 tests for {suite}\n[PASS] test_one() (gas: 100)\n"
            "[PASS] testFuzz_two(uint256) (runs: 64, μ: 300, ~: 300)\n"
            "Ran 1 test suite: 2 tests passed, 0 failed, 0 skipped\n"
        )
        replay.check_forge_inventory(log, expected)
        replay.check_fuzz_runs(log, ["testFuzz_two(uint256)"], 64)
        for old, new in (
            (suite, "test/Other.t.sol:Other"),
            ("test_one()", "test_three()"),
            ("testFuzz_two(uint256)", "test_one()"),
            ("testFuzz_two(uint256)", "testFuzz_two(uint128)"),
            ("Ran 2 tests for", "Ran 1 test for"),
        ):
            with self.subTest(replacement=new), self.assertRaises(RuntimeError):
                replay.check_forge_inventory(log.replace(old, new), expected)
        with self.assertRaises(RuntimeError):
            replay.check_fuzz_runs(log.replace("runs: 64", "runs: 63"), ["testFuzz_two(uint256)"], 64)

    def test_rejects_missing_duplicate_or_partial_packed_case_counts(self):
        count = "  packed canonical vectors: 1024\n"
        log = "Logs:\n" + count + "  packed malformed vectors: 1520\n"
        replay.check_coverage(log, replay.PACKED_COVERAGE)
        for change in ("", count + count, count.replace("1024", "1023")):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                replay.check_coverage(log.replace(count, change), replay.PACKED_COVERAGE)

    def test_requires_exact_model_rules_proved_and_witnessed(self):
        rule = {"rule": "sample", "reach": "sat", "negated": "unsat"}
        with tempfile.TemporaryDirectory() as temporary:
            query = Path(temporary)
            report = query / "rules.json"
            witness = query / "sample.witness"
            (query / "sample.smt2").write_text("(check-sat)\n")
            witness.write_text("[a = 1]\n")
            report.write_text(json.dumps([rule]))
            self.assertEqual(replay.check_model(query, {"sample"}), [rule])

            for altered in ([rule, rule], [rule | {"rule": "wrong"}], [rule | {"reach": "unsat"}],
                            [rule | {"negated": "unknown"}], []):
                report.write_text(json.dumps(altered))
                with self.subTest(altered=altered), self.assertRaises(RuntimeError):
                    replay.check_model(query, {"sample"})

            report.write_text(json.dumps([rule]))
            witness.write_text(" \n")
            with self.assertRaises(RuntimeError):
                replay.check_model(query, {"sample"})
            witness.write_text("[a = 1]\n")
            (query / "unexpected.smt2").write_text("(check-sat)\n")
            with self.assertRaises(RuntimeError):
                replay.check_model(query, {"sample"})

    def test_abi_checks_nested_types_returns_and_legacy_overloads(self):
        expected = {"buy(bytes32,(bytes,address[])[])": ("uint256[]",)}
        actual = {
            "type": "function", "name": "buy",
            "inputs": [{"type": "bytes32"},
                       {"type": "tuple[]", "components": [{"type": "bytes"}, {"type": "address[]"}]}],
            "outputs": [{"type": "uint256[]"}],
        }
        replay.check_abi([actual], expected, "Sample")
        for wrong in (
            [],
            [actual, actual | {"inputs": [{"type": "uint256[]"}]}],
            [actual | {"outputs": [{"type": "uint256"}]}],
            [actual | {"inputs": [{"type": "bytes32"}]}],
        ):
            with self.subTest(wrong=wrong), self.assertRaises(RuntimeError):
                replay.check_abi(wrong, expected, "Sample")

    def test_required_compact_inventories(self):
        self.assertEqual({key: len(rules) for key, rules in replay.MODEL_RULES.items()},
                         {"history": 41, "encoding": 113, "masks": 7})
        self.assertEqual(sum(map(len, replay.SYMBOLIC.values())), 35)
        self.assertEqual(sum(map(len, replay.COMPACT_REGRESSIONS.values())), 46)
        self.assertEqual(sum(map(len, replay.COMPACT_FLOWS.values())), 6)
        self.assertEqual(sum(map(len, replay.COMPACT_WITNESSES.values())), 16)

    def test_requires_complete_named_sections_with_exact_coverage(self):
        for contract, prefix, sections, width in (
            ("MatrixFV", "test_pair", 64, 4),
            ("BilateralFV", "test_matrix", 16, 8),
        ):
            masks = [sum(1 << bit for bit in range(start, start + width))
                     for start in range(0, sections * width, width)]
            cases = [
                f"[PASS] {prefix}{index}() (gas: 100)\nLogs:\n"
                f"  matrix coverage: 0x{mask:064x}\n"
                for index, mask in enumerate(masks)
            ]
            fuzz = "[PASS] testFuzz_bilateralSettlement(uint256) (runs: 1024, μ: 300, ~: 300)\n"
            count = sections + (contract == "BilateralFV")
            header = f"Ran {count} tests for test/{contract}.t.sol:{contract}\n"
            log = header + "\n".join(reversed(cases))
            if contract == "BilateralFV":
                log += fuzz
            replay.check_forge_sections(log, contract)

            first = f"  matrix coverage: 0x{masks[0]:064x}\n"
            last = f"  matrix coverage: 0x{masks[-1]:064x}\n"
            other_suite = "\nRan 1 test for test/Other.t.sol:Other\n"
            changes = [
                ("missing section", cases[0], ""),
                ("skipped section", f"[PASS] {prefix}0()", f"[SKIP] {prefix}0()"),
                ("duplicate name", f"{prefix}0()", f"{prefix}1()"),
                ("unexpected signature", f"{prefix}0()", f"{prefix}0(uint256)"),
                ("missing coverage", first, ""),
                ("duplicate coverage", first, first + first),
                ("malformed coverage", first, "  matrix coverage: invalid\n"),
                ("duplicate partition", first, f"  matrix coverage: 0x{masks[1]:064x}\n"),
                ("shifted start", first, f"  matrix coverage: 0x{masks[0] << 1:064x}\n"),
                ("skipped indices", first, f"  matrix coverage: 0x{masks[0] & 0x55:064x}\n"),
                ("shortened end", last, f"  matrix coverage: 0x{masks[-1] >> 1 & masks[-1]:064x}\n"),
                ("section in another suite", cases[0], other_suite + cases[0]),
                ("wrong suite", header, other_suite),
                ("duplicate suite", header, header + header),
            ]
            for scenario, old, new in changes:
                with self.subTest(contract=contract, scenario=scenario):
                    self.assertIn(old, log)
                    with self.assertRaises(RuntimeError):
                        replay.check_forge_sections(log.replace(old, new, 1), contract)

    def test_rejects_missing_metadata(self):
        with self.assertRaises(RuntimeError):
            replay.record({}, "sample", "0x6001600000")


if __name__ == "__main__":
    unittest.main()
