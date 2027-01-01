"""Observed Diamond execution on the shared Phase 2 fork, including restored branches."""
from collections import Counter
from functools import cache
import json
from pathlib import Path

from execution_evidence import at_path, calls, read_inside, require, validate_transaction, validate_view
from coverage_configuration import INSTALLERS
from phase_two_runtime import FIELDS, keccak
from phase_two_pin import SELECTOR_COUNT


# Signatures with post-cut reverting frames in the previous qualification.
# This is a minimum set. An incidental error payload is not a required invariant.
RETAINED_REVERTED_SIGNATURES = (
    "acceptGenesisConsumerRole()",
    "activateProtocolPoolPol(bytes32)",
    "applyPermissionedPoolTerms(bytes32,(uint16,uint8,(uint16,uint16,uint16,uint16)),uint256,uint256,bytes32,bytes)",
    "authorizeBasketPoolClaim(bytes32,address,address,uint256)",
    "authorizeBasketPoolSettlement(bytes32,int256,uint8)",
    "batchClaimRewardsAggregated((uint256,address[],uint256[])[],(uint256,bytes32,uint8[],uint256[])[],"
    "(uint256,bytes32,uint8[],uint256[])[],address)",
    "beginBasketArbitrage(uint256,uint256,address)",
    "borrow(uint256,uint256,address)",
    "borrowAndProvideLiquidity(uint256,uint256,(address,int24,int24,uint256,uint256,uint256,uint256)[],address)",
    "borrowToQuote(bytes32,uint256,(uint256,uint256,bytes,bytes32,(address[],(address,address,uint24,"
    "int24,address)[],bytes[])[]))",
    "checkpointGaugeSchedule(uint16)",
    "claimAllGenesisRewards(uint256[],address)",
    "claimBasketHolderRewardFor(uint256,address,address)",
    "claimBasketHolderRewards(uint256,uint32)",
    "claimCreatorRevenue(bytes32,address,address,uint256)",
    "claimForMany(uint256,address,address[])",
    "claimGenesisTreasuryRewards(address,address)",
    "collectNativeFees(uint256,bytes32,uint256,uint256,uint256)",
    "continueBasketLaunch(uint256,(uint24,int24,uint160,uint256,bool)[],uint256[],uint256,uint256)",
    "createBasketMarket((address,address,uint24,int24,uint160,uint256,uint256,bool))",
    "createBasketPrepared((string,string,address[],uint256[],(uint256,uint256)[],(uint256,uint256)[],"
    "uint16,uint16,uint16,uint16,uint16,uint40),(uint24,int24,uint160,uint256,bool)[],uint256[],uint256,bytes32)",
    "createPermissionedPool((address,address,uint24,int24,uint160,address,address,(uint16,uint8,(uint16,"
    "uint16,uint16,uint16)),uint256,uint256,bytes32),bytes)",
    "createPool((address,address,uint24,int24,uint160,(uint16,uint16),address,bool,uint256,uint256),bytes)",
    "endBasketArbitrage()",
    "extend(uint256,bytes)",
    "extendWithQuote(bytes32,uint256,(uint256,uint256,bytes,bytes32,(address[],(address,address,uint24,"
    "int24,address)[],bytes[])[]))",
    "flashLoanAsset(address,uint256,address,bytes)",
    "fundBasketHolderRewards(uint256,address,uint256)",
    "increaseLiquidity(uint256,bytes32,(uint128,uint256,uint256,uint256))",
    "installBasketHook(address,address)",
    "installCanonicalPoolIntegration(address,address)",
    "installLiquidityManager(address)",
    "installPermissionedPoolIntegration(address,address,address,address)",
    "linkGenesis(uint256,uint256)",
    "markBasketAssetImpaired(uint256,address)",
    "mint(uint256,uint256,address,bytes)",
    "onGenesisRecovery(uint256,address)",
    "optInRewardAssets(uint256,address[])",
    "pause(uint256)",
    "prefundBasketConversion(bytes32,address,uint256)",
    "prepareBasketToken((string,string,address[],uint256[],(uint256,uint256)[],(uint256,uint256)[],"
    "uint16,uint16,uint16,uint16,uint16,uint40),(uint24,int24,uint160,uint256,bool)[],uint256[],uint256,uint256)",
    "recover(uint256)",
    "redeem(uint256,uint256,address,bytes)",
    "redeemImpaired(uint256,uint256,address,bytes)",
    "repay(uint256)",
    "repayWithQuote(bytes32,uint256,(uint256,uint256,bytes,bytes32,(address[],(address,address,uint24,"
    "int24,address)[],bytes[])[]))",
    "setBasketCreditFeeAllocation(uint16,uint16)",
    "setBasketDistributor(uint256,address,bool)",
    "setBasketFeeAllocation((uint16,uint16,uint16,uint16))",
    "setDefaultProtocolPoolFeeRate((uint16,uint16))",
    "setNonSwapStakerShareBps(uint16)",
    "setPositionRoyalty(address,uint16)",
    "setProtocolPoolMaintenanceConfig((uint16))",
    "setSingleAssetFlashFeeBps(uint16)",
    "settleBasketArbitrageInput(address,address,uint256)",
    "settleBasketArbitrageOutput(address,address,uint256)",
    "settleProtocolPoolRevenue(bytes32,address)",
    "stake(uint256,uint256)",
    "unpause(uint256)",
    "unwindBasketLiquidity(uint256,address)",
    "unwindBasketMarket(bytes32)",
    "validateBasketPool(bytes32,uint8,address)",
)


