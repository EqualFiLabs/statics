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


def mined(number, target, failed=False):
    block = header(number + 1)
    tx_hash = f"0x{number:064x}"
    sender, payload = address(4), "0x12345678"
    identity = dict(blockHash=block["hash"], blockNumber=block["number"], transactionIndex="0x0",
                    to=target, **{"from": sender})
    receipt = dict(identity, transactionHash=tx_hash, status="0x0" if failed else "0x1", logs=[], gasUsed="0x5208",
                   contractAddress=address(5) if target is None else None)
    trace = {"from": sender, "to": target or receipt["contractAddress"], "input": payload,
             "type": "CREATE" if target is None else "CALL", "gasUsed": "0x5208", "value": "0x0"}
    if failed:
        trace.update(error="execution reverted", output="0x12345678")
    return {"receipt": receipt, "tx": {"from": sender, "to": target, "data": payload}, "trace": trace,
            "transaction": dict(identity, hash=tx_hash, input=payload, value="0x0"),
            "block": dict(block, transactions=[tx_hash])}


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
            failed = seq == len(kinds)
            row = {
                "sequence": seq,
                "kind": kind,
                **mined(seq, to, failed),
                "expected": "ConversionExpired()" if failed else None,
                "actual": "0x12345678" if failed else "",
            }
            (directory / f"{seq:05}.json").write_text(json.dumps(row))
        self._write_view(directory, header(2))
        return market, {
            "startBlock": header(1),
            "endBlock": header(6),
            "receipts": 5,
            "reverted": 1,
            "checks": 6,
            "actions": dict.fromkeys(kinds, 1),
            "expectedErrors": {"router-buy": 1},
        }

    def _write_view(self, directory, block):
        self.view = dict(scenario=directory.name, status="0x1", to=self.core, selector="0x12345678", result="0x00",
                         request={"to": self.core, "data": "0x12345678"}, blockHash=block["hash"],
                         blockNumber=block["number"], blockFile=f"view-blocks/{block['hash']}.json")
        self.view_path = directory / "observed-views.jsonl"
        self.view_block_path = directory / self.view["blockFile"]
        self.view_block_path.parent.mkdir(exist_ok=True)
        self.view_block_path.write_text(json.dumps(block))
        self.view_path.write_text(json.dumps(self.view) + "\n")

    def _write_assets(self):
        market = {"core": self.core, "quote": address(2)}
        directory = self.root / "assets"
        directory.mkdir()
        funding_path = directory / "funding.json"
        funding_path.write_text(json.dumps(mined(1, market["quote"])))
        launch, topic = evidence.LEAF_CASES["assets"]
        share = address(5)
        row = mined(2, self.core)
        row["receipt"]["logs"] = [{
            "address": self.core, "topics": [topic, "0x" + "00" * 32, "0x" + "00" * 12 + share[2:]],
        }]
        (directory / f"01-{launch}.json").write_text(json.dumps(row | {"name": launch}))
        for sequence, (name, error) in enumerate(evidence.LEAF_REVERTS["assets"].items(), 2):
            row = mined(sequence + 1, self.core, failed=True)
            row["trace"]["output"] = error
            (directory / f"{sequence:02}-{name}.json").write_text(json.dumps(row | {"name": name}))
        self._write_view(directory, header(2))
        return market, funding_path, {
            "startBlock": header(1),
            "endBlock": header(5),
            "receipts": 3,
            "reverted": 2,
            "basketId": 0,
            "share": share,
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
            ("status", "0x1", "trace status"),
            ("blockHash", "0x" + "4" * 64, "block mismatch"),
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

    def test_success_trace_binds_calldata_target_status_and_transaction(self):
        row = mined(1, self.core)
        evidence._check_mined(row)
        edits = (
            ("trace", "input", "0x00", "calldata"),
            ("trace", "to", address(8), "call target"),
            ("trace", "error", "execution reverted", "trace status"),
            ("trace", "value", "0x1", "value mismatch"),
            ("trace", "gasUsed", "0x5209", "gas used mismatch"),
            ("transaction", "hash", header(9)["hash"], "transaction hash"),
            ("block", "transactions", [], "absent from block"),
        )
        for artifact, key, value, message in edits:
            with self.subTest(artifact=artifact, key=key):
                changed = copy.deepcopy(row)
                changed[artifact][key] = value
                with self.assertRaisesRegex(ValueError, message):
                    evidence._check_mined(changed)

    def test_creation_trace_binds_deployed_contract(self):
        row = mined(1, None)
        evidence._check_mined(row)
        row["trace"]["to"] = address(8)
        with self.assertRaisesRegex(ValueError, "creation target"):
            evidence._check_mined(row)

    def test_view_result_and_header_contribute_to_digest(self):
        market, report = self._write_edges()
        wallet = evidence._Evidence(self.root)
        evidence._check_case_rows(wallet, "edges", report, market)
        first = wallet.digest()
        self.view_path.write_text(json.dumps(self.view | {"result": "0x01"}) + "\n")
        evidence._check_case_rows(wallet, "edges", report, market)
        second = wallet.digest()
        self.assertNotEqual(first, second)
        self.view_block_path.write_text(self.view_block_path.read_text() + "\n")
        evidence._check_case_rows(wallet, "edges", report, market)
        self.assertNotEqual(second, wallet.digest())

    def test_rejects_views_on_other_targets_or_blocks_and_duplicate_selectors(self):
        market, report = self._write_edges()
        wallet = evidence._Evidence(self.root)
        for changes, message in (
            ({"status": "0x0"}, "successful"),
            ({"to": address(9)}, "Diamond"),
            ({"blockHash": header(9)["hash"]}, "block differs"),
            ({"blockNumber": "0x0"}, "block differs"),
            ({"request": {"to": self.core, "data": "0x98765432"}}, "calldata mismatch"),
            ({"result": "0x?"}, "view result"),
        ):
            with self.subTest(changes=changes):
                self.view_path.write_text(json.dumps(self.view | changes) + "\n")
                with self.assertRaisesRegex(ValueError, message):
                    evidence._check_case_rows(wallet, "edges", report, market)
        self.view_path.write_text((json.dumps(self.view) + "\n") * 2)
        with self.assertRaisesRegex(ValueError, "duplicate wallet view selector"):
            evidence._check_case_rows(wallet, "edges", report, market)

    def test_rejects_missing_receipt_and_inconsistent_action_partition(self):
        market, report = self._write_edges()
        wallet = evidence._Evidence(self.root)
        report["actions"]["router-buy"] += 1
        with self.assertRaisesRegex(ValueError, "partition"):
            evidence._check_case_rows(wallet, "edges", report, market)
        (self.root / "edges/00001.json").unlink()
        with self.assertRaisesRegex(ValueError, "count differs"):
            evidence._check_case_rows(wallet, "edges", report, market)

    def test_asset_view_cannot_conflict_with_funding_block(self):
        market, funding_path, report = self._write_assets()
        wallet = evidence._Evidence(self.root)
        evidence._check_case_rows(wallet, "assets", report, market)
        self._write_view(funding_path.parent, header(2) | {"hash": header(20)["hash"]})
        with self.assertRaisesRegex(ValueError, "wallet view block differs from its branch"):
            evidence._check_case_rows(wallet, "assets", report, market)

    def test_asset_funding_must_follow_opening_and_precede_numbered_receipts(self):
        market, funding_path, report = self._write_assets()
        wallet = evidence._Evidence(self.root)
        for number, error in ((0, "funding after its opening block"), (3, "duplicate or unordered receipt")):
            with self.subTest(number=number):
                funding_path.write_text(json.dumps(mined(number, market["quote"])))
                with self.assertRaisesRegex(ValueError, error):
                    evidence._check_case_rows(wallet, "assets", report, market)
