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
        if "error" in kwargs:
            delegate["error"] = kwargs["error"]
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

    def test_other_revert_cannot_replace_a_required_reverted_signature(self):
        required, incidental = "expectedGuard()", "differentGuard()"
        expected, other = map(evidence.selector, (required, incidental))
        ref = dict(transactionHash="tx", blockHash="block", file="trace", callPath=[])
        observed = dict(wallet=dict(reverted=ref))
        rows = {expected: dict(signature=required, evidence=observed),
                other: dict(signature=incidental, evidence={})}
        qualified = {expected: ("main", "direct", ref), other: ("main", "direct", ref)}
        with patch.object(evidence, "REVERTED_SIGNATURES", (required,)):
            self.assertEqual(evidence._required_reversions({"selectors": rows}, qualified), {expected: ("wallet", ref)})
            rows[expected]["evidence"], rows[other]["evidence"] = {}, observed
            with self.assertRaisesRegex(ValueError, "required post-cut selector reversion missing"):
                evidence._required_reversions({"selectors": rows}, qualified)
            rows[expected]["evidence"] = {"installation": {"reverted": ref}}
            with self.assertRaisesRegex(ValueError, "required post-cut selector reversion missing"):
                evidence._required_reversions({"selectors": rows}, qualified)

    def test_rehearsal_retains_each_reverting_signature_and_adds_twenty_three_distinct_writes(self):
        retained = set(evidence.RETAINED_REVERTED_SIGNATURES)
        retries = set(evidence.RETRY_REVERTED_SIGNATURES)
        self.assertEqual((len(retained), len(retries), len(retained | retries)), (62, 23, 85))
        self.assertEqual(len({evidence.selector(signature) for signature in retained | retries}), 85)
        self.assertLessEqual({
            "transferFrom(address,address,uint256)",
            "createAndStake(uint256,address,address[])",
            "flashLoan(uint256,uint256,address,bytes)",
            "rebalanceLiquidity(uint256,bytes32,(int24,int24,uint128,uint256,uint256,uint256,uint256,uint256))",
        }, retries)
        self.assertIn("validateBasketPool(bytes32,uint8,address)", retained)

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