RETRY_REVERTED_SIGNATURES = (
    "acceptPoolCreator(bytes32)",
    "accrueGenesisRewards()",
    "cancelBasketLaunch(uint256)",
    "claimLpRewards(uint256,bytes32,uint8[],uint256[],address)",
    "claimRewards(uint256,address[],address,uint256[])",
    "closePosition(uint256)",
    "createBasketConversionMarket(uint256,address,uint256,uint256)",
    "createAndStake(uint256,address,address[])",
    "decreaseLiquidity(uint256,bytes32,(uint128,uint256,uint256,uint256))",
    "exitLiquidity(uint256,bytes32,uint256,uint256,uint256)",
    "finalizeGeneralPoolDecommission(bytes32)",
    "flashLoan(uint256,uint256,address,bytes)",
    "fundPoolReward(bytes32,uint8,uint256,uint40,uint16)",
    "quarantineBasket(uint256)",
    "rebalanceLiquidity(uint256,bytes32,(int24,int24,uint128,uint256,uint256,uint256,uint256,uint256))",
    "rebalanceProtocolPolPositions((bytes32,(uint256,uint256,uint256)[],(int24,int24,uint128,uint256,"
    "uint256)[],uint256,uint256,uint256))",
    "reconcilePoolRewardSurplus(bytes32,uint8)",
    "registerGenesis(uint256)",
    "replacePermissionedPoolController(bytes32,address,address,uint256,uint256,bytes32,bytes)",
    "setCreatorRevenueRecipient(bytes32,address)",
    "setGaugeAllocations(uint256,bytes32[],uint256[])",
    "transferFrom(address,address,uint256)",
    "unstake(uint256,uint256,address)",
)


REVERTED_SIGNATURES = (*RETAINED_REVERTED_SIGNATURES, *RETRY_REVERTED_SIGNATURES)


def jsonl(path):
    with path.open() as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def inventory(destination, checked, original, schemas=None):
    """Only installed methods in frozen artifacts are eligible. Resolve overloads by signature."""
    from eth_utils.abi import abi_to_signature, collapse_if_tuple

    existing = {key.lower() for facet in original["facets"] for key in facet["selectors"]}
    result = {}
    for label, facet in checked["contracts"].items():
        if not label.startswith("facet-"):
            continue
        name = facet["artifact"]
        artifact = read_inside(destination, f"contracts/{name}/artifact.json")
        methods = {abi_to_signature(item): item for item in artifact["abi"] if item["type"] == "function"}
        for signature, value in artifact["methodIdentifiers"].items():
            key = "0x" + value
            if key not in facet["selectors"]:
                continue
            require(key not in result and signature in methods, "ambiguous or missing selector ABI")
            result[key] = dict(facet=name, facetAddress=facet["address"].lower(),
                               signature=signature, mutability=methods[signature]["stateMutability"],
                               origin="existing" if key in existing else "new", evidence={})
            if schemas is not None:
                schemas[key] = tuple([collapse_if_tuple(item) for item in methods[signature][field]]
                                     for field in ("inputs", "outputs"))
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
                _installed_dispatch(call, item)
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


@cache
def selector(signature):
    return "0x" + keccak(signature.encode())[:4].hex()


