"""Check replay acceptance criteria with synthetic results and pinned inventories."""
import json
from pathlib import Path
import tempfile
import unittest

import replay


def passing_forge_log(suites):
    lines = []
    for suite, names in suites.items():
        lines.append(f"Ran {len(names)} tests for {suite}")
        lines.extend(f"[PASS] {name} (gas: 100)" for name in sorted(names))
    count = sum(map(len, suites.values()))
    lines.append(f"Ran {len(suites)} test suites: {count} tests passed, 0 failed, 0 skipped")
    return "\n".join(lines)


class Acceptance(unittest.TestCase):
    def test_requires_assertion_witness_sanity_and_totals(self):
        expected = {"sample": ("amount>0", "amount__0")}
        witness = "Verified: sample-Satisfy_amount__0_(test_spec_20_2)"
        lines = [
            "Verified: sample-Assertions",
            witness,
            "Violated: sample-rule_not_vacuous",
            "Duration 14, RuleCheckResultsStats: numTotal = 1; numVerified = 1; numViolated = 0; "
            "numTimeout = 0; numError = 0",
        ]
        report = "\n".join(lines)
        replay.check_cvl(report, "test", expected)
        replay.check_cvl(report.replace("_spec_20_2", "_spec_91_6"), "test", expected)
        for line in lines:
            with self.subTest(missing=line), self.assertRaises(RuntimeError):
                replay.check_cvl("\n".join(s for s in lines if s != line), "test", expected)
        for old, new in (
            ("sample-", "different-"),
            ("amount__0", "amount__1"),
            ("_(test_spec_20_2)", ""),
            ("(test_spec_20_2)", "(other_spec_20_2)"),
            (witness, witness + "\n" + witness),
            ("numError = 0", "numError = 01"),
            ("numTimeout = 0", "numTimeout = 1"),
        ):
            with self.subTest(replacement=new), self.assertRaises(RuntimeError):
                replay.check_cvl(report.replace(old, new), "test", expected)

    def test_cvl_source_rejects_equal_count_rule_or_witness_substitution(self):
        source = "rule sample(env e) {\n satisfy amount>0;\n}\n"
        expected = {"sample": ("amount>0", "amount__0")}
        replay.check_cvl_source(source, expected)
        for old, new in (
            ("sample", "different"),
            ("amount>0", "amount<0"),
            ("satisfy amount>0;", "// satisfy amount>0;"),
            ("satisfy amount>0;", "satisfy amount>0;\n satisfy amount>1;"),
        ):
            with self.subTest(replacement=new), self.assertRaises(RuntimeError):
                replay.check_cvl_source(source.replace(old, new), expected)

    def test_required_cvl_inventory_keeps_distinct_claim_rules(self):
        inventory = replay.CVL_WITNESSES
        self.assertEqual(set(inventory), set(replay.CV) | set(replay.EXTRA))
        for folder, options in (("cv", replay.CV), ("diagnostics", replay.EXTRA)):
            for label in options:
                source = (replay.KIT / folder / f"{label}.spec").read_text()
                replay.check_cvl_source(source, inventory[label])
        self.assertEqual(sum(len(inventory[label]) for label in replay.CV), 22)
        self.assertEqual(set(inventory["ledger"]), {"claimOnce", "dustSeparate", "fundingBook"})
        self.assertEqual(set(inventory["bounded"]), {"claimOnce"})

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
        for change in (log.replace("0 skipped", "1 skipped"), log.replace("0 skipped", "0 skipped (2 total tests)"),
                       log + "\n[FAIL] different()", log + "\n" + log.splitlines()[1], log.splitlines()[0]):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                replay.check_forge(change, 1)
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

    def test_legacy_inventories_reject_equal_count_test_substitution(self):
        for expected, name in (
            (replay.BASELINE_REGRESSIONS, replay.BASELINE_INVARIANT),
            (replay.WALLET_FLOWS, "testFuzz_history(uint256)"),
            (replay.WALLET_WITNESSES, "testReachabilityRecoveryLarge()"),
        ):
            log = passing_forge_log(expected)
            replay.check_forge_inventory(log, expected)
            self.assertIn(name, log)
            with self.subTest(replaced=name), self.assertRaises(RuntimeError):
                replay.check_forge_inventory(log.replace(name, "test_unrelated()"), expected)

    def test_invariant_campaign_requires_its_named_pass_and_exact_metrics(self):
        name = replay.BASELINE_INVARIANT
        log = f"[PASS] {name} (runs: 256, calls: 12800, reverts: 0)"
        replay.check_invariant_runs(log, name, 256, 12800, 0)
        for old, new in ((name, "invariantUnrelated()"), ("256", "255"), ("12800", "12799"), ("reverts: 0", "reverts: 1")):
            with self.subTest(replacement=new), self.assertRaises(RuntimeError):
                replay.check_invariant_runs(log.replace(old, new), name, 256, 12800, 0)

    def test_credit_transitions_require_each_symbolic_check_and_concrete_witness(self):
        expected = replay.SYMBOLIC["CreditBackingFV"]
        witness_suite, = replay.CREDIT_WITNESSES
        cases = [dict(name=name, exitcode=0, num_models=0, num_bounded_loops=0, num_paths=[count, count, 0])
                 for name, count in expected.items()]
        data = dict(exitcode=0, test_results={witness_suite: cases})
        replay.check_symbolic("CreditBackingFV", data, expected)
        for index, item in enumerate(cases):
            missing = cases[:index] + cases[index + 1:]
            with self.subTest(missing=item["name"]), self.assertRaises(RuntimeError):
                replay.check_symbolic("CreditBackingFV", data | {"test_results": {witness_suite: missing}}, expected)

        witness_log = passing_forge_log(replay.CREDIT_WITNESSES)
        replay.check_forge_inventory(witness_log, replay.CREDIT_WITNESSES)
        for witnesses in replay.CREDIT_TRANSITIONS.values():
            for witness in witnesses:
                line = f"[PASS] {witness} (gas: 100)"
                for replacement in ("", "[PASS] testUnrelated() (gas: 100)"):
                    with self.subTest(witness=witness, replacement=replacement), self.assertRaises(RuntimeError):
                        replay.check_forge_inventory(witness_log.replace(line, replacement), replay.CREDIT_WITNESSES)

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
            witness.unlink()
            with self.assertRaises(RuntimeError):
                replay.check_model(query, {"sample"})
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

    def test_required_inventories_keep_all_groups(self):
        self.assertEqual({key: len(rules) for key, rules in replay.MODEL_RULES.items()},
                         {"history": 41, "encoding": 113, "masks": 7, "credit": 28})
        self.assertLessEqual({"creditBackingRepayThenRecover", "creditBackingRecoverThenRepay"},
                             replay.MODEL_RULES["credit"])
        self.assertEqual(sum(map(len, replay.SYMBOLIC.values())), 38)
        self.assertEqual(sum(map(len, replay.BASELINE_REGRESSIONS.values())), 28)
        self.assertEqual(sum(map(len, replay.WALLET_FLOWS.values())), 20)
        self.assertEqual(sum(map(len, replay.WALLET_WITNESSES.values())), 45)
        self.assertEqual(sum(map(len, replay.CUSTODY_MATRIX.values())), 64)
        self.assertEqual(sum(map(len, replay.CREDIT_FLOWS.values())), 2)
        self.assertEqual(sum(map(len, replay.CREDIT_WITNESSES.values())), 5)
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
