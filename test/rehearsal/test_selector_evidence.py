"""The installed ABI is the denominator. Only evidence from the matching fork counts."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"))
import selector_evidence as evidence


class SelectorEvidenceTests(unittest.TestCase):
    diamond = "0x" + "11" * 20
    facet = "0x" + "22" * 20
    target = "0x" + "33" * 20
    write, read = "0x12345678", "0x11112222"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.rows = {
            self.write: dict(facetAddress=self.facet, mutability="nonpayable", origin="existing", evidence={}),
            self.read: dict(facetAddress=self.facet, mutability="view", origin="new", evidence={}),
        }
        self.cut = dict(blockNumber="0x10", transactionHash="cut")
        self.obs = evidence.Observations(self.diamond, self.rows, self.cut)
        self.receipt = dict(blockNumber="0x11", transactionHash="mined", blockHash="block")

    def call(self, key, **kwargs):
        delegate = dict(to=self.facet, input=key, type="DELEGATECALL")
        return dict(to=self.diamond, input=key, type="CALL", calls=[delegate]) | kwargs

    def counts(self):
        return evidence.totals(self.rows)

    def test_pre_cut_rolled_back_and_foreign_calls_do_not_count(self):
        call = self.call(self.write)
        self.obs.transaction(self.receipt | dict(blockNumber="0x0f"), call, "main", "early")
        self.obs.transaction(self.receipt | self.cut, call, "main", "upgrade")
        self.obs.transaction(self.receipt, self.call(self.write, to=self.target), "main", "other")
        self.obs.transaction(self.receipt, self.call(self.write, type="DELEGATECALL"), "main", "dispatch")
        parent = dict(type="CALL", to=self.target, error="revert", calls=[call])
        self.obs.transaction(self.receipt, parent, "main", "rolled-back")
        self.assertEqual(self.counts()["unobserved"], 2)
        self.assertEqual(self.counts()["reverted"], 0)
        with self.assertRaisesRegex(ValueError, "predates"):
            self.obs.transaction(self.receipt | dict(blockNumber="0xf"), call, "wallet", "early")

    def test_nested_revert_direct_success_and_trace_path(self):
        nested = self.call(self.write, error="revert")
        self.obs.transaction(self.receipt, dict(type="CALL", to=self.target, calls=[nested]), "wallet", "trace")
        self.assertEqual(self.counts()["revertOnly"], 1)
        self.assertEqual(self.counts()["successfulWrites"], 0)
        self.assertEqual(self.rows[self.write]["evidence"]["wallet"]["reverted"]["callPath"], [0])
        self.obs.transaction(self.receipt, self.call(self.write), "main", "successful")
        self.assertEqual(self.counts()["successfulWrites"], 1)
        self.assertEqual(self.counts()["revertedWrites"], 1)
        self.assertEqual(self.counts()["revertOnly"], 0)

    def test_supplementary_transactions_are_distinguishable(self):
        parent = dict(type="CALL", to=self.target, calls=[self.call(self.read, type="STATICCALL")])
        self.obs.transaction(self.receipt, parent, "morpho", "trace")
        self.obs.transaction(self.receipt, self.call(self.write), "conversion", "trace")
        self.assertEqual(self.counts()["primarySuccessful"], 0)
        self.assertEqual(self.counts()["successful"], 2)
        self.assertEqual(self.counts()["successfulNew"], 1)
        self.obs.transaction(self.receipt, parent, "main", "trace")
        self.assertEqual(self.counts()["primarySuccessful"], 1)
        self.assertEqual(self.counts()["successful"], 2)

    def test_missing_or_misrouted_dispatch_does_not_qualify(self):
        for children in ([], [dict(to=self.target, input=self.write, type="DELEGATECALL")],
                         [dict(to=self.facet, input=self.read, type="DELEGATECALL")]):
            with self.assertRaisesRegex(ValueError, "unexpected facet"):
                self.obs.transaction(self.receipt, self.call(self.write, calls=children), "wallet", "trace")

    def test_standalone_read_must_match_block_and_cannot_qualify_a_write(self):
        block = dict(hash="block", number="0x11")
        (self.root / "block.json").write_text(json.dumps(block))
        def row(key):
            return json.dumps(dict(to=self.diamond, selector=key, request=dict(to=self.diamond, data=key),
                                   result="0x01", status="0x1", blockNumber="0x11", blockHash="block",
                                   blockFile="block.json"))
        journal = self.root / "observed-views.jsonl"
        journal.write_text(row(self.read) + "\n" + row(self.write) + "\n")
        self.obs.views(self.root, "wallet", "wallet-cases/edges/")
        self.assertEqual(self.counts()["successfulReads"], 1)
        self.assertEqual(self.counts()["successfulWrites"], 0)
        (self.root / "block.json").write_text(json.dumps(block | dict(hash="wrong")))
        with self.assertRaisesRegex(ValueError, "block mismatch"):
            self.obs.views(self.root, "wallet", "")

    def test_inventory_uses_installed_overload_and_ignores_uninstalled_abi(self):
        methods = {"rate(uint256)": self.read[2:], "rate(address)": self.write[2:], "unused()": "99999999"}
        abi = [dict(type="function", name="rate", inputs=[dict(name="x", type=kind)], stateMutability=mut)
               for kind, mut in [("address", "nonpayable"), ("uint256", "view")]]
        artifact = self.root / "contracts/Rates/artifact.json"
        artifact.parent.mkdir(parents=True)
        artifact.write_text(json.dumps(dict(abi=abi, methodIdentifiers=methods)))
        facet = dict(artifact="Rates", address=self.facet, selectors=[self.read, self.write])
        old = dict(facets=[dict(selectors=[self.write])])
        with patch.object(evidence, "SELECTOR_COUNT", 2):
            rows = evidence.inventory(self.root, dict(contracts={"facet-Rates": facet}), old)
        self.assertEqual(set(rows), set(self.rows))
        self.assertEqual(rows[self.read]["signature"], "rate(uint256)")
        self.assertEqual(rows[self.write]["mutability"], "nonpayable")
        self.assertEqual(rows[self.read]["origin"], "new")