def _qualified_references(coverage):
    """Pick a reproducible witness per qualified method using fixed source and outcome precedence."""
    rows = coverage["selectors"]
    counts = totals(rows)
    installers = {selector(signature): (name, signature, selector(error)) for name, signature, error in INSTALLERS}
    require(counts == coverage["counts"], "selector coverage counts drift")
    expected = {"installed": SELECTOR_COUNT, "reads": 184, "writes": 181, "successful": 361,
                "successfulReads": 184, "successfulWrites": 177, "revertOnly": 4, "unobserved": 0}
    require(all(counts.get(key) == value for key, value in expected.items()),
            "selector coverage must qualify 361 executions and exactly four installed-state rejections")
    references = {}
    for selected, item in rows.items():
        observed = item["evidence"]
        if selected in installers:
            name, signature, _ = installers[selected]
            reference = observed.get("main", {}).get("reverted", {})
            require(item["signature"] == signature and item["mutability"] == "nonpayable"
                    and reference.get("case") == name
                    and all(not {"direct", "nested", "read"}.intersection(hits)
                            for source, hits in observed.items() if source != "installation"),
                    "selector coverage is missing the exact installed-state case: " + name)
            references[selected] = ("main", "reverted", reference)
            continue
        samples = [(source, outcome, observed[source][outcome])
                   for outcome in ("read", "direct", "nested")
                   if outcome != "read" or item["mutability"] in ("view", "pure")
                   for source in ("main", "wallet", "wallet-setup", "conversion", "morpho")
                   if outcome in observed.get(source, {})]
        require(samples, "selector coverage has no qualified execution: " + selected)
        references[selected] = samples[0]
    return references


def _required_reversions(coverage, qualified):
    rows = coverage["selectors"]
    required = {selector(signature): signature for signature in REVERTED_SIGNATURES}
    references = {}
    for selected, signature in required.items():
        row = rows.get(selected, {})
        require(row.get("signature") == signature, "required reverted selector absent: " + signature)
        if signature in RETRY_REVERTED_SIGNATURES:
            require(row["mutability"] in ("nonpayable", "payable"), "required retry selector is not a write: " + signature)
    for selected, row in rows.items():
        samples = [(source, row["evidence"][source]["reverted"])
                   for source in ("main", "wallet", "wallet-setup", "conversion", "morpho")
                   if "reverted" in row["evidence"].get(source, {})]
        if selected in required:
            require(samples, "required post-cut selector reversion missing: " + required[selected])
        if samples and qualified[selected][1] != "reverted":
            references[selected] = samples[0]
    return references


def _witness_key(source, reference):
    return f'{source}:{reference["file"]}:{reference.get("line", 0)}'


def _transaction_files(root, trace_file):
    if trace_file.endswith("-trace.json"):
        base = trace_file.removesuffix("-trace.json")
        return {key: read_inside(root, base + "-" + key + ".json")
                for key in ("receipt", "transaction", "trace", "block")}
    item = read_inside(root, trace_file)
    return {key: item[key] for key in ("receipt", "transaction", "trace", "block") if key in item}


def collect_witnesses(destination, root, coverage):
    """Freeze one selected evidence sample per selector, sharing transaction data across calls."""
    root = Path(root)
    cases = {row["case"]: row for row in jsonl(root / "case-evidence.jsonl")}
    cut = cases["upgrade-cut"]
    observations = {}
    rejections = {}
    journals = {}
    references = _qualified_references(coverage)
    retained = _required_reversions(coverage, references)
    for source, outcome, ref in [*references.values(),
                                 *((source, "retained", ref) for source, ref in retained.values())]:
        file = ref["file"]
        key = _witness_key(source, ref)
        if key not in observations:
            if outcome == "read":
                if file not in journals:
                    path = (root / file).resolve()
                    require(path.is_relative_to(root.resolve()), "selector coverage view reference escapes the run")
                    journals[file] = list(jsonl(path))
                row = journals[file][ref["line"] - 1]
                validate_view(root / Path(file).parent, row)
                observations[key] = dict(row=row, block=read_inside(root / Path(file).parent, row["blockFile"]))
            else:
                observations[key] = _transaction_files(destination if source == "conversion" else root, file)
        if outcome == "reverted":
            row = cases[ref["case"]]
            rejections[ref["case"]] = dict(row=row, state=read_inside(root, row["stateFile"]))
    return dict(cut=dict(row=cut, **_transaction_files(root, cut["traceFile"])),
                observations=observations, rejections=rejections)


