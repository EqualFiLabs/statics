"""Exercise the coverage CLI with fabricated LCOV and Git revisions."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


SCRIPT = Path(__file__).resolve().parents[2] / "scripts/phase-two-rehearsal/compare-branch-coverage.py"
VAULT = "src/Vault.sol"
REWARDS = "src/Rewards.sol"


def record(path, *branches):
    hits = sum(row.rsplit(",", 1)[-1] not in ("0", "-") for row in branches)
    return "\n".join([
        "TN:", f"SF:{path}", *(f"BRDA:{row}" for row in branches),
        f"BRF:{len(branches)}", f"BRH:{hits}", "end_of_record", "",
    ])


class BranchCoverageReportTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.git("init", "-q")
        for name in (VAULT, REWARDS, "src/Retired.sol"):
            source = self.root / name
            source.parent.mkdir(exist_ok=True)
            source.write_text("pragma solidity ^0.8.33;\n")
        self.baseline = self.commit()
        self.baseline_report = self.root / "baseline.info"
        self.head_report = self.root / "head.info"
        self.measurement = record(VAULT, "11,0,0,1")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", f"core.hooksPath={self.root}",
             "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
             "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
            cwd=self.root, text=True,
        ).strip()

    def commit(self):
        self.git("add", "src")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def cli(self, baseline, head, *options, revision=None, with_revisions=True):
        self.baseline_report.write_text(baseline)
        if head is not None:
            self.head_report.write_text(head)
        args = [sys.executable, str(SCRIPT), str(self.baseline_report), str(self.head_report), *options]
        if with_revisions:
            args.extend(["--baseline-revision", self.baseline, "--head-revision", revision or self.baseline])
        return subprocess.run(args, cwd=self.root, text=True, capture_output=True)

    def test_detects_lost_arm_even_when_totals_stay_equal(self):
        before = record(VAULT, "11,0,0,2", "11,1,0,-") + record("script/Fork.s.sol", "11,0,0,1")
        after = record(VAULT, "11,0,0,0", "11,1,0,3") + record("script/Fork.s.sol", "11,0,0,0")
        result = self.cli(before, after)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Total src/\t1/2 hit\t1/2 hit", result.stdout)
        self.assertIn("LOSS src/Vault.sol:11 (block 0, arm 0)", result.stdout)
        self.assertIn("Lost arms: 1. Gained arms: 1. Review items: 0.", result.stdout)
        self.assertNotIn("Fork.s.sol", result.stdout)

    def test_preserves_branchless_records_and_normalizes_absolute_paths(self):
        before = self.measurement + record(REWARDS)
        after = record("/head/checkout/src/Vault.sol", "11,0,0,5") + record("/head/checkout/src/Rewards.sol")
        result = self.cli(before, after, "--head-root", "/head/checkout")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"{REWARDS}\t0 hit, 0 missed\t0 hit, 0 missed", result.stdout)

    def test_missing_measurement_requires_review(self):
        result = self.cli(self.measurement + record(REWARDS, "1,0,0,4"), self.measurement)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn(f"REVIEW {REWARDS}: head measurement missing", result.stdout)

    def test_changed_source_or_map_requires_review(self):
        (self.root / VAULT).write_text("pragma solidity ^0.8.33;\n// Changed source\n")
        (self.root / "src/Retired.sol").unlink()
        (self.root / "src/New.sol").write_text("pragma solidity ^0.8.33;\n")
        revision = self.commit()
        before = self.measurement + record(REWARDS, "1,0,0,4") + record("src/Retired.sol")
        after = record(VAULT, "11,0,0,0") + record(REWARDS, "2,0,0,0")
        result = self.cli(before, after, revision=revision)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn(f"REVIEW {VAULT}: production source changed", result.stdout)
        self.assertIn(f"REVIEW {REWARDS}: branch map changed", result.stdout)
        self.assertIn("REVIEW src/New.sol: production source added, no measurement in either report", result.stdout)
        self.assertIn("REVIEW src/Retired.sol: production source removed, head measurement missing", result.stdout)
        self.assertNotIn("LOSS", result.stdout)

    def test_provisional_matches_require_review(self):
        result = self.cli(self.measurement, record(VAULT, "11,0,0,-"), with_revisions=False)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("REVIEW: Supply both Git revisions", result.stdout)
        self.assertIn("POSSIBLE LOSS src/Vault.sol:11 (block 0, arm 0)", result.stdout)

    def test_rejects_invalid_reports(self):
        for malformed, message in (
            ("", "no branch arms"),
            (record("script/Fork.s.sol", "1,0,0,2"), "no branch arms"),
            (self.measurement + record("other/Vault.sol"), "out-of-scope source"),
            (record("src/Liq/../Vault.sol", "11,0,0,1"), "invalid source path"),
            (record("/wrong/src/Vault.sol", "11,0,0,1"), "matching report root"),
            (self.measurement + record("./src/Vault.sol"), "duplicate source record"),
            (record(VAULT, "11,0,0,1", "11,0,0,-"), "duplicate branch arm"),
            (record(VAULT, "11,0,0,maybe"), "invalid BRDA row"),
            (self.measurement.replace("BRH:1", "BRH:0"), "summaries must match"),
            (self.measurement.replace("end_of_record", ""), "incomplete source record"),
            (record("src/Absent.sol", "11,0,0,1"), "sources absent from its revision"),
        ):
            with self.subTest(message=message):
                result = self.cli(self.measurement, malformed)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(message, result.stderr)

    def test_rejects_missing_report(self):
        result = self.cli(self.measurement, None)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("No such file or directory", result.stderr)


if __name__ == "__main__":
    unittest.main()
