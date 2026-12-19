"""Check the acceptance criteria using synthetic data. No tool launches."""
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

    def test_rejects_incomplete_symbolic_runs(self):
        case = dict(name="check_sample(bool)", exitcode=0, num_models=0, num_bounded_loops=0, num_paths=[3, 2, 0])

        def check(*cases):
            tests = {".tooling/proof/Sample.t.sol:Sample": list(cases)}
            return replay.check_symbolic("Sample", dict(exitcode=0, test_results=tests), 1)

        self.assertEqual(check(case), [case["name"]])
        for change in [dict(exitcode=1), dict(num_models=1), dict(num_bounded_loops=1),
                       dict(num_paths=[3, 0, 0]), dict(num_paths=[3, 1, 1])]:
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                check(case | change)
        with self.assertRaises(RuntimeError):
            check()
        with self.assertRaises(RuntimeError):
            check(case, case)

    def test_unrestricted_diagnostics_still_require_complete_execution(self):
        case = dict(name="check_amount(uint256)", exitcode=0, num_models=0, num_bounded_loops=0,
                    num_paths=[24, 4, 0])
        data = dict(exitcode=0, test_results={".tooling/proof/Sample.t.sol:Sample": [case]})
        replay.check_symbolic("Sample", data, 1, diagnostic=True)
        with self.assertRaises(RuntimeError):
            replay.check_symbolic("Sample", data, 1)
        for paths in ([1, 0, 0], [24, 4, 1]):
            case["num_paths"] = paths
            with self.assertRaises(RuntimeError):
                replay.check_symbolic("Sample", data, 1, diagnostic=True)

    def test_rejects_skipped_or_missing_tests(self):
        log = "[PASS] example()\nRan 1 test suite: 1 tests passed, 0 failed, 0 skipped"
        replay.check_forge(log, 1)
        with self.assertRaises(RuntimeError):
            replay.check_forge(log.replace("0 skipped", "1 skipped"), 1)
        with self.assertRaises(RuntimeError):
            replay.check_forge(log, 2)

    def test_rejects_missing_metadata(self):
        with self.assertRaises(RuntimeError):
            replay.record({}, "sample", "0x6001600000")


if __name__ == "__main__":
    unittest.main()