def _bound_transaction(witness, reference, *, require_block):
    receipt, transaction, trace = (witness[name] for name in ("receipt", "transaction", "trace"))
    require(receipt["transactionHash"] == transaction["hash"] == reference["transactionHash"]
            and receipt["blockHash"] == transaction["blockHash"] == reference["blockHash"]
            and receipt["blockNumber"] == transaction["blockNumber"]
            and receipt["status"] in ("0x0", "0x1"), "selector coverage receipt and transaction binding drift")
    block = witness.get("block")
    if require_block or block is not None:
        require(block and receipt["blockHash"] == block["hash"] and receipt["blockNumber"] == block["number"]
                and transaction["hash"] in [member["hash"] if isinstance(member, dict) else member
                                             for member in block["transactions"]],
                "selector coverage mined block binding drift")
    require(receipt["from"].lower() == transaction["from"].lower() == trace["from"].lower()
            and receipt["to"].lower() == transaction["to"].lower() == trace["to"].lower()
            and transaction["input"] == trace["input"]
            and int(transaction["value"], 16) == int(trace["value"], 16)
            and bool(trace.get("error")) == (receipt["status"] == "0x0"),
            "selector coverage outer call differs from the mined transaction")
    return receipt, trace


def _frame_at(trace, path):
    require(isinstance(path, list) and all(type(index) is int and index >= 0 for index in path),
            "selector coverage invalid trace path")
    try:
        return at_path(trace, path)
    except (KeyError, IndexError) as error:
        raise ValueError("selector coverage missing trace path") from error


def _verify_abi(types, encoded):
    from eth_abi import decode, encode
    from eth_abi.exceptions import DecodingError, EncodingError

    try:
        value = bytes.fromhex(encoded)
        require(value.hex() == encoded.lower() and encode(types, decode(types, value)) == value,
                "selector coverage ABI encoding is noncanonical")
    except (ValueError, DecodingError, EncodingError) as error:
        raise ValueError("selector coverage ABI witness drift") from error


def _installed_dispatch(frame, item):
    matches = [delegate for delegate in frame.get("calls", [])
               if delegate["type"] == "DELEGATECALL" and delegate.get("to", "").lower() == item["facetAddress"]
               and delegate.get("input") == frame["input"]]
    require(len(matches) == 1, "Diamond selector dispatched to an unexpected facet or dispatched more than once")
    delegate = matches[0]
    require(bool(delegate.get("error")) == bool(frame.get("error")),
            "selector coverage facet outcome differs from the Diamond call")
    return delegate


def _verify_frame(frame, diamond, selected, item):
    allowed = ("CALL", "STATICCALL") if item["mutability"] in ("view", "pure") else ("CALL",)
    require(frame["type"] in allowed and frame["to"].lower() == diamond and frame["input"][:10].lower() == selected,
            "selector coverage Diamond call does not match the requested selector: " + selected)
    return _installed_dispatch(frame, item)


def _verify_rejection(witness, row, receipt, frame, delegate, ancestors, ref, selected, owner, diamond, cut_hash):
    names = {selector(signature): (case, selector(error)) for case, signature, error in INSTALLERS}
    case, error = names[selected]
    state = witness["state"]
    require(receipt["status"] == "0x0" and not receipt["logs"] and ancestors
            and ancestors[0]["to"].lower() == owner
            and ancestors[0]["input"][:10] == selector("execTransaction(address,uint256,bytes,uint8,uint256,uint256,uint256,address,address,bytes)")
            and frame["from"].lower() == owner and frame["type"] == "CALL"
            and frame.get("error") and frame.get("output", "").lower() == error,
            "selector coverage rejection did not reach the exact already-installed guard: " + case)
    require(delegate.get("output", "").lower() == error,
            "selector coverage installed facet returned different revert data: " + case)
    require(row["case"] == ref["case"] == case and row["status"] == "0x0"
            and row["transactionHash"] == receipt["transactionHash"] != cut_hash
            and row["blockHash"] == receipt["blockHash"] and row["blockNumber"] == receipt["blockNumber"]
            and row["traceFile"] == ref["file"] and row["callPath"] == ref["callPath"]
            and row["selector"] == selected and row["calldata"] == frame["input"]
            and row["sender"].lower() == owner and row["to"].lower() == diamond
            and row["expectedError"].lower() == error, "selector coverage installed-state case identity drift")
    require(state["before"] == state["after"] and set(FIELDS) <= set(row["requiredState"])
            and all(isinstance(state["before"].get(key), (dict, list)) and state["before"][key] for key in FIELDS)
            and state["before"]["topology"]["owner"].lower() == owner, "selector coverage rollback evidence drift")


