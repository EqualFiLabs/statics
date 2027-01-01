"""Reject semantically weakened portable fork evidence without a chain connection."""

from copy import deepcopy
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from eth_abi import encode

HELPERS = Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"
sys.path.insert(0, str(HELPERS))
import outcome_evidence as evidence
import outcome_properties as properties
import outcome_retries as retries
import outcome_validation as validation
from credit_evidence import REAL_POOL_MANAGER
from native_lifecycle import CLAIM_TRANSFER, HOOK_POL_SETTLED, POL_SETTLED
from phase_two_runtime import SWAP_LEG, ZERO


def payload(signature, *args):
    return evidence.selector(signature) + encode(validation.signature_types(signature), args).hex()


def event(emitter, signature, indexed, values):
    def word(value):
        return "0x" + value.removeprefix("0x").zfill(64)
    return dict(address=emitter,
                topics=["0x" + evidence.keccak(signature.encode()).hex(), *map(word, indexed)],
                data="0x" + encode(["uint256"] * len(values), values).hex())


class OutcomeEvidenceTest(unittest.TestCase):
    diamond, actor, asset = ("0x" + f"{n:040x}" for n in (1, 2, 3))

    def test_outcome_modules_import_from_a_fresh_process(self):
        script = """
import sys
sys.path.insert(0, sys.argv[1])
import outcome_validation
import outcome_retries
import outcome_evidence
outcome_evidence.main_cases()
"""
        with TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-B", "-c", script, str(HELPERS)], cwd=directory,
                                    capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_named_outcome_requires_the_declared_case_and_mined_evidence(self):
        signature, error = "action(uint256)", "Denied(uint256)"
        cases = {"reject": (signature, error)}
        selected = evidence.selector(signature)
        facet = "0x" + "11" * 20
        coverage = dict(diamond=self.diamond, sourceCommit="commit", forkBlock=4, forkBlockHash="fork",
                        cutTransactionHash="cut", postUpgradeBlock=dict(number="0x8", hash="anchor"))
        coverage["selectors"] = {selected: dict(signature=signature, mutability="nonpayable", facetAddress=facet)}
        output = payload(error, 7)
        data = payload(signature, 7)
        trace = dict(type="CALL", to=self.diamond, input=data, value="0x0", output=output, error="reverted",
                     calls=[dict(type="DELEGATECALL", to=facet, input=data, error="reverted", output=output)],
                     **{"from": self.actor})
        receipt = dict(transactionHash="tx", status="0x0", blockNumber="0x9", blockHash="block", logs=[],
                       to=self.diamond, **{"from": self.actor})
        tx = dict(hash="tx", blockNumber="0x9", blockHash="block", to=self.diamond, input=data, value="0x0",
                  **{"from": self.actor})
        row = dict(case="reject", callPath=[], selector=selected, calldata=data, sender=self.actor, to=self.diamond,
                   status="0x0", transactionHash="tx", traceFile="trace.json", blockNumber="0x9", blockHash="block",
                   exactError=True, expectedError=output, requiredState=[*evidence.FIELDS, "caseState"])
        snapshot = {field: {"book": 1} for field in row["requiredState"]}
        sample = dict(receipt=receipt, transaction=tx, trace=trace,
                      block=dict(hash="block", number="0x9", transactions=["tx"]))
        observed = {"main:trace.json:0": sample}
        expected = {"binding": {k: v for k, v in coverage.items() if k != "selectors"},
                    "main": {"reject": dict(row=row, state=dict(before=snapshot, after=deepcopy(snapshot)))},
                    "transactions": observed, "roles": {}, "wallet": {}, "credit": {}, "propertyMap": []}
        checked = {"contracts": {artifact: {"address": self.asset} for artifact in evidence.CANDIDATE_ROLES.values()}}
        original = dict(diamond=self.diamond, legacyHook=self.actor)
        witnesses = dict(cut={"receipt": {"blockNumber": "0x7"}}, observations={})

        with patch.object(evidence, "main_cases", return_value=(cases, {}, {"reject"}, {})), \
                patch.object(evidence, "WALLET_CASES", {}), patch.object(evidence, "CREDIT_CASES", {}), \
                patch.object(evidence, "property_map", return_value=[]), \
                patch.object(evidence, "_check_main_recoveries"), patch.object(evidence, "_check_wallet_recoveries"):
            def validate(bundle):
                return evidence.validate_outcomes(bundle, checked, original, coverage, witnesses)

            self.assertEqual(validate(expected), {"mainReverted": 1})
            for path, field, value, message in (
                (("main",), "reject", None, "named main outcomes"),
                (("main", "reject", "row"), "case", "unrelated", "outcome label"),
                (("main", "reject", "row"), "to", self.actor, "outcome target"),
                (("main", "reject", "row"), "selector", "0xdeadbeef", "outcome target"),
                (("main", "reject", "row"), "exactError", False, "rollback requirements"),
                (("main", "reject", "row"), "expectedError", payload(error, 8), "wrong EVM revert data"),
                (("main", "reject", "state", "after"), "caseState", {}, "rollback state"),
                (("transactions",), "main:trace.json:0", None, "named outcome witness missing"),
                (("transactions", "main:trace.json:0"), "receipt", None, "missing or malformed outcome receipt"),
                (("transactions", "main:trace.json:0"), "receipt", [], "missing or malformed outcome receipt"),
                (("transactions", "main:trace.json:0", "receipt"), "logs", {}, "missing or malformed outcome receipt"),
                (("transactions", "main:trace.json:0", "receipt"), "status", "ok", "missing or malformed outcome receipt"),
                (("transactions", "main:trace.json:0", "receipt"), "transactionHash", "other", "transaction binding drift"),
                (("transactions", "main:trace.json:0", "trace"), "output", "0xdeadbeef", "wrong typed outcome"),
            ):
                bundle = deepcopy(expected)
                destination = bundle
                for step in path:
                    destination = destination[step]
                if value is None:
                    del destination[field]
                else:
                    destination[field] = value
                with self.subTest(path=path, field=field), self.assertRaisesRegex(ValueError, message):
                    validate(bundle)
            weakened = deepcopy(expected)
            weakened["main"]["reject"]["state"]["before"]["caseState"] = {}
            weakened["main"]["reject"]["state"]["after"]["caseState"] = {}
            with self.assertRaisesRegex(ValueError, "financial observations empty"):
                validate(weakened)

    def test_late_reward_revert_needs_both_claim_delegates_before_allocator(self):
        error = payload("GaugeAllocatorAmountBelowMinimum(address,uint256,uint256)", self.asset, 3, 4)
        progress, dispatch, routes = [], [], {}
        for digit, signature in zip("123", (evidence.GLOBAL_CLAIM, evidence.LP_CLAIM, evidence.ALLOCATOR_CLAIM)):
            selector, facet = evidence.selector(signature), "0x" + digit + "aB" * 19 + "C"
            routes[selector] = dict(facetAddress=facet.lower())
            progress.append(dict(type="DELEGATECALL", to=facet, selector=selector))
            dispatch.append(dict(type="DELEGATECALL", to=facet.lower(), input=selector))
        dispatch[-1].update(error="reverted", output=error)
        frame = dict(type="CALL", to=self.diamond, calls=dispatch)
        row = dict(requiredCalls=progress[:2], expectedError=error)
        snapshot = dict.fromkeys(("custody", "pendingGlobal", "lpLeg", "lpStreams", "allocation", "allocatorStream"), [1])
        state = dict(before=dict(caseState=snapshot))
        evidence._check_late_batch_progress(row, frame, state, routes)
        mixed_routes = {call["selector"]: {"facetAddress": call["to"]} for call in progress}
        evidence._check_late_batch_progress(row, frame, state, mixed_routes)
        with self.assertRaisesRegex(ValueError, "progress requirements"):
            evidence._check_late_batch_progress(row | {"requiredCalls": []}, frame, state, routes)
        for altered in (dict(type="CALL"), dict(to=self.actor), dict(selector="0xdeadbeef")):
            wrong = [progress[0] | altered, progress[1]]
            with self.assertRaisesRegex(ValueError, "progress requirements"):
                evidence._check_late_batch_progress(row | {"requiredCalls": wrong}, frame, state, routes)
        with self.assertRaisesRegex(ValueError, "after both earlier claims"):
            evidence._check_late_batch_progress(row, frame | {"calls": dispatch[::-1]}, state, routes)
        with self.assertRaisesRegex(ValueError, "after both earlier claims"):
            wrong = dispatch[:1] + [dispatch[1] | {"to": self.actor}] + dispatch[2:]
            evidence._check_late_batch_progress(row, frame | {"calls": wrong}, state, routes)

    def test_flash_exact_capacity_retry_requires_matching_repayment(self):
        limit, fee = 100, 2
        amounts = {"accounting-flash-zero": 0, "composition-flash-liquidity-cap": limit + 1,
                   "accounting-flash-capacity": limit}
        rows = {name: dict(blockNumber=hex(height), to=self.diamond,
                           calldata=payload(evidence.FLASH, self.asset, quantity, self.actor, b""))
                for height, (name, quantity) in enumerate(amounts.items(), 10)}
        rows["composition-flash-liquidity-cap"]["expectedError"] = payload(
            "InsufficientFlashLiquidity(address,uint256,uint256)", self.asset, limit + 1, limit)
        logs = [event(self.diamond, "AssetFlashLoan(address,address,address,uint256,uint256)",
                      [self.asset, self.actor, self.actor], [limit, fee]),
                event(self.asset, "Transfer(address,address,uint256)", [self.diamond, self.actor], [limit]),
                event(self.asset, "Transfer(address,address,uint256)", [self.actor, self.diamond], [limit + fee])]
        samples = {"accounting-flash-capacity": dict(receipt=dict(logs=logs))}
        evidence._check_flash_recovery(rows, samples)
        logs[-1]["data"] = event(self.asset, "Transfer(address,address,uint256)",
                                 [self.actor, self.diamond], [limit])["data"]
        with self.assertRaisesRegex(ValueError, "principal and fee"):
            evidence._check_flash_recovery(rows, samples)

    def test_recovery_requires_same_sender_calldata_and_later_block(self):
        failed = dict(blockNumber="0x10", to=self.diamond, sender=self.actor, calldata="0x00000001")
        after = failed | {"blockNumber": "0x11"}
        validation.same_call({"failed": failed, "after": after}, "failed", "after")
        for change in (dict(calldata="0x00000002"), dict(sender=self.asset), dict(blockNumber="0x0f")):
            with self.assertRaisesRegex(ValueError, "outcome retry|outcome recovery order"):
                validation.same_call({"failed": failed, "after": after | change}, "failed", "after")

    def test_matched_retry_binds_native_value_and_nested_outer_actor(self):
        failed = dict(blockNumber="0x10", to=self.diamond, sender=self.actor, calldata="0x00000001", callPath=[0])
        rows = {"failed": failed, "retry": failed | {"blockNumber": "0x11"}}
        transaction = {"from": self.asset, "to": self.actor, "input": "0x12345678", "value": "0x2"}
        original_call = {"value": "0x2"}
        sample = dict(transaction=transaction, trace=dict(calls=[original_call]))
        samples = {name: deepcopy(sample) for name in rows}
        retries._matched_retry(retries.RetryEvidence(rows, {}, samples), "failed", "retry")
        for area, field, value in (("transaction", "from", self.diamond),
                                   ("transaction", "value", "0x3"),
                                   ("transaction", "input", "0x12345679"),
                                   ("frame", "value", "0x3")):
            altered = deepcopy(samples)
            target = altered["retry"]["trace"]["calls"][0] if area == "frame" else altered["retry"][area]
            target[field] = value
            with self.subTest(area=area, field=field), self.assertRaisesRegex(ValueError, "changed value or outer"):
                retries._matched_retry(retries.RetryEvidence(rows, {}, altered), "failed", "retry")

    def test_native_pol_qualifies_opening_and_incremental_accrual_for_both_currencies(self):
        labels, *_ = evidence.main_cases()
        zero, hook = ZERO, "0x" + "11" * 20
        pool_key = (zero, self.asset, 3000, 120, hook)
        pool = evidence.keccak(encode(validation.signature_types("pool" + evidence.KEY), pool_key))
        pool_word = "0x" + pool.hex()
        rows, samples = {}, {}

        def add(name, to, args, logs):
            rows[name] = dict(blockNumber=hex(10 + len(rows)), to=to, sender=self.actor,
                              calldata=payload(labels[name][0], *args))
            samples[name] = dict(receipt=dict(logs=logs))

        def swaps(names, eth, statics):
            for i, name in enumerate(names):
                asset, amount = ((zero, eth), (self.asset, statics))[i % 2]
                add(name, self.actor, (pool_key, 0, -1000, i % 2 == 0, 5),
                    [event(hook, SWAP_LEG, [pool_word, asset, "0x0"], [0, 0, amount, 0, 0, 0, 0])])

        def settle(names, caps, amounts):
            for name, asset, cap, amount in zip(names, (zero, self.asset), caps, amounts):
                logs = [event(self.diamond, POL_SETTLED, [pool_word, asset], [amount])]
                if amount:
                    logs += [
                        event(hook, HOOK_POL_SETTLED, [pool_word, asset, self.diamond], [amount]),
                        event(REAL_POOL_MANAGER, CLAIM_TRANSFER, [hook, zero, asset],
                              [int(hook, 16), amount]),
                    ]
                    if asset != zero:
                        logs.append(event(asset, "Transfer(address,address,uint256)",
                                          [REAL_POOL_MANAGER, self.diamond], [amount]))
                add(name, self.diamond, (pool, asset, cap), logs)

        partial, full, replay = retries.NATIVE_POL_STAGES
        swaps(retries.NATIVE_OPENING_SWAPS, 20, 30)
        settle(partial, (20, 30), (20, 30))
        swaps(retries.NATIVE_BETWEEN_SWAPS, 10, 13)
        settle(full, (0, 0), (30, 43))
        settle(replay, (0, 0), (0, 0))
        book = retries.RetryEvidence(rows, labels, samples)
        retries._check_native_pol_sequence(book, self.asset, hook, self.diamond)
        samples[retries.NATIVE_BETWEEN_SWAPS[1]]["receipt"]["logs"].clear()
        with self.assertRaisesRegex(ValueError, "opening or added accrual"):
            retries._check_native_pol_sequence(book, self.asset, hook, self.diamond)

    def test_new_rejections_bind_required_selector_and_rollback_policies(self):
        labels, _, exact, _ = evidence.main_cases()
        pairs = {
            "accounting-flash-late-repayment": ("composition-flash-basket", "assetOrder"),
            "accounting-create-stake-restricted": ("accounting-create-stake-retry", "rewardPolicy"),
            "native-lp-rebalance-underfunded": ("native-lp-rebalance", "nextBinding"),
        }
        for rejected, (retried, field) in pairs.items():
            with self.subTest(rejected=rejected):
                self.assertIn(rejected, exact)
                self.assertIn(labels[rejected][0], evidence.RETRY_REVERTED_SIGNATURES)
                self.assertEqual(labels[retried], (labels[rejected][0], None))
                fields = retries.RETRY_ROLLBACK_FIELDS[rejected].split()
                scoped = dict.fromkeys(fields, [1])
                state = {"before": {"caseState": scoped}}
                retries.check_retry_scope(rejected, state)
                del scoped[field]
                with self.assertRaisesRegex(ValueError, "lacks its scoped observations"):
                    retries.check_retry_scope(rejected, state)

    def test_lifecycle_retry_requires_all_scoped_rollback_observations(self):
        case = "accounting-pol-replacement-max"
        fields = retries.RETRY_ROLLBACK_FIELDS[case].split()
        scoped = dict.fromkeys(fields, [1])
        state = {"before": {"caseState": scoped}}
        retries.check_retry_scope(case, state)
        del scoped["posmOwner"]
        with self.assertRaisesRegex(ValueError, "lacks its scoped observations"):
            retries.check_retry_scope(case, state)

    def test_late_global_claim_validates_first_transfer_and_both_corrected_payments(self):
        bad, good = "failed", "corrected"
        next_asset = "0x" + f"{4:040x}"
        assets, amounts = (self.asset, next_asset), (10, 20)
        denied = payload(evidence.GLOBAL_CLAIM, 8, assets, self.actor, (10, 21))
        paid = payload(evidence.GLOBAL_CLAIM, 8, assets, self.actor, amounts)
        signature = "MinimumOutputNotMet(address,uint256,uint256)"
        rows = {name: dict(blockNumber=hex(index), to=self.diamond, sender=self.actor, calldata=calldata, callPath=[])
                for index, (name, calldata) in enumerate(((bad, denied), (good, paid)), 10)}
        declarations = {bad: (evidence.GLOBAL_CLAIM, signature), good: (evidence.GLOBAL_CLAIM, None)}
        trace = dict(type="CALL", error="reverted", output=payload(signature, next_asset, 20, 21),
                     calls=[dict(type="CALL", to=asset, input=payload("transfer(address,uint256)", self.actor, amount),
                                 **{"from": self.diamond}) for asset, amount in zip(assets, amounts)])
        logs = []
        for asset, amount in zip(assets, amounts):
            logs.append(event(self.diamond, "RewardClaimed(uint256,address,address,uint256,uint256)",
                              [hex(8), self.actor, asset], [amount, amount]))
            logs.append(event(asset, "Transfer(address,address,uint256)", [self.diamond, self.actor], [amount]))
        samples = {bad: dict(trace=trace), good: dict(receipt=dict(logs=logs))}
        book = retries.RetryEvidence(rows, declarations, samples)
        retries._check_individual_claim(book, bad, good, lp=False)
        first = trace["calls"].pop(0)
        with self.assertRaisesRegex(ValueError, "attempt both payouts"):
            retries._check_individual_claim(book, bad, good, lp=False)
        trace["calls"].insert(0, first)
        logs.pop()
        with self.assertRaisesRegex(ValueError, "exact amount"):
            retries._check_individual_claim(book, bad, good, lp=False)

    def test_formal_map_requires_existing_source_identifier_and_declared_cases(self):
        main, _, _, _ = evidence.main_cases()
        mapped = properties.property_map(main, evidence.WALLET_CASES, evidence.CREDIT_CASES)
        self.assertEqual(len(mapped), len(properties.PROPERTIES))
        with self.assertRaisesRegex(ValueError, "undeclared fork outcome"):
            properties.property_map({}, evidence.WALLET_CASES, evidence.CREDIT_CASES)
        source, _, cases, limit = properties.PROPERTIES[0]
        with patch.object(properties, "PROPERTIES", ((source, ("missingCheck",), cases, limit),)):
            with self.assertRaisesRegex(ValueError, "identifier missing"):
                properties.property_map(main, evidence.WALLET_CASES, evidence.CREDIT_CASES)


if __name__ == "__main__":
    unittest.main()
