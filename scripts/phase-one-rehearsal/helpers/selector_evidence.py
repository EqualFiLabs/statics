"""Observed Diamond execution on the shared Phase 2 fork, including restored branches."""
from collections import Counter
import json
from pathlib import Path

from execution_evidence import calls, read_inside, require, validate_transaction, validate_view
from phase_two_pin import SELECTOR_COUNT


def jsonl(path):
    with path.open() as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def inventory(destination, checked, original):
    """Only installed methods in frozen artifacts are eligible. Resolve overloads by signature."""
    from eth_utils.abi import abi_to_signature

    existing = {key.lower() for facet in original["facets"] for key in facet["selectors"]}
    result = {}
    for label, facet in checked["contracts"].items():
        if not label.startswith("facet-"):
            continue
        name = facet["artifact"]
        artifact = read_inside(destination, f"contracts/{name}/artifact.json")
        methods = {abi_to_signature(item): item["stateMutability"] for item in artifact["abi"]
                   if item["type"] == "function"}
        for signature, value in artifact["methodIdentifiers"].items():
            key = "0x" + value
            if key not in facet["selectors"]:
                continue
            require(key not in result and signature in methods, "ambiguous or missing selector ABI")
            result[key] = dict(facet=name, facetAddress=facet["address"].lower(),
                               signature=signature, mutability=methods[signature],
                               origin="existing" if key in existing else "new", evidence={})
    require(len(result) == SELECTOR_COUNT and set(result) >= existing, "incomplete installed selector ABI")
    return result


class Observations:
    """Keep one reproducible reference per selector, source and outcome, rather than copying traces."""
    def __init__(self, diamond, selectors, cut):
        self.diamond = diamond.lower()
        self.selectors = selectors
        self.height = int(cut["blockNumber"], 16)
        self.cut = cut["transactionHash"]
        self.cases = {}

    def record(self, target, calldata, source, outcome, reference):
        if (target or "").lower() != self.diamond:
            return
        item = self.selectors.get(calldata[:10].lower())
        if item is None:  # e.g. temporary Morpho selectors outside the installed inventory
            return
        if outcome == "read" and item["mutability"] not in ("view", "pure"):
            return
        samples = item["evidence"].setdefault(source, {})
        if outcome not in samples or ("case" in reference and "case" not in samples[outcome]):
            samples[outcome] = reference

    def transaction(self, receipt, trace, source, file):
        height = int(receipt["blockNumber"], 16)
        if height < self.height:
            require(source == "main", "branch transaction predates upgrade")
            return
        if height == self.height:
            require(source == "main" and receipt["transactionHash"] == self.cut, "wrong upgrade transaction")
            source = "installation"
        for path, call, ancestors_ok in calls(trace):
            if call["type"] not in ("CALL", "STATICCALL"):
                continue
            payload = call.get("input", "0x")
            item = self.selectors.get(payload[:10].lower())
            if not item or (call.get("to") or "").lower() != self.diamond:
                continue
            # A proxy call counts once. Prove which installed facet actually handled it.
            if source != "installation":
                require(any(child["type"] == "DELEGATECALL" and
                            child.get("to", "").lower() == item["facetAddress"] and child.get("input") == payload
                            for child in call.get("calls", [])), "Diamond selector dispatched to unexpected facet")
            # A completed child rolled back by its parent is neither a success nor a child rejection.
            if call.get("error"):
                outcome = "reverted"
            elif not ancestors_ok:
                continue
            else:
                outcome = "nested" if path else "direct"
            ref = dict(file=file, transactionHash=receipt["transactionHash"],
                       blockHash=receipt["blockHash"], callPath=list(path))
            name = self.cases.get((source, receipt["blockHash"], receipt["transactionHash"], path))
            if name:
                ref["case"] = name
            self.record(call["to"], payload, source, outcome, ref)

    def views(self, root, source, prefix):
        file = "observed-views.jsonl"
        for line, row in enumerate(jsonl(root / file), 1):
            if row["to"].lower() != self.diamond:
                continue
            validate_view(root, row)
            if int(row["blockNumber"], 16) < self.height:
                require(source == "main", "branch read predates upgrade")
                continue
            if row["status"] == "0x1":
                self.record(row["to"], row["request"]["data"], source, "read",
                            dict(file=prefix + file, line=line, blockHash=row["blockHash"]))

    def recorded(self, root, source, prefix):
        # The journal has one row per external call. Validate and walk each complete tree once.
        for case in jsonl(root / "case-evidence.jsonl"):
            key = (source, case["blockHash"], case["transactionHash"], tuple(case["callPath"]))
            self.cases[key] = case["case"]
        seen = set()
        for row in jsonl(root / "observed-execution.jsonl"):
            file = row["traceFile"]
            if file in seen:
                continue
            receipt, trace = validate_transaction(root, row)
            expected = f'execution/{receipt["blockHash"]}-{receipt["transactionHash"]}-trace.json'
            require(file == expected, "unexpected call trace reference")
            seen.add(file)
            self.transaction(receipt, trace, source, prefix + file)
        require(seen and seen == {str(p.relative_to(root)) for p in (root / "execution").glob("*-trace.json")},
                "incomplete transaction journal")
        self.views(root, source, prefix)


