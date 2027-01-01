"""Check replay acceptance criteria with synthetic results and pinned inventories."""
import asyncio
import copy
import json
import os
import shlex
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import replay
import solver_portfolio


def passing_forge_log(suites):
    lines = []
    for suite, names in suites.items():
        lines.append(f"Ran {len(names)} tests for {suite}")
        lines.extend(f"[PASS] {name} (gas: 100)" for name in sorted(names))
    count = sum(map(len, suites.values()))
    lines.append(f"Ran {len(suites)} test suites: {count} tests passed, 0 failed, 0 skipped")
    return "\n".join(lines)


def write_model_results(query, rules, *, independent_reach=False):
    query.mkdir(parents=True, exist_ok=True)
    (query / "rules.json").write_text(json.dumps(rules))
    reach = query / "reach"
    if independent_reach:
        reach.mkdir()
    for rule in rules:
        name = rule["rule"]
        (query / f"{name}.smt2").write_text("(check-sat)\n")
        (query / f"{name}.witness").write_text("[amount = 1]\n")
        if independent_reach:
            (reach / f"{name}.smt2").write_text(f"; reach {name}\n(check-sat)\n")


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
        self.assertEqual(sum(len(inventory[label]) for label in replay.CV), 29)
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
        witness_suite = ".tooling/proof/CreditBackingFV.t.sol:CreditBackingFV"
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

    def test_transition_counts_require_distinct_named_witnesses(self):
        transitions = replay.REWARD_TRANSITIONS | replay.SETTLEMENT_TRANSITIONS
        expected = replay.REWARD_SYMBOLIC | replay.SETTLEMENT_SYMBOLIC
        replay.check_reward_transition_witnesses(transitions, expected)
        for contract, checks in transitions.items():
            name, sibling = list(checks)[:2]
            other_checks = {key: names for key, names in checks.items() if key != name}
            substituted = (checks[name] - {next(iter(checks[name]))}) | {next(iter(checks[sibling]))}
            for altered in (
                other_checks,
                other_checks | {"check_Unrelated(bool)": checks[name]},
                checks | {name: set()},
                checks | {name: substituted},
            ):
                with self.subTest(contract=contract, checks=altered), self.assertRaises(RuntimeError):
                    replay.check_reward_transition_witnesses(transitions | {contract: altered}, expected)

    def test_symbolic_results_require_exact_successful_paths(self):
        retained = {contract: expected for contract, expected in replay.SYMBOLIC.items()
                    if contract != "ProductionAccountingFV"}
        self.assertEqual(sum(map(len, retained.values())), 62)
        for contract, expected in retained.items():
            suite = f".tooling/proof/{contract}.t.sol:{contract}"
            cases = [dict(name=name, exitcode=0, num_models=0, num_bounded_loops=0, num_paths=[count, count, 0])
                     for name, count in expected.items()]

            def check(rows):
                return replay.check_symbolic(contract, dict(exitcode=0, test_results={suite: rows}), expected)

            self.assertEqual(set(check(cases)), set(expected))
            for index, row in enumerate(cases):
                others = cases[:index] + cases[index + 1:]
                count = expected[row["name"]]
                for altered in (
                    others,
                    others + [row | {"name": "check_Unrelated(bool)"}],
                    others + [row | {"num_paths": [count, count - 1, 0]}],
                    others + [row | {"num_paths": [count + 1, count + 1, 0]}],
                    others + [row | {"num_paths": [count, count, 1]}],
                    others + [row | {"num_paths": [count, str(count), 0]}],
                    others + [row | {"num_paths": [count, count]}],
                ):
                    with self.subTest(contract=contract, signature=row["name"], rows=altered):
                        with self.assertRaises(RuntimeError):
                            check(altered)

    def accounting_symbolic_report(self, expected=None, successful=1):
        expected = replay.PRODUCTION_SYMBOLIC["ProductionAccountingFV"] if expected is None else expected
        suite = ".tooling/proof/ProductionAccountingFV.t.sol:ProductionAccountingFV"
        rows = [dict(name=name, exitcode=0, num_models=0, num_bounded_loops=0,
                     num_paths=[successful + 10, successful, 0]) for name in expected]
        return dict(exitcode=0, test_results={suite: rows})

    def test_accounting_paths_accept_complete_varying_solver_censuses(self):
        contract = "ProductionAccountingFV"
        expected = replay.PRODUCTION_SYMBOLIC[contract]
        for successful in (1, 2, 68, 70, 86):
            report = self.accounting_symbolic_report(successful=successful)
            with self.subTest(successful=successful):
                self.assertEqual(set(replay.check_symbolic(contract, report, expected)), set(expected))

    def test_accounting_paths_still_reject_incomplete_or_malformed_execution(self):
        contract = "ProductionAccountingFV"
        expected = replay.PRODUCTION_SYMBOLIC[contract]
        suite = f".tooling/proof/{contract}.t.sol:{contract}"
        accepted = self.accounting_symbolic_report(successful=70)
        changes = (
            {"exitcode": 1}, {"exitcode": False}, {"num_models": 1}, {"num_models": False},
            {"num_bounded_loops": 1}, {"num_bounded_loops": False},
            {"num_paths": [80, 0, 0]}, {"num_paths": [80, -1, 0]}, {"num_paths": [80, 70, 1]},
            {"num_paths": [69, 70, 0]}, {"num_paths": [80, "70", 0]},
            {"num_paths": [80, 70.0, 0]}, {"num_paths": [80, True, 0]},
            {"num_paths": [80.0, 70, 0]}, {"num_paths": [80, 70, False]},
            {"num_paths": [80, 70]},
        )
        for index, row in enumerate(accepted["test_results"][suite]):
            for change in changes:
                report = copy.deepcopy(accepted)
                report["test_results"][suite][index].update(change)
                with self.subTest(name=row["name"], change=change), self.assertRaises(RuntimeError):
                    replay.check_symbolic(contract, report, expected)
            for mode in ("missing", "duplicate", "replacement"):
                report = copy.deepcopy(accepted)
                rows = report["test_results"][suite]
                if mode == "missing":
                    rows.pop(index)
                elif mode == "duplicate":
                    rows.append(dict(rows[index]))
                else:
                    rows[index]["name"] = "check_Unrelated(uint16,uint16)"
                with self.subTest(name=row["name"], mode=mode), self.assertRaises(RuntimeError):
                    replay.check_symbolic(contract, report, expected)
        for status in (1, False, "unknown"):
            with self.subTest(status=status), self.assertRaises(RuntimeError):
                replay.check_symbolic(contract, accepted | {"exitcode": status}, expected)

    def test_accounting_minimum_policy_cannot_drift_with_inventories_and_results(self):
        accepted = replay.ACCOUNTING_MIN_PATHS
        changes = [dict(), accepted | {"check_Unrelated(uint16,uint16)": 1}]
        for name in accepted:
            changes.append({key: value for key, value in accepted.items() if key != name})
            changes.extend(accepted | {name: value} for value in (0, 2, False, True, 1.0, "1"))
        for changed in changes:
            production = copy.deepcopy(replay.PRODUCTION_SYMBOLIC)
            production["ProductionAccountingFV"] = changed
            symbolic = copy.deepcopy(replay.SYMBOLIC)
            symbolic["ProductionAccountingFV"] = changed
            with patch.object(replay, "ACCOUNTING_MIN_PATHS", changed), patch.object(
                    replay, "PRODUCTION_SYMBOLIC", production), patch.object(replay, "SYMBOLIC", symbolic):
                report = self.accounting_symbolic_report(changed, successful=86)
                result = self.refinement_results()
                with self.subTest(policy=changed, gate="symbolic"), self.assertRaises(RuntimeError):
                    replay.check_symbolic("ProductionAccountingFV", report, changed)
                with self.subTest(policy=changed, gate="full"), self.assertRaises(RuntimeError):
                    replay.check_production_refinements(result)

    def test_flow_and_witness_results_reject_missing_or_replaced_cases(self):
        for inventory in (replay.REWARD_FLOWS, replay.REWARD_WITNESSES,
                          replay.SETTLEMENT_FLOWS, replay.SETTLEMENT_WITNESSES):
            log = passing_forge_log(inventory)
            replay.check_forge_inventory(log, inventory)
            for suite, names in inventory.items():
                wrong_path = f"other/{suite}"
                with self.subTest(suite=suite), self.assertRaises(RuntimeError):
                    replay.check_forge_inventory(log.replace(suite, wrong_path, 1), inventory)
                for name in names:
                    line = f"[PASS] {name} (gas: 100)"
                    for replacement in (
                        "", "[PASS] test_Unrelated() (gas: 100)", f"[PASS] {name[:-1]}uint256) (gas: 100)",
                    ):
                        with self.subTest(name=name, replacement=replacement), self.assertRaises(RuntimeError):
                            replay.check_forge_inventory(log.replace(line, replacement), inventory)

    def test_models_require_the_named_rules_and_witness_files(self):
        for family in sorted(replay.REACH_QUERY_MODELS):
            expected = replay.MODEL_RULES[family]
            rules = [dict(rule=name, reach="sat", negated="unsat") for name in sorted(expected)]
            with tempfile.TemporaryDirectory() as temporary:
                query = Path(temporary)
                report = query / "rules.json"
                write_model_results(query, rules, independent_reach=True)

                def check():
                    return replay.check_model(query, expected, independent_reach=True)

                self.assertEqual(check(), rules)
                for altered in (
                    rules[1:],
                    rules[1:] + [rules[0] | {"rule": "unrelated"}],
                    rules[1:] + [rules[0] | {"reach": "unknown"}],
                    rules[1:] + [rules[0] | {"reach": "unsat", "negated": "sat"}],
                    rules[1:] + [{"rule": rules[0]["rule"]}],
                ):
                    report.write_text(json.dumps(altered))
                    with self.subTest(family=family, altered=altered[-1]), self.assertRaises(RuntimeError):
                        check()

                report.write_text(json.dumps(rules))
                witness = query / f"{rules[0]['rule']}.witness"
                substitute = witness.rename(query / "unrelated.witness")
                with self.assertRaises(RuntimeError):
                    check()
                substitute.rename(witness)
                for malformed in ("sat", "[]", "[ \n ]"):
                    witness.write_text(malformed)
                    with self.subTest(family=family, witness=malformed), self.assertRaises(RuntimeError):
                        check()
                witness.write_text("[amount = 1]\n")

                first, second = (query / "reach" / f"{rule['rule']}.smt2" for rule in rules[:2])
                original, other = first.read_text(), second.read_text()
                first.unlink()
                with self.assertRaises(RuntimeError):
                    check()
                first.write_text(other)
                second.write_text(original)
                with self.assertRaises(RuntimeError):
                    check()
                wrong_path = first.rename(first.parent / "unrelated.smt2")
                with self.assertRaises(RuntimeError):
                    check()
                wrong_path.rename(first)
                first.write_text(original)
                second.write_text(other)
                self.assertEqual(check(), rules)

    def test_models_require_independent_cvc5_sat_and_unsat_results(self):
        rule = dict(rule="sample", reach="sat", negated="unsat")
        answers = (
            ("unsat", "sat"),
            ("unsat", "unsat"),
            ("unsat", "unknown"),
            ("unsat", "sat\nunknown"),
            ("sat", "sat"),
            ("unknown", "sat"),
        )
        for family in sorted(replay.REACH_QUERY_MODELS):
            for primary, reach in answers:
                with self.subTest(family=family, primary=primary, reach=reach), tempfile.TemporaryDirectory() as temporary:
                    calls = []

                    def tool(directory, label, arguments, env, timeout=600):
                        if label == "z3":
                            self.assertEqual(arguments[-1].name, f"{family}.py")
                            write_model_results(Path(env["RESULT_DIR"]), [rule], independent_reach=True)
                            return ""
                        self.assertEqual(arguments[:3], ["cvc5", "--lang", "smt2"])
                        calls.append(arguments[-1].relative_to(directory).as_posix())
                        return reach if label.startswith("reach-") else primary

                    with patch.object(replay, "MODEL_RULES", {family: {"sample"}}), patch.object(replay, "run", tool):
                        if primary == "unsat" and reach == "sat":
                            self.assertEqual(replay.model(Path(temporary), {}), {family: [rule]})
                        else:
                            with self.assertRaises(RuntimeError):
                                replay.model(Path(temporary), {})
                    expected = ["queries/sample.smt2"]
                    if primary == "unsat":
                        expected.append("queries/reach/sample.smt2")
                    self.assertEqual(calls, expected)

    def test_cross_basket_gate_requires_both_flow_orders_and_rollback_transition(self):
        flow_suite = "test/liquidity/IsolationFlowFV.t.sol:IsolationFlowFV"
        flow_orders = {"test_RepayThenRecoverAcrossBaskets()", "test_RecoverThenRepayAcrossBaskets()"}
        self.assertEqual(replay.REWARD_FLOWS[flow_suite], flow_orders)
        flows = passing_forge_log(replay.REWARD_FLOWS)
        line = "[PASS] test_RepayThenRecoverAcrossBaskets() (gas: 100)"
        for replacement in ("", "[PASS] test_RepayThenRecoverOnlyOneBasket() (gas: 100)"):
            with self.subTest(flow=replacement), self.assertRaises(RuntimeError):
                replay.check_forge_inventory(flows.replace(line, replacement), replay.REWARD_FLOWS)

        proof_suite = ".tooling/proof/IsolationFV.t.sol:IsolationFV"
        counts = {"check_CloseAndExitOrder(bool)": 2, "check_LateRedemptionRollback()": 1}
        self.assertEqual(replay.SYMBOLIC["IsolationFV"], counts)
        rows = [dict(name=name, exitcode=0, num_models=0, num_bounded_loops=0, num_paths=[count, count, 0])
                for name, count in counts.items()]
        for replacement in ([], [rows[1] | {"name": "check_RedemptionWithoutRollback()"}]):
            report = dict(exitcode=0, test_results={proof_suite: rows[:1] + replacement})
            with self.subTest(rollback=replacement), self.assertRaises(RuntimeError):
                replay.check_symbolic("IsolationFV", report, replay.SYMBOLIC["IsolationFV"])

    def test_optional_diagnostics_stay_outside_required_symbolic_inventory(self):
        optional = 0
        for contracts in replay.DIAGNOSTIC_SYMBOLIC.values():
            for contract, names in contracts.items():
                self.assertTrue(names.isdisjoint(replay.SYMBOLIC[contract]))
                optional += len(names)
        self.assertEqual(optional + sum(len(replay.CVL_WITNESSES[label]) for label in replay.EXTRA), 15)
        self.assertEqual(len(replay.CAPACITY_DIAGNOSTICS["ProductionAccountingFV"]), 4)
        self.assertTrue(set(replay.CAPACITY_DIAGNOSTICS["ProductionAccountingFV"]).isdisjoint(
            replay.SYMBOLIC["ProductionAccountingFV"]))


    def diagnostic_results(self):
        return {
            "certora": {group: list(replay.CVL_WITNESSES[group]) for group in replay.CV},
            "model": {group: [dict(rule=name, reach="sat", negated="unsat") for name in names]
                      for group, names in replay.MODEL_RULES.items()},
            "evm": {
                "halmos": {group: list(names) for group, names in replay.SYMBOLIC.items()},
                "diagnosticSweeps": {name: f"0x{mask:064x}" for name, mask in replay.SWEEP_DOMAINS.items()},
                "foundryInventories": {
                    "witness": {suite: sorted(names) for suite, names in replay.WALLET_WITNESSES.items()},
                    "matrix": {suite: sorted(names) for suite, names in replay.CUSTODY_MATRIX.items()},
                },
            },
        }

    def test_dispositions_cover_all_original_queries_without_crediting_them(self):
        rows = replay.check_diagnostic_dispositions(self.diagnostic_results())
        self.assertEqual(len(rows), 15)
        self.assertEqual({row["identity"] for row in rows}, replay.diagnostic_identities())
        self.assertEqual({mode: sum(row["disposition"] == mode for row in rows)
                          for mode in ("composed", "subsumed", "enumerated")},
                         {"composed": 4, "subsumed": 3, "enumerated": 8})
        self.assertTrue(all(row["originalQuery"] == "uncredited" for row in rows))
        self.assertIn("certora|terms|euclideanCarry",
                      replay.DIAGNOSTIC_REQUIREMENTS["halmos|MathFV|check_splitFunding(uint96,uint96,uint16)"][1])

    def test_dispositions_reject_missing_duplicate_replaced_or_overstated_queries(self):
        rows = json.loads((replay.KIT / "diagnostic-dispositions.json").read_text())
        for replacement in (rows[1:], rows + [rows[0]], rows[1:] + [rows[0] | {"identity": "different"}]):
            with self.subTest(replacement=replacement), self.assertRaises(RuntimeError):
                replay.check_diagnostic_dispositions(self.diagnostic_results(), replacement)
        for field, value in (("disposition", "proved"), ("domain", ""), ("property", ""),
                             ("assumptions", []), ("limitations", []), ("sourceSha256", "0" * 64),
                             ("source", "cv/atomic.spec"), ("supportingSources", {}),
                             ("evidence", ["certora|terms|allocation"])):
            altered = copy.deepcopy(rows)
            altered[0][field] = value
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                replay.check_diagnostic_dispositions(self.diagnostic_results(), altered)
        altered = copy.deepcopy(rows)
        altered[0]["evidence"][0] = "certora|terms|allocation"
        with self.assertRaises(RuntimeError):
            replay.check_diagnostic_dispositions(self.diagnostic_results(), altered)
        altered = copy.deepcopy(rows)
        altered[0]["supportingSources"]["cv/atomic.spec"] = "0" * 64
        with self.assertRaises(RuntimeError):
            replay.check_diagnostic_dispositions(self.diagnostic_results(), altered)
        with patch.object(replay, "DIAGNOSTIC_SYMBOLIC", {**replay.DIAGNOSTIC_SYMBOLIC, "new": {"New": {"check_new()"}}}):
            with self.assertRaises(RuntimeError):
                replay.check_diagnostic_dispositions(self.diagnostic_results(), rows)

    def test_dispositions_require_every_referenced_passing_result(self):
        references = {reference for _, required in replay.DIAGNOSTIC_REQUIREMENTS.values() for reference in required}
        for reference in sorted(references):
            parts = reference.split("|")
            family, group, name = parts[:3]
            result = self.diagnostic_results()
            if family == "certora":
                result["certora"][group].remove(name)
            elif family == "model":
                result["model"][group] = [row for row in result["model"][group] if row["rule"] != name]
            elif family == "halmos":
                result["evm"]["halmos"][group].remove(name)
            else:
                result["evm"]["foundryInventories"][group][name].remove(parts[3])
            with self.subTest(reference=reference), self.assertRaises(RuntimeError):
                replay.check_diagnostic_dispositions(result)
        result = self.diagnostic_results()
        selected = next(row for row in result["model"]["claims"] if row["rule"] == "claimBatchOptOutKeepsCredit")
        selected["negated"] = "unknown"
        with self.assertRaises(RuntimeError):
            replay.check_diagnostic_dispositions(result)
        with self.assertRaises(RuntimeError):
            replay.check_diagnostic_dispositions({"certora": result["certora"]})

    def test_sweeps_require_the_full_original_finite_domain_in_each_named_test(self):
        def log_for(masks):
            suite = ".tooling/proof/CustodyFV.t.sol:CustodyFV"
            return f"Ran {len(masks)} tests for {suite}\n" + "\n".join(
                f"[PASS] {name} (gas: 100)\nLogs:\n  diagnostic sweep coverage: 0x{mask:064x}"
                for name, mask in masks.items())
        masks = replay.SWEEP_DOMAINS
        log = log_for(masks)
        self.assertEqual(replay.check_diagnostic_sweeps(log), {name: f"0x{mask:064x}" for name, mask in masks.items()})
        for name, expected in masks.items():
            for modified in (expected >> 1, expected ^ 2, 0):
                with self.subTest(name=name, modified=modified), self.assertRaises(RuntimeError):
                    replay.check_diagnostic_sweeps(log_for(masks | {name: modified}))
            line = f"  diagnostic sweep coverage: 0x{expected:064x}"
            for change in ("", line + "\n" + line, line.replace("0x", "0y")):
                with self.subTest(name=name, change=change), self.assertRaises(RuntimeError):
                    replay.check_diagnostic_sweeps(log.replace(line, change, 1))
        result = self.diagnostic_results()
        result["evm"]["diagnosticSweeps"] = {}
        with self.assertRaises(RuntimeError):
            replay.check_diagnostic_dispositions(result)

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
            witness.write_text("[]\n")
            self.assertEqual(replay.check_model(query, {"sample"}), [rule])
            witness.write_text("[a = 1]\n")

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

    def test_conversion_router_requires_named_model_obligations_and_reach_queries(self):
        expected = replay.MODEL_RULES["conversion"]
        route_rules = {
            "conversionRoutedSellPreservesOpeningBudget",
            "conversionRoutedSellUnderprefundRollback",
            "conversionExternalSellSettlementPermission",
            "conversionBuySettlementPermission",
        }
        self.assertLessEqual(route_rules, expected)
        rules = [{"rule": name, "reach": "sat", "negated": "unsat"} for name in sorted(expected)]
        with tempfile.TemporaryDirectory() as temporary:
            query = Path(temporary) / "queries"
            write_model_results(query, rules, independent_reach=True)
            replay.check_model(query, expected, independent_reach=True)
            for name in sorted(route_rules):
                target = query / "reach" / f"{name}.smt2"
                original = target.read_text()
                for substitute in ("", original.replace(name, "otherConversionRule")):
                    with self.subTest(rule=name, substitute=substitute), self.assertRaises(RuntimeError):
                        if substitute:
                            target.write_text(substitute)
                        else:
                            target.unlink()
                        replay.check_model(query, expected, independent_reach=True)
                    target.write_text(original)
                altered = [rule | {"negated": "sat"} if rule["rule"] == name else rule for rule in rules]
                with self.subTest(rule=name, status="counterexample"), self.assertRaises(RuntimeError):
                    (query / "rules.json").write_text(json.dumps(altered))
                    replay.check_model(query, expected, independent_reach=True)
                (query / "rules.json").write_text(json.dumps(rules))

    def test_conversion_router_requires_named_route_regressions(self):
        flow_suite = "test/liquidity/ConversionCustodyFlowFV.t.sol:ConversionCustodyFlowFV"
        repeated = "test_RepeatedRoutedSellsPreserveSettlementState()"
        self.assertIn(repeated, replay.SETTLEMENT_FLOWS[flow_suite])
        regression_suite = "test/liquidity/BasketConversion.t.sol:BasketConversionTest"
        required = {
            "testRealHookBuyPrefundedSellAndBacking()",
            "testThirdPartySellSettlesBasketInputAfterSwap()",
            "testRouterPartiallyPrefundedSellNetsOrdinaryPoolBuy()",
            "testRouterRejectsNegativeFinalBasketDeltaWithPoolInventory()",
            "testMintSellArbitrageWithNoQuoteAllowance()",
            "testBuyRedeemArbitrageWithNoQuoteAllowance()",
        }
        self.assertEqual(replay.ROUTER_REGRESSIONS, {regression_suite: required})
        for inventory, names in ((replay.SETTLEMENT_FLOWS, {repeated}), (replay.ROUTER_REGRESSIONS, required)):
            log = passing_forge_log(inventory)
            replay.check_forge_inventory(log, inventory)
            for name in sorted(names):
                line = f"[PASS] {name} (gas: 100)"
                for substitute in ("", "[PASS] testOtherConversion() (gas: 100)", line.replace("[PASS]", "[SKIP]")):
                    with self.subTest(name=name, substitute=substitute), self.assertRaises(RuntimeError):
                        replay.check_forge_inventory(log.replace(line, substitute), inventory)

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
                         {"history": 41, "encoding": 113, "masks": 7, "credit": 35, "accrual": 33, "claims": 14,
                          "isolation": 30, "settlement": 26, "conversion": 30, "quote_credit": 20, "credit_revenue": 13})
        self.assertEqual(replay.REACH_QUERY_MODELS,
                         {"credit", "accrual", "claims", "isolation", "settlement", "conversion", "quote_credit", "credit_revenue"})
        self.assertLessEqual({"creditRecoveryOrder", "creditRepayRecoveryOrder"},
                             replay.MODEL_RULES["credit"])
        self.assertEqual(sum(map(len, replay.SYMBOLIC.values())), 65)
        self.assertEqual(sum(map(len, replay.REWARD_FLOWS.values())), 8)
        self.assertEqual(sum(map(len, replay.REWARD_WITNESSES.values())), 14)
        self.assertEqual(sum(map(len, replay.SETTLEMENT_FLOWS.values())), 8)
        self.assertEqual(sum(map(len, replay.SETTLEMENT_WITNESSES.values())), 9)
        self.assertEqual(sum(map(len, replay.ROUTER_REGRESSIONS.values())), 6)
        self.assertEqual(sum(map(len, replay.BASELINE_REGRESSIONS.values())), 28)
        self.assertEqual(sum(map(len, replay.WALLET_FLOWS.values())), 20)
        self.assertEqual(sum(map(len, replay.WALLET_WITNESSES.values())), 45)
        self.assertEqual(sum(map(len, replay.CUSTODY_MATRIX.values())), 64)
        self.assertEqual(sum(map(len, replay.CREDIT_FLOWS.values())), 6)
        self.assertEqual(sum(map(len, replay.CREDIT_WITNESSES.values())), 10)
        self.assertEqual(sum(map(len, replay.COMPACT_REGRESSIONS.values())), 47)
        self.assertEqual(sum(map(len, replay.COMPACT_FLOWS.values())), 6)
        self.assertEqual(sum(map(len, replay.COMPACT_WITNESSES.values())), 16)

    def test_requires_complete_named_sections_with_exact_coverage(self):
        for contract, prefix, sections, width in (
            ("MatrixFV", "test_pair", 64, 4),
            ("BilateralFV", "test_matrix", 16, 8),
            ("IndexCapacityMatrixFV", "test_headroom", 64, 4),
            ("IndexedAmountCapacityMatrixFV", "test_headroom", 64, 4),
            ("FundingArithmeticMatrixFV", "test_quotient", 64, 4),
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

    def refinement_results(self):
        result = self.diagnostic_results()
        for group, inventory in (("productionFlows", replay.PRODUCTION_FLOWS),
                                 ("productionWitnesses", replay.PRODUCTION_WITNESSES),
                                 ("creditFlows", replay.CREDIT_FLOWS),
                                 ("creditWitnesses", replay.CREDIT_WITNESSES),
                                 ("capacityMatrix", replay.CAPACITY_MATRIX),
                                 ("fundingArithmeticMatrix", replay.FUNDING_ARITHMETIC_MATRIX),
                                 ("fundingArithmeticWitnesses", replay.FUNDING_ARITHMETIC_WITNESSES),
                                 ("rewardFlows", replay.REWARD_FLOWS),
                                 ("settlementFlows", replay.SETTLEMENT_FLOWS)):
            result["evm"]["foundryInventories"][group] = {suite: sorted(names) for suite, names in inventory.items()}
        result["evm"]["productionTransitionWitnesses"] = {
            contract: {check: sorted(witnesses) for check, witnesses in checks.items()}
            for contract, checks in replay.PRODUCTION_TRANSITIONS.items()
        }
        result["diagnostics"] = replay.check_diagnostic_dispositions(result)
        result["evm"]["capacityEvidence"] = replay.capacity_evidence()
        keys = sorted(name + "." + kind for name in replay.FUNDING_ARITHMETIC_ARTIFACTS
                      for kind in ("bytecode", "deployedBytecode"))
        result["evm"]["bytecodes"] = {key: f"{index + 1:064x}" for index, key in enumerate(keys)}
        result["evm"]["fundingArithmeticEvidence"] = replay.funding_arithmetic_evidence(
            result["evm"]["bytecodes"], self.funding_arithmetic_coverage())
        result["evm"]["claimPartitionCoverage"] = {
            "claim partition histories": 25, "claim partition coverage": 33554431,
        }
        result["evm"]["denominatorWrapperCoverage"] = {
            "denominator wrapper histories": 4, "denominator wrapper coverage": 15,
        }
        return result

    def funding_arithmetic_coverage(self):
        return {f"test_quotient{i}()": {
            "mask": f"0x{15 << (4 * i):064x}", "funding arithmetic histories": 3072,
            "mixed payout histories": 12288} for i in range(64)}

    def funding_arithmetic_log(self):
        log = passing_forge_log(replay.FUNDING_ARITHMETIC_MATRIX)
        for name, row in self.funding_arithmetic_coverage().items():
            line = f"[PASS] {name} (gas: 100)"
            log = log.replace(line, line + f"\nLogs:\n  matrix coverage: {row['mask']}\n"
                              "  funding arithmetic histories: 3072\n  mixed payout histories: 12288")
        return log

    def test_funding_arithmetic_matrix_requires_all_masks_and_history_counts(self):
        log = self.funding_arithmetic_log()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(replay, "run", return_value=log) as executed:
                _, observed = replay.run_funding_arithmetic_matrix(Path(tmp), ["forge", "test"], {})
            self.assertEqual(observed, self.funding_arithmetic_coverage())
            command = executed.call_args.args[2]
            self.assertEqual(command[command.index("--match-contract") + 1], "^FundingArithmeticMatrixFV$")
            self.assertEqual(command[command.index("--match-test") + 1], r"^test_quotient[0-9]+(?:\(|$)")
            for old, new in (
                ("  funding arithmetic histories: 3072", ""),
                ("  funding arithmetic histories: 3072", "  funding arithmetic histories: 3071"),
                ("  funding arithmetic histories: 3072", "  funding arithmetic histories: 3072\n"
                 "  funding arithmetic histories: 3072"),
                ("  mixed payout histories: 12288", ""),
                ("  mixed payout histories: 12288", "  mixed payout histories: 12287"),
                ("  mixed payout histories: 12288", "  mixed payout histories: 12288\n"
                 "  mixed payout histories: 12288"),
                ("  mixed payout histories: 12288", "  mixed payout histories: 12288.0"),
            ):
                with self.subTest(new=new), patch.object(replay, "run", return_value=log.replace(old, new, 1)):
                    with self.assertRaises(RuntimeError):
                        replay.run_funding_arithmetic_matrix(Path(tmp), ["forge", "test"], {})

    def test_funding_arithmetic_evidence_pins_domain_and_execution_method(self):
        result = self.refinement_results()
        self.assertIn("rewardsAndClaims", replay.check_production_refinements(result))
        record = result["evm"]["fundingArithmeticEvidence"]
        self.assertEqual(record["kind"], "finite exhaustive EVM execution")
        self.assertEqual(len(record["dependencies"]), 70)
        self.assertEqual(len(record["consumers"]), 3)
        self.assertEqual(record["mixedWholeMin"], 0)
        self.assertEqual(record["mixedWholeMax"], 65535)
        self.assertEqual(record["mixedThirdResidues"], [0, 1, 2])
        self.assertEqual(record["mixedQuarterResidues"], [0, 1, 2, 3])
        self.assertEqual(record["mixedHistories"], 786432)
        self.assertEqual(record["mixedHistoriesPerSection"], 12288)
        self.assertNotIn("FundingArithmeticFV", replay.SYMBOLIC)
        self.assertEqual(sum(map(len, replay.PRODUCTION_SYMBOLIC.values())), 7)
        self.assertEqual(len(replay.DIAGNOSTIC_REQUIREMENTS), 15)
        changes = {
            "status": "unknown", "kind": "SMT proof", "quotientMin": False, "quotientMax": 65534,
            "residues": [0, 1], "amountMin": 1, "amountMax": 196606,
            "histories": 196608.0, "historiesPerSection": 3071, "suite": "unrelated",
            "mixedWholeMin": False, "mixedWholeMax": 65534,
            "mixedThirdResidues": [False, 1, 2], "mixedQuarterResidues": [0, 1, 2],
            "mixedHistories": 786432.0, "mixedHistoriesPerSection": 12287,
        }
        for key, value in changes.items():
            altered = copy.deepcopy(result)
            altered["evm"]["fundingArithmeticEvidence"][key] = value
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                replay.check_production_refinements(altered)
        for field in ("fundingArithmeticEvidence", "bytecodes"):
            altered = copy.deepcopy(result)
            altered["evm"].pop(field)
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                replay.check_production_refinements(altered)

    def test_funding_arithmetic_rejects_stale_or_substituted_bindings(self):
        result = self.refinement_results()
        record = result["evm"]["fundingArithmeticEvidence"]
        for field in ("sourceBindings", "artifactBindings"):
            keys = sorted(record[field])
            for key in keys:
                for replacement in (None, "0" * 64, record[field][keys[(keys.index(key) + 1) % len(keys)]]):
                    altered = copy.deepcopy(result)
                    bindings = altered["evm"]["fundingArithmeticEvidence"][field]
                    if replacement is None:
                        bindings.pop(key)
                    else:
                        bindings[key] = replacement
                    with self.subTest(field=field, key=key, replacement=replacement), self.assertRaises(RuntimeError):
                        replay.check_production_refinements(altered)
        altered = copy.deepcopy(result)
        key = next(iter(record["artifactBindings"]))
        altered["evm"]["bytecodes"][key] = "f" * 64
        with self.assertRaises(RuntimeError):
            replay.check_production_refinements(altered)

    def test_funding_arithmetic_requires_every_section_counter(self):
        result = self.refinement_results()
        coverage = result["evm"]["fundingArithmeticEvidence"]["sectionCoverage"]
        for name in coverage:
            for change in (None, coverage[name] | {"funding arithmetic histories": 3071},
                           coverage[name] | {"funding arithmetic histories": 3072.0},
                           coverage[name] | {"mixed payout histories": 12287},
                           coverage[name] | {"mixed payout histories": 12288.0},
                           {key: value for key, value in coverage[name].items() if key != "mixed payout histories"}):
                altered = copy.deepcopy(result)
                sections = altered["evm"]["fundingArithmeticEvidence"]["sectionCoverage"]
                if change is None:
                    sections.pop(name)
                else:
                    sections[name] = change
                with self.subTest(name=name, change=change), self.assertRaises(RuntimeError):
                    replay.check_production_refinements(altered)

    def test_funding_arithmetic_validator_is_independent_of_record_producer(self):
        result = self.refinement_results()
        record = result["evm"]["fundingArithmeticEvidence"]
        stale_sources = record["sourceBindings"] | {"proof/FundingArithmeticFacts.sol": "0" * 64}
        artifact_key = next(iter(record["artifactBindings"]))
        stale_artifacts = record["artifactBindings"] | {artifact_key: "0" * 64}
        for changed in (
            record | {"quotientMax": 65534}, record | {"kind": "SMT proof"},
            record | {"mixedWholeMax": 65534}, record | {"mixedThirdResidues": [0, 1]},
            record | {"mixedQuarterResidues": [0, 1, 2]}, record | {"mixedHistories": 786431},
            record | {"mixedHistoriesPerSection": 12287},
            record | {"dependencies": record["dependencies"][1:]},
            record | {"consumers": record["consumers"][:-1]},
            record | {"sourceBindings": stale_sources}, record | {"artifactBindings": stale_artifacts},
        ):
            altered = copy.deepcopy(result)
            altered["evm"]["fundingArithmeticEvidence"] = changed
            with patch.object(replay, "funding_arithmetic_evidence", return_value=changed):
                with self.subTest(changed=changed), self.assertRaises(RuntimeError):
                    replay.check_production_refinements(altered)

    def test_funding_arithmetic_definitions_cannot_shrink_with_results(self):
        matrix_suite = ".tooling/proof/FundingArithmeticMatrixFV.t.sol:FundingArithmeticMatrixFV"
        witness_suite = ".tooling/proof/FundingArithmeticFV.t.sol:FundingArithmeticFV"
        smaller_matrix = copy.deepcopy(replay.FUNDING_ARITHMETIC_MATRIX)
        smaller_matrix[matrix_suite].remove("test_quotient63()")
        smaller_witnesses = copy.deepcopy(replay.FUNDING_ARITHMETIC_WITNESSES)
        smaller_witnesses[witness_suite].remove("test_ResidueTwoMaximum()")
        smaller_consumers = set(replay.FUNDING_ARITHMETIC_CONSUMERS)
        smaller_consumers.remove("halmos|ProductionAccountingFV|check_SymbolicClaimFrame(uint16,uint16)")
        for name, value in (("FUNDING_ARITHMETIC_MATRIX", smaller_matrix),
                            ("FUNDING_ARITHMETIC_WITNESSES", smaller_witnesses),
                            ("FUNDING_ARITHMETIC_CONSUMERS", smaller_consumers),
                            ("FUNDING_ARITHMETIC_COUNTS", {"funding arithmetic histories": 3071}),
                            ("FUNDING_ARITHMETIC_COUNTS", {"funding arithmetic histories": 3072}),
                            ("FUNDING_ARITHMETIC_COUNTS", {"funding arithmetic histories": 3072,
                                                           "mixed payout histories": 12287}),
                            ("FUNDING_ARITHMETIC_COUNTS", {"funding arithmetic histories": 3072,
                                                           "mixed payout histories": 12288.0}),
                            ("MATRICES", replay.MATRICES | {"FundingArithmeticMatrixFV": ("test_quotient", 128, 4)})):
            with patch.object(replay, name, value):
                altered = self.refinement_results()
                with self.subTest(name=name), self.assertRaises(RuntimeError):
                    replay.check_production_refinements(altered)

    def test_funding_arithmetic_requires_every_consumer_dependency(self):
        result = self.refinement_results()
        record = result["evm"]["fundingArithmeticEvidence"]
        for field in ("consumers", "dependencies"):
            for reference in record[field]:
                altered = copy.deepcopy(result)
                altered["evm"]["fundingArithmeticEvidence"][field].remove(reference)
                with self.subTest(field=field, reference=reference), self.assertRaises(RuntimeError):
                    replay.check_production_refinements(altered)
        for reference in [*record["consumers"], *record["dependencies"]]:
            references = replay.refinement_references()
            references["rewardsAndClaims"].remove(reference)
            with patch.object(replay, "refinement_references", return_value=references):
                with self.subTest(reference=reference), self.assertRaises(RuntimeError):
                    replay.check_production_refinements(result)

    def test_mixed_payout_evidence_requires_every_domain_field_with_exact_types(self):
        result = self.refinement_results()
        fields = ("mixedWholeMin", "mixedWholeMax", "mixedThirdResidues", "mixedQuarterResidues",
                  "mixedHistories", "mixedHistoriesPerSection")
        for field in fields:
            altered = copy.deepcopy(result)
            altered["evm"]["fundingArithmeticEvidence"].pop(field)
            with self.subTest(field=field, mutation="missing"), self.assertRaises(RuntimeError):
                replay.check_production_refinements(altered)
        for field, value in (
            ("mixedWholeMin", False), ("mixedWholeMax", 65535.0),
            ("mixedThirdResidues", [False, 1, 2]), ("mixedQuarterResidues", [0, True, 2, 3]),
            ("mixedThirdResidues", [0, 1, 2.0]), ("mixedQuarterResidues", [0, 1, 2, 3.0]),
            ("mixedHistories", 786432.0), ("mixedHistoriesPerSection", 12288.0),
        ):
            altered = copy.deepcopy(result)
            altered["evm"]["fundingArithmeticEvidence"][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(RuntimeError):
                replay.check_production_refinements(altered)

    def test_mixed_payout_domain_cannot_shrink_with_producer_counters_and_record(self):
        result = self.refinement_results()
        changed = copy.deepcopy(result["evm"]["fundingArithmeticEvidence"])
        changed.update(mixedWholeMax=32767, mixedHistories=393216, mixedHistoriesPerSection=6144)
        for row in changed["sectionCoverage"].values():
            row["mixed payout histories"] = 6144
        result["evm"]["fundingArithmeticEvidence"] = changed
        with patch.object(replay, "FUNDING_ARITHMETIC_COUNTS", {
            "funding arithmetic histories": 3072, "mixed payout histories": 6144,
        }), patch.object(replay, "funding_arithmetic_evidence", return_value=changed):
            with self.assertRaises(RuntimeError):
                replay.check_production_refinements(result)

    def claim_partition_suites(self):
        log = passing_forge_log(replay.PRODUCTION_WITNESSES)
        marker = "[PASS] testReachabilitySymbolicClaimPartitions() (gas: 100)"
        log = log.replace(marker, marker + "\nLogs:\n  claim partition histories: 25\n"
                          "  claim partition coverage: 33554431", 1)
        return replay.check_forge_inventory(log, replay.PRODUCTION_WITNESSES)

    def test_claim_partition_witness_requires_both_exact_coverage_counters(self):
        self.assertEqual(replay.check_claim_partition_coverage(self.claim_partition_suites()), {
            "claim partition histories": 25, "claim partition coverage": 33554431,
        })
        witness = "testReachabilitySymbolicClaimPartitions()"
        for signature in ("check_SymbolicClaimConservation(uint16,uint16)",
                          "check_SymbolicClaimFrame(uint16,uint16)"):
            self.assertIn(witness, replay.PRODUCTION_TRANSITIONS["ProductionAccountingFV"][signature])
        suite = ".tooling/proof/ProductionAccountingFV.t.sol:ProductionAccountingFV"
        self.assertIn(witness, replay.PRODUCTION_REQUIRED_WITNESSES[suite])

    def test_claim_partition_witness_rejects_missing_wrong_or_duplicate_counters(self):
        suite = ".tooling/proof/ProductionAccountingFV.t.sol:ProductionAccountingFV"
        for label, count in (("claim partition histories", 25), ("claim partition coverage", 33554431)):
            line = f"  {label}: {count}"
            for changed in ("", f"  {label}: {count - 1}", line + "\n" + line,
                            f"  {label}: 0{count}"):
                suites = self.claim_partition_suites()
                suites[suite] = suites[suite].replace(line, changed, 1)
                with self.subTest(label=label, changed=changed), self.assertRaises(RuntimeError):
                    replay.check_claim_partition_coverage(suites)

    def test_claim_partition_counters_must_belong_to_the_unique_named_witness(self):
        suite = ".tooling/proof/ProductionAccountingFV.t.sol:ProductionAccountingFV"
        witness = "[PASS] testReachabilitySymbolicClaimPartitions() (gas: 100)"
        counters = "  claim partition histories: 25\n  claim partition coverage: 33554431"
        altered = []
        suites = self.claim_partition_suites()
        suites[suite] = suites[suite].replace(counters, "", 1) + "\n" + counters
        altered.append(suites)
        suites = self.claim_partition_suites()
        suites[suite] = suites[suite].replace(witness, "[PASS] testUnrelated() (gas: 100)", 1)
        altered.append(suites)
        suites = self.claim_partition_suites()
        suites[suite] += "\n" + witness
        altered.append(suites)
        suites = self.claim_partition_suites()
        suites[next(name for name in suites if name != suite)] += "\n" + counters
        altered.append(suites)
        suites = self.claim_partition_suites()
        suites.pop(suite)
        altered.append(suites)
        for index, suites in enumerate(altered):
            with self.subTest(index=index), self.assertRaises(RuntimeError):
                replay.check_claim_partition_coverage(suites)

    def test_claim_partition_coverage_cannot_shrink_in_full_replay_results(self):
        for changed in (None, {}, {"claim partition histories": 24, "claim partition coverage": 16777215},
                        {"claim partition histories": 25.0, "claim partition coverage": 33554431},
                        {"claim partition histories": 25, "claim partition coverage": "33554431"},
                        {"claim partition histories": 25, "claim partition coverage": 33554431, "extra": 1}):
            result = self.refinement_results()
            if changed is None:
                result["evm"].pop("claimPartitionCoverage")
            else:
                result["evm"]["claimPartitionCoverage"] = changed
            with self.subTest(changed=changed), self.assertRaises(RuntimeError):
                replay.check_production_refinements(result)

    def denominator_wrapper_suites(self):
        log = passing_forge_log(replay.PRODUCTION_WITNESSES)
        marker = "[PASS] testReachabilitySymbolicDenominatorMixedRemainders() (gas: 100)"
        log = log.replace(marker, marker + "\nLogs:\n  denominator wrapper histories: 4\n"
                          "  denominator wrapper coverage: 15", 1)
        return replay.check_forge_inventory(log, replay.PRODUCTION_WITNESSES)

    def test_denominator_wrapper_witness_requires_exact_observed_counters(self):
        self.assertEqual(replay.check_denominator_wrapper_coverage(self.denominator_wrapper_suites()), {
            "denominator wrapper histories": 4, "denominator wrapper coverage": 15,
        })
        witness = "testReachabilitySymbolicDenominatorMixedRemainders()"
        self.assertIn(witness, replay.PRODUCTION_TRANSITIONS["ProductionAccountingFV"][
            "check_SymbolicDenominatorChange(uint16,uint16)"])
        suite = ".tooling/proof/ProductionAccountingFV.t.sol:ProductionAccountingFV"
        self.assertIn(witness, replay.PRODUCTION_REQUIRED_WITNESSES[suite])
        for label, count in (("denominator wrapper histories", 4), ("denominator wrapper coverage", 15)):
            line = f"  {label}: {count}"
            for changed in ("", f"  {label}: {count - 1}", line + "\n" + line,
                            f"  {label}: 0{count}", f"  {label}: {count}.0", f"  {label}: true"):
                suites = self.denominator_wrapper_suites()
                suites[suite] = suites[suite].replace(line, changed, 1)
                with self.subTest(label=label, changed=changed), self.assertRaises(RuntimeError):
                    replay.check_denominator_wrapper_coverage(suites)

    def test_denominator_counters_cannot_be_borrowed_from_another_test_or_suite(self):
        suite = ".tooling/proof/ProductionAccountingFV.t.sol:ProductionAccountingFV"
        witness = "[PASS] testReachabilitySymbolicDenominatorMixedRemainders() (gas: 100)"
        counters = "  denominator wrapper histories: 4\n  denominator wrapper coverage: 15"
        altered = []
        suites = self.denominator_wrapper_suites()
        suites[suite] = suites[suite].replace(counters, "", 1) + "\n[PASS] testUnrelated() (gas: 100)\n" + counters
        altered.append(suites)
        suites = self.denominator_wrapper_suites()
        suites[suite] = suites[suite].replace(witness, "[PASS] testUnrelated() (gas: 100)", 1)
        altered.append(suites)
        suites = self.denominator_wrapper_suites()
        suites[suite] += "\n" + witness
        altered.append(suites)
        suites = self.denominator_wrapper_suites()
        suites[suite] = suites[suite].replace(counters, "", 1)
        suites[next(name for name in suites if name != suite)] += "\n" + counters
        altered.append(suites)
        suites = self.denominator_wrapper_suites()
        suites[next(name for name in suites if name != suite)] += "\n" + counters
        altered.append(suites)
        suites = self.denominator_wrapper_suites()
        suites.pop(suite)
        altered.append(suites)
        for index, suites in enumerate(altered):
            with self.subTest(index=index), self.assertRaises(RuntimeError):
                replay.check_denominator_wrapper_coverage(suites)

    def test_denominator_wrapper_evidence_is_independently_pinned_in_full_replay(self):
        for changed in (None, {}, {"denominator wrapper histories": 4},
                        {"denominator wrapper coverage": 15},
                        {"denominator wrapper histories": 3, "denominator wrapper coverage": 7},
                        {"denominator wrapper histories": 4.0, "denominator wrapper coverage": 15},
                        {"denominator wrapper histories": 4, "denominator wrapper coverage": 15.0},
                        {"denominator wrapper histories": 4, "denominator wrapper coverage": "15"},
                        {"denominator wrapper histories": 4, "denominator wrapper coverage": 15, "extra": 1}):
            result = self.refinement_results()
            if changed is None:
                result["evm"].pop("denominatorWrapperCoverage")
            else:
                result["evm"]["denominatorWrapperCoverage"] = changed
            with patch.object(replay, "check_denominator_wrapper_coverage", return_value=changed):
                with self.subTest(changed=changed), self.assertRaises(RuntimeError):
                    replay.check_production_refinements(result)

    def test_claim_partition_witness_cannot_shrink_with_both_claim_transitions(self):
        suite = ".tooling/proof/ProductionAccountingFV.t.sol:ProductionAccountingFV"
        witness = "testReachabilitySymbolicClaimPartitions()"
        for replacement in (None, "testUnrelatedPartitions()"):
            transitions = copy.deepcopy(replay.PRODUCTION_TRANSITIONS)
            suites = copy.deepcopy(replay.PRODUCTION_WITNESSES)
            for signature in ("check_SymbolicClaimConservation(uint16,uint16)",
                              "check_SymbolicClaimFrame(uint16,uint16)"):
                transitions["ProductionAccountingFV"][signature].remove(witness)
                if replacement is not None:
                    transitions["ProductionAccountingFV"][signature].add(replacement)
            suites[suite].remove(witness)
            if replacement is not None:
                suites[suite].add(replacement)
            with patch.object(replay, "PRODUCTION_TRANSITIONS", transitions), patch.object(
                    replay, "PRODUCTION_WITNESSES", suites):
                result = self.refinement_results()
                with self.subTest(replacement=replacement), self.assertRaises(RuntimeError):
                    replay.check_production_refinements(result)

    def test_quote_credit_requires_exact_models_paths_witnesses_and_artifacts(self):
        model_rules = [
            dict(rule=name, reach="sat", negated="unsat") for name in sorted(replay.MODEL_RULES["quote_credit"])
        ]
        symbolic = {"QuoteCreditFV": sorted(replay.QUOTE_CREDIT_SYMBOLIC["QuoteCreditFV"])}
        proof_artifacts = {f"{name}.{kind}": "ab" * 32
                           for name in ("QuoteCreditFV", "QuoteCreditHostFV")
                           for kind in ("bytecode", "deployedBytecode")}
        flow_artifacts = {f"{name}.{kind}": "cd" * 32 for name in replay.QUOTE_CREDIT_ARTIFACTS
                          for kind in ("bytecode", "deployedBytecode")}
        flow_artifacts.update({f"{name}.abi": "ef" * 32 for name in replay.QUOTE_CREDIT_ABI})
        result = {
            "model": {"quote_credit": model_rules},
            "evm": {
                "halmos": symbolic,
                "foundryInventories": replay.quote_credit_inventories(),
                "bytecodes": proof_artifacts,
                "quoteCreditFlowBytecodes": flow_artifacts,
            },
        }
        accepted = replay.check_quote_credit_refinement(result)
        self.assertEqual(len(accepted["evidence"]), 35)
        for values, index, forged in (
            (model_rules, 0, dict(rule="unrelatedRule", reach="sat", negated="unsat")),
            (model_rules, 1, dict(model_rules[1], reach="unknown")),
            (symbolic["QuoteCreditFV"], 0, "check_Unrelated(bool)"),
            (next(iter(result["evm"]["foundryInventories"]["quoteCreditFlows"].values())), 0, "test_Unrelated()"),
            (next(iter(result["evm"]["foundryInventories"]["quoteCreditWitnesses"].values())), 0, "test_Unrelated()"),
            (flow_artifacts, "BasketCreditConversionFacet.abi", "unverified"),
            (flow_artifacts, "BasketCreditPaymentFacet.abi", "unverified"),
            (flow_artifacts, "LendingRecoveryFacet.deployedBytecode", None),
            (proof_artifacts, "QuoteCreditHostFV.deployedBytecode", None),
        ):
            original = values[index]
            with self.subTest(original=original), self.assertRaises(RuntimeError):
                values[index] = forged
                replay.check_quote_credit_refinement(result)
            values[index] = original

    def test_credit_revenue_witnesses_require_named_full_width_fuzz_count(self):
        signature = replay.CREDIT_REVENUE_FUZZ
        log = passing_forge_log(replay.CREDIT_REVENUE_WITNESSES)
        complete = log.replace(f"{signature} (gas: 100)", f"{signature} (runs: 1024, μ: 100, ~: 100)")
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with patch.object(replay, "run", return_value=complete) as executed:
                self.assertEqual(replay.credit_revenue_witnesses(directory, ["forge", "test"], {}), {signature: 1024})
            command = executed.call_args.args[2]
            self.assertEqual(command[command.index("--fuzz-runs") + 1], "1024")
            with patch.object(replay, "run", return_value=complete.replace("runs: 1024", "runs: 1023")):
                with self.assertRaises(RuntimeError):
                    replay.credit_revenue_witnesses(directory, ["forge", "test"], {})

    def test_credit_revenue_requires_exact_evidence_and_artifacts(self):
        model_rules = [
            dict(rule=name, reach="sat", negated="unsat") for name in sorted(replay.MODEL_RULES["credit_revenue"])
        ]
        symbolic = sorted(replay.CREDIT_REVENUE_SYMBOLIC["CreditRevenueFV"])
        witness_suite, witnesses = next(iter(replay.CREDIT_REVENUE_WITNESSES.items()))
        inventory = replay.quote_credit_inventories()
        for group, suites in (
            ("creditFlows", replay.CREDIT_FLOWS),
            ("productionFlows", replay.PRODUCTION_FLOWS),
            ("creditRevenueWitnesses", replay.CREDIT_REVENUE_WITNESSES),
        ):
            inventory[group] = {suite: sorted(names) for suite, names in suites.items()}
        bounded = {f"CreditRevenueFV.{kind}": "ab" * 32 for kind in ("bytecode", "deployedBytecode")}
        artifacts = {f"{name}.{kind}": "cd" * 32
                     for name in ("LendingFacet", "LendingRecoveryFacet", "BasketCreditConversionFacet",
                                  "BasketCreditPaymentFacet") for kind in ("abi", "deployedBytecode")}
        result = {"model": {"credit_revenue": model_rules}, "evm": {
            "halmos": {"CreditRevenueFV": symbolic},
            "foundryInventories": inventory,
            "bytecodes": bounded,
            "quoteCreditFlowBytecodes": artifacts,
            "creditRevenueFuzz": {replay.CREDIT_REVENUE_FUZZ: 1024},
        }}
        self.assertEqual(len(replay.check_credit_revenue_refinement(result)["evidence"]), 28)
        for values, key, replacement in (
            (model_rules, 0, dict(model_rules[0], negated="unknown")),
            (symbolic, 0, "check_Unrelated()"),
            (result["evm"]["creditRevenueFuzz"], replay.CREDIT_REVENUE_FUZZ, 1023),
            (result["evm"]["creditRevenueFuzz"], replay.CREDIT_REVENUE_FUZZ, 1024.0),
            (inventory["creditRevenueWitnesses"], witness_suite, sorted(witnesses)[1:]),
            (inventory, "creditFlows", {}),
            (inventory, "productionFlows", {}),
            (inventory, "quoteCreditFlows", {}),
            (bounded, "CreditRevenueFV.bytecode", ""),
            (artifacts, "LendingFacet.abi", ""),
        ):
            original = values[key]
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                values[key] = replacement
                replay.check_credit_revenue_refinement(result)
            values[key] = original

    def test_production_refinements_require_all_five_property_links(self):
        result = self.refinement_results()
        accepted = replay.check_production_refinements(result)
        self.assertEqual(set(accepted), {"indexCapacity", "rewardsAndClaims", "backingAndCredit",
                                         "custodyIsolation", "routedSettlement"})
        self.assertEqual(sum(map(len, replay.PRODUCTION_SYMBOLIC.values())), 7)
        self.assertEqual(len(replay.CAPACITY_CHECKS), 4)
        self.assertEqual(sum(map(len, replay.CAPACITY_MATRIX.values())), 128)
        for key in ("diagnostics", "model", "certora", "evm"):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                replay.check_production_refinements({k: v for k, v in result.items() if k != key})
        with patch.object(replay, "REFINEMENT_MODELS", {"indexCapacity": replay.REFINEMENT_MODELS["indexCapacity"]}):
            with self.assertRaises(RuntimeError):
                replay.check_production_refinements(result)

    def test_production_refinements_reject_missing_or_replaced_evidence(self):
        required = {reference for refs in replay.refinement_references().values() for reference in refs}
        for reference in sorted(required):
            result = self.refinement_results()
            family, group, name, *tail = reference.split("|")
            if family == "model":
                target = next(row for row in result["model"][group] if row["rule"] == name)
                target["rule"] = "unrelatedSameCountRule"
            elif family == "halmos":
                result["evm"]["halmos"][group].remove(name)
                result["evm"]["halmos"][group].append("check_unrelated()")
            else:
                result["evm"]["foundryInventories"][group][name].remove(tail[0])
                result["evm"]["foundryInventories"][group][name].append("testUnrelated()")
            with self.subTest(reference=reference), self.assertRaises(RuntimeError):
                replay.check_production_refinements(result)

    def test_production_refinements_pin_each_endpoint_witness(self):
        for contract, checks in replay.PRODUCTION_TRANSITIONS.items():
            for check, witnesses in checks.items():
                for witness in witnesses:
                    result = self.refinement_results()
                    result["evm"]["productionTransitionWitnesses"][contract][check].remove(witness)
                    with self.subTest(contract=contract, check=check, witness=witness), self.assertRaises(RuntimeError):
                        replay.check_production_refinements(result)
        result = self.refinement_results()
        replacement = copy.deepcopy(replay.PRODUCTION_TRANSITIONS)
        replacement["ProductionAccountingFV"]["check_unrelated(uint16)"] = replacement["ProductionAccountingFV"].pop(
            "check_IndexCapacityFrontier(uint16)")
        with patch.object(replay, "PRODUCTION_TRANSITIONS", replacement):
            with self.assertRaises(RuntimeError):
                replay.check_production_refinements(result)

    def test_production_symbolic_definitions_cannot_shrink_or_change_with_their_results(self):
        for contract, checks in replay.PRODUCTION_SYMBOLIC.items():
            for signature in checks:
                for replacement in (None, "check_Unrelated(uint16,uint16)"):
                    symbolic = copy.deepcopy(replay.PRODUCTION_SYMBOLIC)
                    transitions = copy.deepcopy(replay.PRODUCTION_TRANSITIONS)
                    all_symbolic = copy.deepcopy(replay.SYMBOLIC)
                    for inventory in (symbolic, transitions, all_symbolic):
                        removed = inventory[contract].pop(signature)
                        if replacement is not None:
                            inventory[contract][replacement] = removed
                    with patch.object(replay, "PRODUCTION_SYMBOLIC", symbolic), patch.object(
                            replay, "PRODUCTION_TRANSITIONS", transitions), patch.object(
                            replay, "SYMBOLIC", all_symbolic):
                        result = self.refinement_results()
                        with self.subTest(contract=contract, signature=signature, replacement=replacement):
                            with self.assertRaises(RuntimeError):
                                replay.check_production_refinements(result)

    def test_production_endpoint_definitions_cannot_shrink_with_their_results(self):
        for signature in replay.PRODUCTION_TRANSITIONS["ProductionAccountingFV"]:
            transitions = copy.deepcopy(replay.PRODUCTION_TRANSITIONS)
            removed = next(iter(transitions["ProductionAccountingFV"][signature]))
            transitions["ProductionAccountingFV"][signature].remove(removed)
            suites = copy.deepcopy(replay.PRODUCTION_WITNESSES)
            suites[".tooling/proof/ProductionAccountingFV.t.sol:ProductionAccountingFV"].remove(removed)
            with patch.object(replay, "PRODUCTION_TRANSITIONS", transitions), patch.object(
                    replay, "PRODUCTION_WITNESSES", suites):
                result = self.refinement_results()
                with self.subTest(signature=signature), self.assertRaises(RuntimeError):
                    replay.check_production_refinements(result)
        suite = "test/liquidity/ComposedCustodyFlowFV.t.sol:ComposedCustodyFlowFV"
        with patch.object(replay, "PRODUCTION_FLOWS", {suite: {"test_ThreeBasketCreditSettlementAndRestart()"}}):
            with self.assertRaises(RuntimeError):
                replay.check_production_refinements(self.refinement_results())

    def test_symbolic_profiles_preserve_solver_and_execution_bounds(self):
        profiles = (
            ("ProductionAccountingFV", "solidity", "1ms", "300s", 3600,
             ["--solver-command", shlex.join([sys.executable, "-B", str(replay.KIT / "solver_portfolio.py")])]),
            ("RouterSettlementFV", "generic", "5s", "120s", 900,
             ["--solver-command", "cvc5 --lang=smt2 --produce-models"]),
            ("MathFV", "generic", "5s", "30s", 500, ["--solver", "z3"]),
        )
        for contract, storage, branch, assertion, deadline, solver in profiles:
            signature = next(iter(replay.SYMBOLIC[contract]))
            count = replay.SYMBOLIC[contract][signature]
            observed = []

            def report_runner(directory, label, args, env, timeout):
                observed.append((args, timeout))
                row = dict(name=signature, exitcode=0, num_models=0, num_bounded_loops=0,
                           num_paths=[count, count, 0])
                suite = f".tooling/proof/{contract}.t.sol:{contract}"
                (directory / (label + ".json")).write_text(
                    json.dumps(dict(exitcode=0, test_results={suite: [row]})))
                return "proof log"

            with self.subTest(contract=contract), tempfile.TemporaryDirectory() as tmp:
                with patch.object(replay, "run", report_runner):
                    replay.run_symbolic_contract(Path(tmp), contract, {signature: count}, {})
                self.assertEqual(len(observed), 1)
                args, timeout = observed[0]
                self.assertEqual(timeout, deadline)
                self.assertEqual(args[args.index("--solver-threads") + 1], "2")
                for option, value in (("--storage-layout", storage), ("--solver-timeout-branching", branch),
                                      ("--solver-timeout-assertion", assertion), ("--loop", "32")):
                    self.assertEqual(args[args.index(option) + 1], value)
                self.assertEqual(args[args.index(solver[0]):args.index(solver[0]) + 2], solver)

    def test_portfolio_accepts_only_the_exact_z3_post_unsat_model_response(self):
        response = b'unsat\n(error "line 609 column 10: model is not available")\n'
        self.assertEqual(solver_portfolio.answer(1, response, solver="z3"), "unsat")
        for solver in (None, "cvc5", "python"):
            with self.subTest(solver=solver):
                self.assertIsNone(solver_portfolio.answer(1, response, solver=solver))
        for code in (-9, 0, 2, 124):
            with self.subTest(code=code):
                self.assertIsNone(solver_portfolio.answer(code, response, solver="z3"))
        for altered in (
            response.replace(b"unsat", b"sat"), response.replace(b"unsat", b"unknown"),
            response.replace(b"line 609", b"line 0"), response.replace(b"column 10", b"column 0"),
            response.replace(b"model is not available", b"invalid expression"),
            response + b'(error "invalid expression")\n', response + b"sat\n",
        ):
            with self.subTest(response=altered):
                self.assertIsNone(solver_portfolio.answer(1, altered, solver="z3"))
        self.assertIsNone(solver_portfolio.answer(1, response, solver="z3", error=b"solver failure"))

    def test_portfolio_preserves_z3_unsat_with_an_incomplete_worker(self):
        response = b'unsat\n(error "line 609 column 10: model is not available")\n'
        original = asyncio.create_subprocess_exec
        fake = [sys.executable, "-c", f"import sys; sys.stdout.buffer.write({response!r}); sys.exit(1)"]

        async def spawn(*args, **kwargs):
            return await original(*(fake if args[0] == "z3" else args), **kwargs)

        with patch.object(solver_portfolio.asyncio, "create_subprocess_exec", spawn):
            winner, rows = asyncio.run(solver_portfolio.race([
                ["z3"], [sys.executable, "-c", "print('unknown')"],
            ]))
        self.assertEqual(winner[1:3], ("unsat", response))
        self.assertEqual(rows[0]["returncode"], 1)
        self.assertEqual(rows[0]["status"], "unsat")
        self.assertEqual(rows[1]["status"], "incomplete")

    def test_portfolio_routes_bounded_workers_by_query_phase(self):
        for name, first in (("7.smt2", "z3"), ("7.refined.smt2", "cvc5")):
            query = Path(name)
            commands = solver_portfolio.commands(query)
            self.assertEqual(len(commands), 2)
            self.assertEqual(commands[0][0], first)
            self.assertEqual(commands[1][0], "cvc5")
            self.assertIn("--bv-abstraction", commands[1])
            self.assertTrue(all(command[-1] == str(query) for command in commands))

    def test_portfolio_accepts_only_complete_solver_protocol(self):
        accepted = ((0, b"unsat\n", "unsat"),
                    (0, b"unsat\n" + solver_portfolio.MODEL_UNAVAILABLE + b"\n", "unsat"),
                    (0, b"sat\n(\n(define-fun x () Bool true)\n)\n", "sat"),
                    (0, b'sat\n((define-fun |x(y)| () String "a""(b)"))\n', "sat"))
        rejected = ((1, b"unsat\n"), (0, b"unknown\n"), (0, b"sat\n"),
                    (0, b"unsat\nunknown\n"), (0, b"sat\n(error \"missing model\")\n"),
                    (0, b"warning\nunsat\n"), (0, b"unsat\n(error \"unexpected\")\n"),
                    (0, b"sat\n(\n"), (0, b"sat\n((define-fun x () Bool true)) garbage"),
                    (0, b"sat\n(garbage)\n"), (0, b"sat\n((define-fun |x () Bool true))"))
        for code, output, expected in accepted:
            with self.subTest(output=output):
                self.assertEqual(solver_portfolio.answer(code, output), expected)
        for code, output in rejected:
            with self.subTest(output=output):
                self.assertIsNone(solver_portfolio.answer(code, output))

    def test_portfolio_waits_after_an_incomplete_strategy(self):
        incomplete = [sys.executable, "-c", "print('unknown')"]
        definitive = [sys.executable, "-c", "import time; time.sleep(0.05); print('unsat')"]
        winner, rows = asyncio.run(solver_portfolio.race([incomplete, definitive]))
        self.assertEqual(winner[:2], (1, "unsat"))
        self.assertEqual(len(rows), 2)

    def test_portfolio_never_promotes_failed_or_unknown_strategies(self):
        failed = [sys.executable, "-c", "import sys; print('unsat'); sys.exit(2)"]
        unknown = [sys.executable, "-c", "print('unknown')"]
        winner, rows = asyncio.run(solver_portfolio.race([failed, unknown]))
        self.assertIsNone(winner)
        self.assertEqual({row["status"] for row in rows}, {"incomplete"})

    def test_portfolio_drains_large_models_and_reaps_losing_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "loser.pid"
            loser = [sys.executable, "-c", "import os,sys,time; from pathlib import Path; "
                     "Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)", str(marker)]
            output = [sys.executable, "-c", "import sys,time; from pathlib import Path; "
                      "p=Path(sys.argv[1]); deadline=time.monotonic()+3; "
                      "exec('while not p.exists() and time.monotonic()<deadline: time.sleep(0.01)'); "
                      "sys.stdout.write('sat\\n(\\n(define-fun x () (_ BitVec 300000) #b'+'0'*300000+')\\n)\\n')",
                      str(marker)]
            async def run():
                return await asyncio.wait_for(solver_portfolio.race([output, loser]), 5)
            winner, rows = asyncio.run(run())
            self.assertEqual(winner[:2], (0, "sat"))
            self.assertGreater(len(winner[2]), 300000)
            self.assertTrue(all(row["returncode"] is not None for row in rows))
            with self.assertRaises(ProcessLookupError):
                os.kill(int(marker.read_text()), 0)

    def test_portfolio_cancellation_reaps_both_children(self):
        with tempfile.TemporaryDirectory() as tmp:
            markers = [Path(tmp) / f"child-{index}.pid" for index in range(2)]
            children = [[sys.executable, "-c", "import os,sys,time; from pathlib import Path; "
                         "Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)", str(marker)]
                        for marker in markers]
            recorded = []
            async def run():
                task = asyncio.create_task(solver_portfolio.race(
                    children, lambda *row: recorded.append(row)))
                async def started():
                    while not all(marker.exists() for marker in markers):
                        await asyncio.sleep(0.01)
                try:
                    await asyncio.wait_for(started(), 3)
                finally:
                    before = asyncio.get_running_loop().time()
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    self.assertLess(asyncio.get_running_loop().time() - before, 2)
            asyncio.run(run())
            self.assertEqual(recorded[0][2], "CancelledError")
            self.assertIsNone(recorded[0][0])
            for marker in markers:
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(marker.read_text()), 0)

    def test_portfolio_records_startup_failure_after_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            recorded = []
            children = [[sys.executable, "-c", "import time; time.sleep(30)"],
                        [str(Path(tmp) / "missing-solver")]]
            with self.assertRaises(FileNotFoundError):
                asyncio.run(solver_portfolio.race(children, lambda *row: recorded.append(row)))
            winner, rows, reason = recorded[0]
            self.assertIsNone(winner)
            self.assertEqual(reason, "FileNotFoundError")
            self.assertTrue(all(row["returncode"] is not None for row in rows))

    def test_portfolio_rechecks_late_conflicting_responses(self):
        original_wait = asyncio.wait
        async def late(tasks, **kwargs):
            finished, _ = await original_wait(tasks, return_when=asyncio.ALL_COMPLETED)
            first = next(iter(finished))
            return {first}, finished - {first}
        recorded = []
        children = [[sys.executable, "-c", "print('unsat')"],
                    [sys.executable, "-c", "print('sat\\n(\\n(define-fun x () Bool true)\\n)')"]]
        with patch.object(solver_portfolio.asyncio, "wait", late):
            winner, _ = asyncio.run(solver_portfolio.race(children, lambda *row: recorded.append(row)))
        self.assertIsNone(winner)
        self.assertEqual(recorded[0][2], "conflicting responses")

    def test_capacity_run_requires_census_after_successful_execution(self):
        bare = passing_forge_log(replay.CAPACITY_MATRIX)
        complete = bare
        for name, mask in replay.matrix_sections("IndexCapacityMatrixFV").items():
            line = f"[PASS] {name} (gas: 100)"
            complete = complete.replace(line, line + f"\nLogs:\n  matrix coverage: 0x{mask:064x}")
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with patch.object(replay, "run", return_value=complete) as executed:
                self.assertEqual(replay.run_capacity_matrix(directory, ["forge", "test"], {}), complete)
            command = executed.call_args.args[2]
            self.assertEqual(command[command.index("--gas-limit") + 1], "4294967296")
            with patch.object(replay, "run", return_value=bare), self.assertRaises(RuntimeError):
                replay.run_capacity_matrix(directory, ["forge", "test"], {})

    def test_capacity_exhaustion_requires_complete_dispositions(self):
        accepted = replay.capacity_evidence()
        self.assertEqual(set(accepted), set(replay.CAPACITY_DIAGNOSTICS["ProductionAccountingFV"]))
        self.assertTrue(all(row["originalQuery"] == "uncredited" and row["histories"] == 65536
                            for row in accepted.values()))
        for signature, row in accepted.items():
            for change in (None, row | {"histories": 65535}, row | {"headroomMax": 65534},
                           row | {"originalQuery": "proved"}, row | {"suite": "unrelated"},
                           row | {"headroomMin": False}, row | {"histories": 65536.0},
                           row | {"headroomMax": "65535"}):
                result = self.refinement_results()
                if change is None:
                    result["evm"]["capacityEvidence"].pop(signature)
                else:
                    result["evm"]["capacityEvidence"][signature] = change
                with self.subTest(signature=signature, change=change), self.assertRaises(RuntimeError):
                    replay.check_production_refinements(result)

    def test_capacity_domain_cannot_drift_with_producer_and_record(self):
        accepted = replay.capacity_evidence()
        for signature, row in accepted.items():
            for fields in ({"headroomMax": 65536}, {"headroomMax": 32767, "histories": 32768},
                           {"headroomMin": 1, "histories": 65535}, {"histories": 65537},
                           {"originalQuery": "proved"}):
                changed = copy.deepcopy(accepted)
                changed[signature] = row | fields
                with patch.object(replay, "capacity_evidence", return_value=changed):
                    result = self.refinement_results()
                    self.assertEqual(result["evm"]["capacityEvidence"], changed)
                    with self.subTest(signature=signature, change=fields), self.assertRaises(RuntimeError):
                        replay.check_production_refinements(result)

    def test_capacity_definitions_cannot_shrink_with_results(self):
        for contract in ("IndexCapacityMatrixFV", "IndexedAmountCapacityMatrixFV"):
            suite = f".tooling/proof/CapacityMatrixFV.t.sol:{contract}"
            smaller = copy.deepcopy(replay.CAPACITY_MATRIX)
            smaller[suite].remove("test_headroom63()")
            with patch.object(replay, "CAPACITY_MATRIX", smaller):
                with self.subTest(contract=contract, mutation="section"), self.assertRaises(RuntimeError):
                    replay.check_production_refinements(self.refinement_results())
            for dimensions in (("test_headroom", 128, 4), ("test_headroom", 256, 2)):
                with patch.object(replay, "MATRICES", replay.MATRICES | {contract: dimensions}):
                    with self.subTest(contract=contract, mutation=dimensions), self.assertRaises(RuntimeError):
                        replay.check_production_refinements(self.refinement_results())
        for signature in replay.CAPACITY_CHECKS:
            smaller = {name: family for name, family in replay.CAPACITY_CHECKS.items() if name != signature}
            with patch.object(replay, "CAPACITY_CHECKS", smaller):
                with self.subTest(signature=signature), self.assertRaises(RuntimeError):
                    replay.check_production_refinements(self.refinement_results())

    def test_production_reports_require_every_independent_check(self):
        contract = "ProductionAccountingFV"
        expected = replay.PRODUCTION_SYMBOLIC[contract]
        names = sorted(expected)
        suite = f".tooling/proof/{contract}.t.sol:{contract}"

        def report_runner(directory, label, args, env, timeout):
            index = int(label.rsplit("-", 1)[1])
            name = names[index]
            row = dict(name=name, exitcode=0, num_models=0, num_bounded_loops=0,
                       num_paths=[expected[name], expected[name], 0])
            (directory / (label + ".json")).write_text(json.dumps(dict(exitcode=0, test_results={suite: [row]})))
            return "proof log"

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with patch.object(replay, "run", report_runner):
                data, _ = replay.run_symbolic_contract(directory, contract, expected, {})
            self.assertEqual(len(data["checkedReports"]), len(expected))
            self.assertEqual({row["name"] for row in data["test_results"][suite]}, set(expected))

        def substituted_runner(directory, label, args, env, timeout):
            report_runner(directory, label, args, env, timeout)
            path = directory / (label + ".json")
            data = json.loads(path.read_text())
            data["test_results"][suite][0]["name"] = "check_unrelated(uint16)"
            path.write_text(json.dumps(data))
            return "substituted log"

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with patch.object(replay, "run", substituted_runner), self.assertRaises(RuntimeError):
                replay.run_symbolic_contract(directory, contract, expected, {})
            self.assertFalse((directory / (contract + ".json")).exists())

    def test_production_reports_reject_a_later_failed_or_incomplete_part(self):
        contract = "ProductionAccountingFV"
        expected = replay.PRODUCTION_SYMBOLIC[contract]
        names = sorted(expected)
        suite = f".tooling/proof/{contract}.t.sol:{contract}"
        failures = {
            "failed exit": RuntimeError,
            "unknown exit": RuntimeError,
            "mistyped exit": RuntimeError,
            "duplicate rows": RuntimeError,
            "missing rows": RuntimeError,
            "missing report": FileNotFoundError,
            "process failure": subprocess.CalledProcessError,
            "process timeout": subprocess.TimeoutExpired,
        }
        for failure, exception in failures.items():
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                observed = []

                def report_runner(directory, label, args, env, timeout):
                    index = int(label.rsplit("-", 1)[1])
                    name = names[index]
                    observed.append(label)
                    row = dict(name=name, exitcode=0, num_models=0, num_bounded_loops=0,
                               num_paths=[expected[name], expected[name], 0])
                    data = dict(exitcode=0, test_results={suite: [row]})
                    path = directory / (label + ".json")
                    if index == 1:
                        if failure == "missing report":
                            return "missing report log"
                        if failure == "failed exit":
                            data["exitcode"] = 1
                        elif failure == "unknown exit":
                            data["exitcode"] = "unknown"
                        elif failure == "mistyped exit":
                            data["exitcode"] = False
                        elif failure == "duplicate rows":
                            data["test_results"][suite].append(dict(row))
                        elif failure == "missing rows":
                            data["test_results"][suite] = []
                    path.write_text(json.dumps(data))
                    if index == 1 and failure == "process failure":
                        raise subprocess.CalledProcessError(124, args)
                    if index == 1 and failure == "process timeout":
                        raise subprocess.TimeoutExpired(args, timeout)
                    return "proof log"

                with patch.object(replay, "run", report_runner), self.assertRaises(exception):
                    replay.run_symbolic_contract(directory, contract, expected, {})
                self.assertEqual(observed, [f"{contract}-00", f"{contract}-01"])
                self.assertTrue((directory / f"{contract}-00.json").exists())
                self.assertFalse((directory / (contract + ".json")).exists())

    def test_rejects_missing_metadata(self):
        with self.assertRaises(RuntimeError):
            replay.record({}, "sample", "0x6001600000")


if __name__ == "__main__":
    unittest.main()