def validate_coverage(destination, checked, original, coverage, witnesses):
    """Enforce and independently recheck the frozen Phase 2 qualification at preflight."""
    schemas = {}
    frozen = inventory(destination, checked, original, schemas)
    rows = coverage["selectors"]
    require(set(rows) == set(frozen) and all(
        {field: value for field, value in item.items() if field != "evidence"} ==
        {field: value for field, value in frozen[selected].items() if field != "evidence"}
        for selected, item in rows.items()), "selector coverage differs from the installed frozen ABI")
    references = _qualified_references(coverage)
    retained = _required_reversions(coverage, references)
    diamond, owner = original["diamond"].lower(), original["owner"].lower()
    require(coverage["diamond"] == diamond, "selector coverage original Diamond drift")
    cut = witnesses["cut"]
    cut_row = cut["row"]
    cut_receipt, cut_trace = _bound_transaction(cut, cut_row, require_block=True)
    cut_height = int(cut_receipt["blockNumber"], 16)
    cut_hash = cut_receipt["transactionHash"]
    cut_frame, cut_parents = _frame_at(cut_trace, cut_row["callPath"])
    require(cut_row.get("case") == "upgrade-cut" and cut_hash == coverage["cutTransactionHash"]
            and cut_receipt["status"] == "0x1" and cut_frame["type"] == "CALL"
            and cut_frame["to"].lower() == diamond and cut_frame["from"].lower() == owner
            and cut_frame["input"][:10] == selector("diamondCut((address,uint8,bytes4[])[],address,bytes)")
            and not any(call.get("error") for call in [cut_frame, *cut_parents])
            and coverage["forkBlock"] < cut_height < int(coverage["postUpgradeBlock"]["number"], 16),
            "selector coverage cut anchor drift")

    observations, rejections = witnesses["observations"], witnesses["rejections"]
    require(set(observations) == ({_witness_key(source, ref) for source, _, ref in references.values()}
                                  | {_witness_key(source, ref) for source, ref in retained.values()})
            and set(rejections) == {name for name, _, _ in INSTALLERS},
            "selector coverage witness set drift")
    for selected, (source, outcome, ref) in references.items():
        sample = observations[_witness_key(source, ref)]
        if outcome == "read":
            row, block = sample["row"], sample["block"]
            require(row["status"] == "0x1" and row["result"].startswith("0x")
                    and row["request"]["to"].lower() == row["to"].lower() == diamond
                    and row["request"]["data"][:10].lower() == row["selector"].lower() == selected
                    and row["blockHash"] == block["hash"] == ref["blockHash"]
                    and row["blockNumber"] == block["number"] and type(ref["line"]) is int and ref["line"] > 0
                    and (int(block["number"], 16) > cut_height or
                         (int(block["number"], 16) == cut_height and block["hash"] == cut_receipt["blockHash"])),
                    "selector coverage successful read witness drift: " + selected)
            inputs, outputs = schemas[selected]
            _verify_abi(inputs, row["request"]["data"][10:])
            _verify_abi(outputs, row["result"][2:])
            continue
        receipt, trace = _bound_transaction(sample, ref, require_block=source != "conversion")
        require(int(receipt["blockNumber"], 16) > cut_height, "selector coverage receipt predates installation")
        frame, ancestors = _frame_at(trace, ref["callPath"])
        delegate = _verify_frame(frame, diamond, selected, rows[selected])
        if outcome == "reverted":
            _verify_abi(schemas[selected][0], frame["input"][10:])
            rejection = rejections[ref["case"]]
            _verify_rejection(rejection, rejection["row"], receipt, frame, delegate, ancestors, ref, selected, owner,
                              diamond, cut_hash)
        else:
            require(receipt["status"] == "0x1" and not any(call.get("error") for call in [frame, *ancestors])
                    and bool(ancestors) == (outcome == "nested"),
                    "selector coverage success rolled back or its call path differs: " + selected)
    for selected, (source, ref) in retained.items():
        receipt, trace = _bound_transaction(observations[_witness_key(source, ref)], ref,
                                            require_block=source != "conversion")
        require(int(receipt["blockNumber"], 16) > cut_height,
                "required reversion receipt predates installation: " + selected)
        frame, _ = _frame_at(trace, ref["callPath"])
        _verify_frame(frame, diamond, selected, rows[selected])
        require(bool(frame.get("error")), "required selector did not revert: " + selected)
        _verify_abi(schemas[selected][0], frame["input"][10:])