def totals(selectors):
    counts = Counter()
    for item in selectors.values():
        kinds = set()
        primary = set()
        for src, hits in item["evidence"].items():
            require(src in ("main", "wallet", "wallet-setup", "conversion", "morpho", "installation"),
                    "unknown selector evidence source")
            require(hits and set(hits) <= {"direct", "nested", "read", "reverted"}, "invalid selector outcome")
            if src == "installation":
                continue
            kinds.update(hits)
            if src not in ("conversion", "morpho"):
                primary.update(hits)
        require(item["origin"] in ("existing", "new")
                and item["mutability"] in ("view", "pure", "payable", "nonpayable"), "invalid selector metadata")
        success = bool(kinds & {"direct", "nested", "read"})
        counts["installed"] += 1
        counts["successful"] += success
        counts["primarySuccessful"] += bool(primary & {"direct", "nested", "read"})
        counts["reverted"] += "reverted" in kinds
        counts["unobserved"] += not kinds
        counts["revertOnly"] += kinds == {"reverted"}
        if item["mutability"] in ("view", "pure"):
            counts["reads"] += 1
            counts["successfulReads"] += success
        else:
            counts["writes"] += 1
            counts["successfulWrites"] += success
            counts["revertedWrites"] += "reverted" in kinds
        if item["origin"] == "new":
            counts["new"] += 1
            counts["successfulNew"] += success
    return dict(counts)


def report(destination, rehearsal, conversion, original):
    """Consume the evidence after the wallet, conversion and mandatory case validators pass."""
    root = Path(rehearsal["run"])
    checked = read_inside(destination, "combined-contracts.json")
    selectors = inventory(destination, checked, original)
    cut, = (row for row in jsonl(root / "case-evidence.jsonl") if row["case"] == "upgrade-cut")
    require(cut["status"] == "0x1" and cut["to"].lower() == original["diamond"].lower()
            and cut["transactionHash"] == read_inside(root, "combined-upgrade-state.json")["cutTransactionHash"],
            "missing installed upgrade anchor")
    obs = Observations(original["diamond"], selectors, cut)
    obs.recorded(root, "main", "")
    obs.recorded(root / "later-morpho", "morpho", "later-morpho/")
    wallets = root / "wallet-cases"
    obs.recorded(wallets, "wallet-setup", "wallet-cases/")
    for case, summary in rehearsal["walletCases"]["cases"].items():
        directory = wallets / case
        files = sorted(directory.glob("[0-9]*.json"))
        require(len(files) == summary["receipts"], "missing wallet receipt evidence")
        if case == "assets":
            files.append(directory / "funding.json")
        for path in files:
            ref = str(path.relative_to(root))
            item = read_inside(root, ref)
            obs.transaction(item["receipt"], item["trace"], "wallet", ref)
        obs.views(directory, "wallet", f"wallet-cases/{case}/")
    for case, summary in rehearsal["creditCases"]["cases"].items():
        directory = root / "credit-cases" / case
        obs.recorded(directory / "setup", "wallet-setup", f"credit-cases/{case}/setup/")
        files = sorted(directory.glob("[0-9]*.json"))
        require(len(files) == summary["receipts"], "missing credit receipt evidence")
        for path in files:
            ref = str(path.relative_to(root))
            item = read_inside(root, ref)
            obs.transaction(item["receipt"], item["trace"], "wallet", ref)
        obs.views(directory, "wallet", f"credit-cases/{case}/")
    for group, counts in (("execution", conversion), ("deep-routes", conversion["deepRoutes"]),
                          ("wallet-roundtrips", conversion["walletRoundTrips"])):
        folder = "conversion/" + group
        rows = read_inside(destination, folder + "/manifest.json")["results"]
        require(len(rows) == counts["receipts"], "missing conversion receipt evidence")
        for row in rows:
            ref = f'{folder}/{row["case"]}.json'
            item = read_inside(destination, ref)
            obs.transaction(item["receipt"], item["trace"], "conversion", ref)
    return dict(sourceCommit=rehearsal["sourceCommit"], forkBlock=rehearsal["forkBlock"],
                forkBlockHash=rehearsal["forkBlockHash"], diamond=obs.diamond, cutTransactionHash=obs.cut,
                postUpgradeBlock=conversion["postUpgradeBlock"], selectors=selectors, counts=totals(selectors))