def qualified_fixture(root, original, simulated, anchor):
    """Create a complete ledger with independent ABI declarations and receipt witnesses."""
    diamond, owner = original["diamond"].lower(), original["owner"].lower()
    cut_height = simulated["forkBlock"] + 1
    installers = {evidence.selector(signature): (case, signature, evidence.selector(error))
                  for case, signature, error in evidence.INSTALLERS}
    from eth_abi import encode
    from phase_two_pin import CONVERSION_EXECUTION_STATE, READ_SELECTOR_COUNT

    execution_state = evidence.selector(CONVERSION_EXECUTION_STATE)
    by_artifact = {}
    read_slots = READ_SELECTOR_COUNT - 1
    for index, (label, facet) in enumerate(simulated["contracts"].items(), 1):
        if not label.startswith("facet-"):
            continue
        facet["address"] = f"0x{index + 1_000:040x}"
        for selected in facet["selectors"]:
            if selected == execution_state:
                signature, mutability = CONVERSION_EXECUTION_STATE, "view"
            else:
                signature = installers.get(selected, (None, f"example{selected[2:]}()", None))[1]
                mutability = "view" if selected not in installers and read_slots else "nonpayable"
                read_slots -= mutability == "view"
            by_artifact.setdefault(facet["artifact"], []).append((selected, signature, mutability))
    artifacts = {}
    for name, members in by_artifact.items():
        functions = []
        for selected, signature, mutability in members:
            function, args = signature.removesuffix(")").split("(")
            outputs = [dict(type="uint256")] if mutability == "view" else []
            if selected == execution_state:
                outputs = [dict(type="uint8"), dict(type="address[]")]
            functions.append(dict(type="function", name=function, stateMutability=mutability,
                                  inputs=[dict(type=kind) for kind in args.split(",") if kind], outputs=outputs))
        artifact = dict(methodIdentifiers={signature: selected[2:] for selected, signature, _ in members},
                        abi=functions)
        path = root / "contracts" / name / "artifact.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(artifact))
        artifacts[name] = artifact
    rows = evidence.inventory(root, simulated, original)

    def transaction(index, calldata, error=None, facet=None, safe=False):
        tx_hash, block_hash = f"0x{index:064x}", f"0x{index + 1_000:064x}"
        block = dict(hash=block_hash, number=hex(cut_height + index - 1), transactions=[tx_hash])
        status = "0x0" if error else "0x1"
        target = owner if safe else diamond
        sender = "0x" + "aa" * 20
        payload = evidence.selector(
            "execTransaction(address,uint256,bytes,uint8,uint256,uint256,uint256,address,address,bytes)") if safe else calldata
        receipt = {"transactionHash": tx_hash, "blockHash": block_hash, "blockNumber": block["number"],
                   "status": status, "to": target, "from": sender, "logs": []}
        tx = {"hash": tx_hash, "blockHash": block_hash, "blockNumber": block["number"], "input": payload,
              "to": target, "from": sender, "value": "0x0"}
        delegate = [dict(type="DELEGATECALL", to=facet, input=calldata)] if facet else []
        diamond_call = {"type": "CALL", "from": owner if safe else sender, "to": diamond,
                        "input": calldata, "value": "0x0", "calls": delegate}
        trace = ({"type": "CALL", "from": sender, "to": owner, "input": payload, "value": "0x0", "calls": [diamond_call]}
                 if safe else diamond_call)
        if error:
            trace.update(error="reverted", output=error)
            diamond_call.update(error="reverted", output=error)
            delegate[0].update(error="reverted", output=error)
        return dict(receipt=receipt, transaction=tx, trace=trace, block=block)

    cut = transaction(1, evidence.selector("diamondCut((address,uint8,bytes4[])[],address,bytes)"), safe=True)
    cut_receipt = cut["receipt"]
    cut["row"] = dict(case="upgrade-cut", blockHash=cut_receipt["blockHash"], callPath=[0],
                      transactionHash=cut_receipt["transactionHash"])
    witnesses = dict(cut=cut, observations={}, rejections={})
    for index, (selected, item) in enumerate(rows.items(), 2):
        observations = item["evidence"]["main"] = {}
        if item["mutability"] == "view":
            block = {"hash": anchor["hash"], "number": anchor["number"]}
            reference = dict(file="observed-views.jsonl", line=index, blockHash=block["hash"])
            observations["read"] = reference
            calldata, result = selected, "0x" + "00" * 31 + "01"
            if selected == execution_state:
                calldata += encode(["uint256"], [7]).hex()
                result = "0x" + encode(["uint8", "address[]"], [0, ["0x" + "66" * 20]]).hex()
            row = dict(request=dict(to=diamond, data=calldata), to=diamond, selector=selected,
                       result=result, status="0x1", blockNumber=block["number"], blockHash=block["hash"])
            sample = dict(row=row, block=block)
        else:
            case, signature, error = installers.get(selected, (None, None, None))
            payload = selected + ("00" * 31 + "01") * signature.count("address") if case else selected
            sample = transaction(index, payload, error, item["facetAddress"], safe=bool(case))
            receipt = sample["receipt"]
            file = f'execution/{receipt["blockHash"]}-{receipt["transactionHash"]}-trace.json'
            reference = dict(file=file, transactionHash=receipt["transactionHash"],
                             blockHash=receipt["blockHash"], callPath=[0] if case else [])
            observations["reverted" if case else "direct"] = reference
            if case:
                reference["case"] = case
                row = dict(case=case, status="0x0", selector=selected, to=diamond, sender=owner,
                           calldata=payload, traceFile=file, callPath=[0], expectedError=error,
                           blockNumber=receipt["blockNumber"], blockHash=receipt["blockHash"],
                           transactionHash=receipt["transactionHash"], requiredState=list(evidence.FIELDS))
                state = {field: {"retained": True} for field in evidence.FIELDS}
                state["topology"]["owner"] = owner
                witnesses["rejections"][case] = dict(row=row, state=dict(before=state, after=state.copy()))
        witnesses["observations"][evidence._witness_key("main", reference)] = sample
    coverage = dict(forkBlock=simulated["forkBlock"], forkBlockHash=simulated["forkBlockHash"], diamond=diamond,
                    cutTransactionHash=cut_receipt["transactionHash"], sourceCommit=simulated["sourceCommit"],
                    selectors=rows, postUpgradeBlock=anchor, counts=evidence.totals(rows))
    return coverage, witnesses, artifacts
