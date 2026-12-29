"""Check wallet evidence binding and receipt partitioning without a fork."""

import copy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

HELPERS = Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"
sys.path.insert(0, str(HELPERS))
import wallet_evidence as evidence


def address(number):
    return f"0x{number:040x}"


def header(number):
    return {"number": hex(number), "hash": f"0x{number:064x}"}


class WalletEvidenceTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.core = address(1)
        self.summary = {
            "core": self.core,
            "postUpgradeBlock": header(1),
            "sha256": "f" * 64,
            "cases": {
                case: {"receipts": count, "reverted": 1}
                for case, count in evidence.MIN_RECEIPTS.items()
            },
        }

    def test_valid_summary_and_exact_case_partition(self):
        evidence.validate_wallet_summary(self.summary, self.core)
        missing = copy.deepcopy(self.summary)
        del missing["cases"]["assets"]
        extra = copy.deepcopy(self.summary)
        extra["cases"]["other"] = extra["cases"]["assets"]
        for summary in (missing, extra):
            with self.assertRaisesRegex(ValueError, "partition"):
                evidence.validate_wallet_summary(summary, self.core)

    def test_rejects_wrong_diamond_and_incomplete_evidence(self):
        with self.assertRaisesRegex(ValueError, "original Diamond"):
            evidence.validate_wallet_summary(self.summary, address(2))
        with self.assertRaisesRegex(ValueError, "original Diamond"):
            evidence.check_wallet_cases(self.root, {"diamond": address(2)}, {"diamond": self.core})
        with self.assertRaisesRegex(ValueError, "missing wallet evidence: isolation"):
            evidence.check_wallet_cases(self.root, {"diamond": self.core}, {"diamond": self.core})

    def test_rejects_boolean_or_short_walk_counts_and_noncanonical_digest(self):
        for key, value in (("receipts", 511), ("receipts", True), ("reverted", 512), ("reverted", 0)):
            with self.subTest(key=key, value=value):
                summary = copy.deepcopy(self.summary)
                summary["cases"]["walk-11480"][key] = value
                with self.assertRaisesRegex(ValueError, "counts"):
                    evidence.validate_wallet_summary(summary, self.core)
        self.summary["sha256"] = "F" * 64
        with self.assertRaisesRegex(ValueError, "digest"):
            evidence.validate_wallet_summary(self.summary, self.core)

    def _write_edges(self):
        market = {"core": self.core, "router": address(2), "zap": address(3)}
        directory = self.root / "edges"
        directory.mkdir()
        kinds = ["router-buy", "router-sell", "zap-buy", "zap-sell", "router-buy"]
        for seq, kind in enumerate(kinds, 1):
            to = market[kind.split("-")[0]]
            block = header(seq + 1)
            failed = seq == len(kinds)
            receipt = {
                "transactionHash": f"0x{seq:064x}",
                "blockNumber": block["number"],
                "blockHash": block["hash"],
                "status": "0x0" if failed else "0x1",
                "from": address(4),
                "to": to,
                "logs": [],
            }
            row = {
                "sequence": seq,
                "kind": kind,
                "receipt": receipt,
                "tx": {"from": receipt["from"], "to": to},
                "expected": "ConversionExpired()" if failed else None,
                "actual": "0x12345678" if failed else "",
            }
            if failed:
                row["trace"] = {"error": "execution reverted", "output": row["actual"]}
            (directory / f"{seq:05}.json").write_text(json.dumps(row))
        return market, {
            "startBlock": header(1),
            "endBlock": header(6),
            "receipts": 5,
            "reverted": 1,
            "checks": 6,
            "actions": dict.fromkeys(kinds, 1),
            "expectedErrors": {"router-buy": 1},
        }

    def test_rejects_tampered_receipts_and_candidate_route(self):
        market, report = self._write_edges()
        wallet = evidence._Evidence(self.root)
        evidence._check_case_rows(wallet, "edges", report, market)
        digest = wallet.digest()
        last = self.root / "edges/00005.json"
        original = json.loads(last.read_text())
        for key, value, message in (
            ("transactionHash", "0x" + "0" * 63 + "1", "duplicate"),
            ("status", "0x1", "expected revert"),
            ("blockHash", "0x" + "4" * 64, "end block"),
        ):
            with self.subTest(key=key):
                row = copy.deepcopy(original)
                row["receipt"][key] = value
                last.write_text(json.dumps(row))
                with self.assertRaisesRegex(ValueError, message):
                    evidence._check_case_rows(wallet, "edges", report, market)
        last.write_text(json.dumps(original) + "\n")
        evidence._check_case_rows(wallet, "edges", report, market)
        self.assertNotEqual(wallet.digest(), digest)
        with self.assertRaisesRegex(ValueError, "candidate conversion role"):
            evidence._check_case_rows(wallet, "edges", report, market | {"router": address(8)})

    def test_rejects_missing_receipt_and_inconsistent_action_partition(self):
        market, report = self._write_edges()
        wallet = evidence._Evidence(self.root)
        report["actions"]["router-buy"] += 1
        with self.assertRaisesRegex(ValueError, "partition"):
            evidence._check_case_rows(wallet, "edges", report, market)
        (self.root / "edges/00001.json").unlink()
        with self.assertRaisesRegex(ValueError, "count differs"):
            evidence._check_case_rows(wallet, "edges", report, market)
