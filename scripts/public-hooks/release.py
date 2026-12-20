#!/usr/bin/env python3
"""Pre-deployment gate: freeze and independently reproduce exact release bytecode."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
HELPERS = ROOT / "scripts/phase-one-rehearsal/helpers"
sys.path.insert(0, str(HELPERS))
from phase_two_pin import (BLOCK_ENV, HASH_ENV, CANDIDATE_ROLES, CONVERSION_ROLES, CONVERSION_SIGNATURES,
                           FACET_COUNT, SELECTOR_COUNT, RECENT_PIN, historical_pin, verify_private_pin)

COMBINED_FORK_SUITES = {
    "test/deployment/GeneralVersionsFork.t.sol:GeneralVersionsForkTest": {
        "testSamePairVersionsTradeAndSettleIndependently",
        "testSamePairManagedPositionsSurviveOneGenerationDecommission",
        "testCreatorApprovalsCrossTheCombinedCut",
    },
    "test/deployment/RewardSourcesFork.t.sol:RewardSourcesForkTest": {
        "testCombinedRewardSourcesNormalizeAndSettleExactly",
        "testCombinedRewardSourceQueueLimitDrainsAndRequeues",
    },
}
IPFS_NAMES = (
    "StaticsSwapFeeHookV2",
    "StaticsBasketHook", "StaticsBasketTokenFactory", "StaticsBasketToken",
    "StaticsBasketRewardLedgerDeployer", "StaticsBasketRewardLedger",
)
REQUIRED_PHASE_TWO_GAS_CASES = {
    "upgrade-cut", "max-basket-prepare", "max-basket-finalize",
    "max-basket-mint", "max-basket-redeem", "max-basket-pol-close", "max-basket-unwind",
    "max-staged-first-four", "max-staged-middle-six", "max-staged-last-six", "max-unseeded-launch",
}
ETHEREUM_TRANSACTION_GAS_LIMIT = 2**24
TARGET_CAP_GAS_CASES = {"max-basket-finalize"}


def run_logged(arguments, log, environment):
    """Persist child diagnostics only after removing private RPC identities."""
    endpoint = environment.get("ROBINHOOD_MAINNET", "")
    parsed = urlsplit(endpoint)
    secrets = [value for value in (endpoint, parsed.netloc, parsed.hostname) if value]
    process = subprocess.Popen(arguments, cwd=ROOT, env=environment, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True)
    with process.stdout:
        for line in process.stdout:
            for value in secrets:
                line = line.replace(value, "<private-rpc>")
            log.write(line)
            log.flush()
    status = process.wait()
    if status:
        raise subprocess.CalledProcessError(status, arguments)


def is_facet(source):
    return source.startswith("src/facets/") or source in (
        "src/position/PositionNFTFacet.sol", "src/diamond/StaticsInterfaceInit.sol")


def pinned_compiler():
    configured = os.environ.get("STATICS_SOLC")
    candidates = ([Path(configured)] if configured else
                  [Path.home() / ".local/share/svm/0.8.33/solc-0.8.33",
                   Path.home() / ".svm/0.8.33/solc-0.8.33"])
    compiler = next((path.resolve() for path in candidates if path.is_file()), None)
    if compiler is None:
        raise ValueError("pinned solc binary is unavailable; set STATICS_SOLC to its path")
    version = subprocess.check_output([str(compiler), "--version"], text=True)
    if not re.search(r"Version: 0\.8\.33\+commit\.64118f21(?:\.|\s|$)", version):
        raise ValueError("independent compiler must be Solidity 0.8.33+commit.64118f21")
    return compiler


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def keccak(data):
    # Ethereum Keccak, never hashlib.sha3_256. cast is part of the pinned Foundry toolchain.
    return subprocess.check_output(["cast", "keccak", "0x" + data.hex()], text=True).strip().lower()


def hexbytes(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0x)?(?:[0-9a-fA-F]{2})*", value):
        raise ValueError("invalid hex bytes")
    return bytes.fromhex(value.removeprefix("0x"))


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Publish each local artifact atomically.
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(value, f, indent=2, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
        temporary = f.name
    os.replace(temporary, path)


def metadata_ipfs(code):
    if len(code) < 53:
        return False
    n = int.from_bytes(code[-2:], "big")
    return n == 51 and code[-n - 2:-n + 8] == bytes.fromhex("a2646970667358221220")


def enforce_ipfs_metadata(settings, creation, runtime):
    # Factory auxiliary creation code may follow its own metadata trailer.
    metadata = settings.get("metadata", {})
    if (metadata.get("bytecodeHash") != "ipfs" or not metadata.get("appendCBOR", True)
            or not metadata_ipfs(runtime) or runtime not in creation):
        raise ValueError("missing IPFS metadata in deployment payload")


def check_runtime(artifact, actual):
    """Compare all runtime bytes, preserving only compiler-declared immutable slots."""
    template = bytearray(hexbytes(artifact["deployedBytecode"]["object"]))
    deployed = bytearray(actual)
    if len(template) != len(deployed):
        raise ValueError("dry-run runtime length differs from frozen artifact")
    values = {}
    executable_length = len(template) - 53 if metadata_ipfs(template) else len(template)
    if metadata_ipfs(template) and not metadata_ipfs(deployed):
        raise ValueError("dry-run runtime is missing its IPFS CBOR trailer")
    for key, references in artifact["deployedBytecode"].get("immutableReferences", {}).items():
        found = set()
        for ref in references:
            start, length = ref["start"], ref["length"]
            if start < 0 or length <= 0 or start + length > executable_length:
                raise ValueError("invalid compiler immutable reference")
            found.add(bytes(deployed[start:start + length]).hex())
            deployed[start:start + length] = template[start:start + length]
        if len(found) != 1:
            raise ValueError("inconsistent immutable substitution")
        values[key] = "0x" + found.pop()
    if template != deployed:
        raise ValueError("dry-run runtime or metadata differs from frozen artifact")
    return values


def json_object(value):
    return json.loads(value) if isinstance(value, str) else value


def enforce_embedded_token(factory_runtime, token_creation):
    if not token_creation or token_creation not in factory_runtime:
        raise ValueError("token factory runtime does not embed frozen restricted-token creation code")


def enforce_embedded_wallet_rewards(factory_creation, deployer_creation, deployer_runtime, ledger_creation):
    if not deployer_creation or deployer_creation not in factory_creation:
        raise ValueError("token factory initcode does not embed the frozen ledger deployer")
    if not ledger_creation or ledger_creation not in deployer_runtime:
        raise ValueError("ledger deployer runtime does not embed frozen wallet ledger creation code")


def check_named_immutables(artifact, values, expected):
    names = artifact["immutableNames"]
    actual = {names[key]: value.lower() for key, value in values.items()}
    wanted = {name: "0x" + value[2:].lower().zfill(64) for name, value in expected.items()}
    if len(actual) != len(values) or actual != wanted:
        raise ValueError("immutable binding differs from the verified constructor roles")


def check_dry_run(report, artifacts, destination, commit):
    if (report.get("completed") is not True or report["kind"] != "local-fork-simulation" or report["sourceCommit"] != commit
            or report["chainId"] != 4663 or report["forkBlock"] != 88_780_151):
        raise ValueError("dry run belongs to a different candidate or chain snapshot")
    fixture = json.loads((ROOT / "test/fixtures/immutable-hooks-phase-one.json").read_text())
    if (str(report.get("diamond", "")).lower() != fixture["diamond"].lower()
            or str(report.get("legacyGeneralHook", "")).lower() != fixture["legacyHook"].lower()
            or report.get("legacyGeneralHookRuntimeKeccak") != fixture["legacyHookRuntimeCodeHash"]):
        raise ValueError("deployed General V1 hook evidence drift")
    simulated = json_object(report["contracts"])
    required = set(IPFS_NAMES)
    required.update(("StaticsLiquidityManager", "StaticsPublicHookReleaseInit"))
    if not required.issubset(simulated):
        raise ValueError("dry run is missing release deployments")
    frozen = {name: json.loads((destination / "contracts" / name / "artifact.json").read_text())
              for name in artifacts}
    facets = {entry["runtimeTemplateKeccak"]: name for name, entry in artifacts.items()
              if is_facet(entry["source"])}
    checked, selectors = {}, set()
    facet_addresses = set()
    for label, raw in simulated.items():
        item = json_object(raw)
        if label.startswith("facet-"):
            name = facets.get(item["runtimeKeccak"])
            if name is None or item["runtimeBytes"] != artifacts[name]["runtimeBytes"]:
                raise ValueError(f"simulated facet is absent from the frozen build: {label}")
            if frozen[name]["deployedBytecode"].get("immutableReferences"):
                raise ValueError("release facet unexpectedly contains immutables")
            facet_addresses.add(item["address"].lower())
            available = {"0x" + v.removeprefix("0x") for v in frozen[name]["methodIdentifiers"].values()}
            for selector in item["selectors"]:
                if selector not in available or selector in selectors:
                    raise ValueError("invalid or duplicate simulated selector")
                selectors.add(selector)
            immutable_values = {}
        else:
            runtime = hexbytes(item["runtime"])
            if keccak(runtime) != item["runtimeKeccak"]:
                raise ValueError("dry-run runtime digest mismatch")
            name = label
            creation = hexbytes(frozen[name]["bytecode"]["object"])
            if len(creation) + len(hexbytes(item["constructorArgs"])) > 49_152:
                raise ValueError("simulated deployment exceeds EIP-3860")
            if (item["creationKeccak"] != keccak(creation)
                    or item["initCodeKeccak"] != keccak(creation + hexbytes(item["constructorArgs"]))):
                raise ValueError(f"simulated initcode differs from the frozen build: {name}")
            immutable_values = check_runtime(frozen[name], runtime)
        checked[label] = {**item, "artifact": name, "immutableValues": immutable_values}
    if len(facet_addresses) != 50 or len(selectors) != 353:
        raise ValueError("incomplete Phase 1/2 selector simulation")
    enforce_embedded_token(hexbytes(checked["StaticsBasketTokenFactory"]["runtime"]),
                           hexbytes(frozen["StaticsBasketToken"]["bytecode"]["object"]))
    _check_general_hook_v2(frozen, checked, report["diamond"], fixture["legacyHook"])
    _check_wallet_reward_deployments(frozen, checked, report["diamond"])
    return {"contracts": checked, "facetCount": len(facet_addresses), "selectorCount": len(selectors)}


def _check_general_hook_v2(frozen, checked, diamond, legacy):
    name = "StaticsSwapFeeHookV2"
    general, basket = checked[name], checked["StaticsBasketHook"]
    address = general["address"].lower()
    if (address in (legacy.lower(), basket["address"].lower()) or int(address, 16) & 0x3fff != 0x10ec):
        raise ValueError("simulated General V2 hook address or permissions drift")
    args = hexbytes(general["constructorArgs"])
    basket_args = hexbytes(basket["constructorArgs"])
    if (len(args) != 160 or args != basket_args or any(args[64:128])
            or args[32:64] != hexbytes(diamond).rjust(32, b"\0")):
        raise ValueError("simulated General V2 staged constructor arguments drift")
    check_named_immutables(frozen[name], general["immutableValues"], dict(
        poolManager="0x" + args[:32].hex(), staticsDiamond=diamond, weth="0x" + args[128:].hex()))


def _check_wallet_reward_deployments(frozen, checked, diamond):
    factory = checked["StaticsBasketTokenFactory"]
    token = checked["StaticsBasketToken"]
    deployer = checked["StaticsBasketRewardLedgerDeployer"]
    ledger = checked["StaticsBasketRewardLedger"]
    create = lambda name: hexbytes(frozen[name]["bytecode"]["object"])
    enforce_embedded_wallet_rewards(
        create("StaticsBasketTokenFactory"), create("StaticsBasketRewardLedgerDeployer"),
        hexbytes(deployer["runtime"]), create("StaticsBasketRewardLedger"),
    )
    args = hexbytes(factory["constructorArgs"])
    if len(args) != 64 or "0x" + args[12:32].hex() != diamond.lower():
        raise ValueError("token factory constructor differs from the simulated Diamond")
    manager = "0x" + args[44:64].hex()
    if hexbytes(deployer["constructorArgs"]) != args:
        raise ValueError("reward deployer constructor differs from the token factory")
    check_named_immutables(frozen["StaticsBasketRewardLedgerDeployer"], deployer["immutableValues"],
                           dict(protocol=diamond, poolManager=manager, tokenFactory=factory["address"]))
    check_named_immutables(frozen["StaticsBasketTokenFactory"], factory["immutableValues"],
                           dict(staticsDiamond=diamond, poolManager=manager,
                                tokenCreationCodeHash=keccak(create("StaticsBasketToken")),
                                rewardLedgerDeployer=deployer["address"]))
    ledger_args = hexbytes(ledger["constructorArgs"])
    if len(ledger_args) < 8 * 32 or ledger_args[:64] != args or "0x" + ledger_args[76:96].hex() != token["address"].lower():
        raise ValueError("wallet ledger constructor differs from the simulated basket")
    # The dry run executes the Phase 2 cut without conversion and commits three zero adapter addresses.
    if int.from_bytes(ledger_args[96:128], "big") != 224 or any(ledger_args[128:224]):
        raise ValueError("wallet ledger constructor exclusions differ from the simulated cut")
    constituents = int.from_bytes(ledger_args[224:256], "big")
    if not 1 <= constituents <= 16 or len(ledger_args) != 256 + constituents * 32:
        raise ValueError("wallet ledger constructor constituent count differs")
    domain = hexbytes(keccak(b"statics.basket.wallet-rewards.v1"))
    term_words = [domain, *(n.to_bytes(32, "big") for n in (86400, 3600, 25))]
    term_words += [args[:32], args[32:], (320).to_bytes(32, "big"), ledger_args[128:224], ledger_args[224:]]
    commitment = keccak(b"".join(term_words))
    check_named_immutables(frozen["StaticsBasketRewardLedger"], ledger["immutableValues"],
                           dict(protocol=diamond, poolManager=manager, basketToken=token["address"],
                                rewardTermsHash=commitment))


def simulate(destination, artifacts, commit):
    if not os.environ.get("ROBINHOOD_MAINNET"):
        raise ValueError("load the canonical private RPC environment before running the gate")
    report_path = ROOT / "artifacts/public-hook-release" / f"{commit}-{os.getpid()}.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    if report_path.exists():
        raise ValueError("dry-run report already exists")
    environment = {**os.environ, "FOUNDRY_BYTECODE_HASH": "ipfs", "FOUNDRY_CBOR_METADATA": "true",
                   "STATICS_PUBLIC_HOOK_FORK": "true", "STATICS_RELEASE_COMMIT": commit,
                   "STATICS_PUBLIC_HOOK_REPORT": str(report_path)}
    with (destination / "dry-run.log").open("w") as log:
        # Reuse only this fresh release build. A mutable workspace cache can retain the
        # same test under multiple compiler profiles and execute concurrent report writers.
        build = destination / "build"
        run_logged(["forge", "test", "--match-path", "test/deployment/ImmutablePublicHookUpgradeFork.t.sol",
                        "--out", str(build / "out"), "--cache-path", str(build / "cache"),
                        "--json-file", str(destination / "dry-run-tests.json"), "-vv"],
                   log, environment)
    check_test_results(json.loads((destination / "dry-run-tests.json").read_text()))
    report = json.loads(report_path.read_text())
    checked = check_dry_run(report, artifacts, destination, commit)
    save(destination / "dry-run.json", report)
    save(destination / "simulated-contracts.json", checked)
    return {"reportSha256": sha(canonical(report)), "checkedSha256": sha(canonical(checked)),
            "kind": report["kind"], "forkBlock": report["forkBlock"],
            "facetCount": checked["facetCount"], "selectorCount": checked["selectorCount"]}


def check_test_results(results):
    required = {"testPinnedCutPreservesAllSixPoolsAndCreatesConnectedRestrictedBasket()",
                "testPreUpgradeStakeAndBothManagedPositionsRemainLiveAcrossTheCut()",
                "testApprovedDistributorTransfersPreserveSettlementAfterUpgrade()"}
    suites = [suite for name, suite in results.items()
              if name == "test/deployment/ImmutablePublicHookUpgradeFork.t.sol:ImmutablePublicHookUpgradeForkTest"]
    if len(suites) != 1:
        raise ValueError("required dry-run test suite did not execute")
    tests = suites[0]["test_results"]
    if not required.issubset(tests) or any(tests[name]["status"] != "Success" for name in required):
        raise ValueError("all three dry-run lifecycle tests must execute and pass")


def fork_environment(pin):
    block, block_hash = pin
    return {**os.environ, BLOCK_ENV: str(block), HASH_ENV: block_hash, "STATICS_PUBLIC_HOOK_FORK": "true",
            "FOUNDRY_BYTECODE_HASH": "ipfs", "FOUNDRY_CBOR_METADATA": "true"}


def check_combined_test_results(results, suite, expected):
    if set(results) != {suite}:
        raise ValueError("required combined Foundry suite did not execute: " + suite)
    tests = results[suite]["test_results"]
    if not {name + "()" for name in expected}.issubset(tests):
        raise ValueError("required combined Foundry cases are missing: " + suite)
    if any(case.get("status") != "Success" for case in tests.values()):
        raise ValueError("combined Foundry cases failed or skipped: " + suite)
    return sorted(tests)


def check_combined_foundry(destination):
    results = {}
    build = destination / "build"
    for profile, pin in (("historical", historical_pin()), ("recent", RECENT_PIN)):
        environment = fork_environment(pin)
        verify_private_pin(pin, environment.get("ROBINHOOD_MAINNET"))
        suites = {}
        for suite, expected in COMBINED_FORK_SUITES.items():
            path, contract = suite.split(":")
            evidence = destination / f"{profile}-{contract}.json"
            with (destination / f"{profile}-{contract}.log").open("w") as log:
                run_logged(["forge", "test", "--match-path", path, "--match-contract", f"^{contract}$",
                            "--no-dynamic-test-linking", "--out", str(build / "out"), "--cache-path", str(build / "cache"),
                            "--json-file", str(evidence), "-vv"], log, environment)
            cases = check_combined_test_results(json.loads(evidence.read_text()), suite, expected)
            suites[suite] = dict(cases=cases, sha256=sha(evidence.read_bytes()))
        results[profile] = dict(forkBlock=pin[0], forkBlockHash=pin[1], suites=suites)
    return results


def rehearsal_run_path(current, artifact_root):
    lines = current.read_text().splitlines()
    if len(lines) != 1 or not lines[0].startswith("RUN_DIR="):
        raise ValueError("rehearsal run pointer invalid")
    run = Path(lines[0].split("=", 1)[1])
    if not run.is_absolute():
        run = ROOT / run
    run = run.resolve()
    if not run.is_relative_to(artifact_root):
        raise ValueError("rehearsal outside configured artifacts")
    return run


def check_gas_evidence(run, summary):
    """Bind Phase 2 gas headroom to the same mined case receipts."""
    if summary.get("gasEvidence") != "gas-evidence.jsonl":
        raise ValueError("Phase 2 gas evidence path drift")
    gas_path = (run / summary["gasEvidence"]).resolve()
    if not gas_path.is_relative_to(run.resolve()) or not gas_path.is_file():
        raise ValueError("Phase 2 gas evidence missing")
    rows = [json.loads(line) for line in gas_path.read_text().splitlines() if line]
    by_case = {row.get("case"): row for row in rows}
    if len(by_case) != len(rows) or not REQUIRED_PHASE_TWO_GAS_CASES.issubset(by_case):
        raise ValueError("Phase 2 gas cases missing or duplicated")
    from chain_gas_policy import validate as validate_gas_policy
    policy = validate_gas_policy(json.loads((run / "chain-gas-policy.json").read_text()), summary["forkBlockHash"])
    if policy.get("blockNumber") != summary["forkBlock"]:
        raise ValueError("gas policy block number differs from rehearsal pin")
    evidence_rows = [json.loads(line) for line in (run / "case-evidence.jsonl").read_text().splitlines() if line]
    cases = {row.get("case"): row for row in evidence_rows}
    observed = []
    for name in sorted(REQUIRED_PHASE_TWO_GAS_CASES):
        row = by_case[name]
        case = cases.get(name)
        if case is None or row.get("transactionHash") != case.get("transactionHash") \
                or row.get("blockHash") != case.get("blockHash"):
            raise ValueError("gas evidence is not bound to mandatory case: " + name)
        receipt_path = (run / case.get("receiptFile", "")).resolve()
        block_path = (run / case.get("blockFile", "")).resolve()
        transaction_path = (run / case.get("transactionFile", "")).resolve()
        if (not receipt_path.is_relative_to(run.resolve()) or not block_path.is_relative_to(run.resolve())
                or not receipt_path.is_file() or not block_path.is_file()
                or not transaction_path.is_relative_to(run.resolve()) or not transaction_path.is_file()):
            raise ValueError("gas evidence execution artifacts missing: " + name)
        receipt = json.loads(receipt_path.read_text())
        block = json.loads(block_path.read_text())
        if (receipt.get("transactionHash") != row.get("transactionHash")
                or receipt.get("blockHash") != row.get("blockHash")
                or block.get("hash") != row.get("blockHash")):
            raise ValueError("gas evidence execution artifacts drift: " + name)
        transaction = json.loads(transaction_path.read_text())
        used, block_limit = row.get("gasUsed"), row.get("blockGasLimit")
        limit, transaction_gas, chain_cap = (row.get(key) for key in
            ("effectiveGasLimit", "transactionGasLimit", "chainTransactionGasLimit"))
        headroom, minimum = row.get("gasHeadroomBps"), row.get("minimumHeadroomBps")
        if (not all(isinstance(value, int) and not isinstance(value, bool)
                    for value in (used, block_limit, limit, transaction_gas, chain_cap, headroom, minimum))
                or used != int(receipt.get("gasUsed", "0x0"), 16)
                or block_limit != int(block.get("gasLimit", "0x0"), 16)
                or chain_cap != policy["transactionGasLimit"]
                or limit != min(block_limit, chain_cap, policy["blockGasLimit"], transaction_gas)
                or transaction.get("hash") != row["transactionHash"]
                or transaction.get("blockHash") != row["blockHash"]
                or transaction_gas != int(transaction.get("gas", "0x0"), 16)
                or not used <= transaction_gas <= limit
                or used <= 0 or limit <= used or minimum < 1_000
                or headroom != (limit - used) * 10_000 // limit or headroom < minimum):
            raise ValueError("invalid Phase 2 gas headroom: " + name)
        if name not in TARGET_CAP_GAS_CASES and transaction_gas != ETHEREUM_TRANSACTION_GAS_LIMIT:
            raise ValueError("Ethereum-compatible gas case was not submitted with the 2**24 limit: " + name)
        observed.append(headroom)
    return {"cases": len(REQUIRED_PHASE_TWO_GAS_CASES), "minimumObservedHeadroomBps": min(observed)}


def check_impairment_evidence(run, requirements):
    """Require frozen-asset rollback, token-free exits, and preserved wallet rewards."""
    from execution_evidence import at_path, calls, read_inside, require
    rows = {row["case"]: row for row in map(json.loads,
            (run / "case-evidence.jsonl").read_text().splitlines())}
    failures = ("impaired-owner", "impaired-mint-blocked", "impaired-ordinary-blocked",
                "impaired-minimum", "impaired-locked", "impaired-reward-unauthorized", "impaired-reward-frozen")
    for name in failures:
        require(requirements[name]["status"] == "0x0"
                and "impairment" in requirements[name]["requiredState"], "impaired rollback evidence weakened")
    state = read_inside(run, rows["impaired-minimum"]["stateFile"])["before"]["impairment"]
    require(state["flagged"] is True and state["frozen"] is True, "asset was not impaired and frozen")
    successes = ("impaired-repay", "impaired-wallet-exit", "impaired-final-wallet-exit",
                 "impaired-reward-claim", "impaired-reward-replay", "impaired-reward-dust")
    for name in successes:
        require(requirements[name]["status"] == "0x1", "impaired settlement did not succeed")
        trace = read_inside(run, rows[name]["traceFile"])
        require(not any(call.get("to", "").lower() == state["asset"].lower()
                        for _, call, _ in calls(trace)), "impaired asset called during settlement")
    replay = rows["impaired-reward-replay"]
    call, _ = at_path(read_inside(run, replay["traceFile"]), replay["callPath"])
    require(call.get("output") == "0x" + "00" * 32, "repeated healthy reward claim paid twice")
    check_impaired_reward_evidence(run, rows, state["asset"])


def check_impaired_reward_evidence(run, rows, asset):
    from execution_evidence import at_path, read_inside, require
    from phase_two_runtime import data
    row = rows["impaired-reward-claim"]
    receipt = read_inside(run, row["receiptFile"])
    evidence = read_inside(run, "impaired-reward-claim.json")
    require(evidence["transactionHash"] == receipt["transactionHash"]
            and evidence["blockHash"] == receipt["blockHash"], "reward claim receipt binding differs")
    basket, reward_token, wallet = evidence["basket"], evidence["rewardToken"], evidence["wallet"]
    require(row["sender"].lower() == wallet.lower()
            and row["calldata"].lower() == data("claimBasketHolderReward(uint256,address)", basket, reward_token).lower(),
            "direct wallet reward terms differ")
    healthy, frozen, reserve = (int(evidence[k]) for k in ("healthyCredit", "frozenCredit", "frozenReserve"))
    require(healthy > 0 and 0 < frozen <= reserve and reward_token.lower() != asset.lower(),
            "mixed wallet reward evidence missing")
    claim_event = keccak(b"BasketHolderRewardClaimed(uint256,address,address,uint256)")
    require(any(log["address"].lower() == row["to"].lower() and log["topics"][0] == claim_event
                and list(map(lambda x: int(x, 16), log["topics"][1:])) == [basket, int(reward_token, 16), int(wallet, 16)]
                and int(log["data"], 16) == healthy for log in receipt["logs"]), "healthy wallet reward event missing")
    call, _ = at_path(read_inside(run, row["traceFile"]), row["callPath"])
    require(call.get("output") == "0x" + f"{healthy:064x}", "wallet reward claim return differs")
    views = list(map(json.loads, (run / "observed-views.jsonl").read_text().splitlines()))

    def observed(calldata, value, before=False):
        return any(view["to"].lower() == row["to"].lower()
                   and view["request"]["data"].lower() == calldata.lower()
                   and int(view["result"], 16) == value
                   and (int(view["blockNumber"], 16) < int(receipt["blockNumber"], 16)
                        if before else view["blockHash"] == receipt["blockHash"]) for view in views)

    frozen_earned = data("basketHolderEarned(uint256,address,address)", basket, wallet, asset)
    frozen_reserve = data("basketHolderRewardReserve(uint256,address)", basket, asset)
    healthy_earned = data("basketHolderEarned(uint256,address,address)", basket, wallet, reward_token)
    require(observed(frozen_earned, frozen, True) and observed(frozen_earned, frozen)
            and observed(frozen_reserve, reserve, True) and observed(frozen_reserve, reserve)
            and observed(healthy_earned, 0), "per-asset claim and retained credit observations missing")


def check_conversion_immutables(artifact, values, candidate, pool_manager, role):
    expected = {"poolManager": pool_manager, "core": candidate["diamond"]}
    if role == "conversionFacet":
        expected = dict(manager=pool_manager,
                        **{key: candidate[key] for key in ("conversionHook", "conversionZap", "conversionRouter")})
    elif role in ("conversionZap", "conversionRouter"):
        expected["hook"] = candidate["conversionHook"]
    check_named_immutables(artifact, values, expected)


def check_combined_inventory(run, destination, code_at, candidate, commit, pin):
    from phase_two_runtime import selector
    rows = json.loads((run / "phase-two-selector-inventory.json").read_text())
    if len(rows) != SELECTOR_COUNT or len({row["selector"] for row in rows}) != SELECTOR_COUNT:
        raise ValueError("combined rehearsal selector evidence is incomplete or duplicated")
    artifacts = {}

    def frozen(name):
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
            raise ValueError("invalid frozen artifact name")
        if name not in artifacts:
            artifacts[name] = json.loads((destination / "contracts" / name / "artifact.json").read_text())
        return artifacts[name]

    runtime = json.loads((run / "candidate-runtime-checks.json").read_text())
    by_role = {row["role"]: row for row in runtime}
    if set(by_role) != set(CANDIDATE_ROLES) or len(by_role) != len(runtime):
        raise ValueError("combined candidate deployment evidence is incomplete")
    bindings = json.loads((ROOT / "deployments/robinhood-chain-4663.json").read_text())
    pool_manager = bindings["contracts"]["poolManager"]["address"]
    contracts = {}
    for role, name in CANDIDATE_ROLES.items():
        address = candidate[role].lower()
        code = code_at(address)
        values = check_runtime(frozen(name), code)
        if by_role[role]["address"].lower() != address or by_role[role]["runtimeKeccak"] != keccak(code):
            raise ValueError("combined deployed runtime evidence drift: " + role)
        if role in CONVERSION_ROLES:
            check_conversion_immutables(frozen(name), values, candidate, pool_manager, role)
        contracts[name] = dict(artifact=name, address=address, runtimeKeccak=by_role[role]["runtimeKeccak"],
                               immutableValues=values)
    facets = {}
    for row in rows:
        name, selected, address = row["facet"], row["selector"], row["facetAddress"].lower()
        expected = ["0x" + frozen(name)["methodIdentifiers"][signature] for signature in row["signatures"]]
        if expected != [selected]:
            raise ValueError("combined selector differs from frozen facet artifact")
        entry = facets.setdefault(name, dict(artifact=name, address=address, selectors=[]))
        if entry["address"] != address:
            raise ValueError("combined selectors for one facet use multiple deployments")
        entry["selectors"].append(selected)
    if len(facets) != FACET_COUNT or len({entry["address"] for entry in facets.values()}) != FACET_COUNT:
        raise ValueError("combined rehearsal facet inventory mismatch")
    conversion = facets["BasketConversionFacet"]
    if (conversion["address"] != candidate["conversionFacet"].lower()
            or set(conversion["selectors"]) != {selector(signature) for signature in CONVERSION_SIGNATURES}):
        raise ValueError("combined rehearsal conversion facet or selectors drift")
    for name, entry in facets.items():
        code = code_at(entry["address"])
        values = check_runtime(frozen(name), code)
        if name != "BasketConversionFacet" and values:
            raise ValueError("unexpected immutables in an installed facet: " + name)
        contracts["facet-" + name] = dict(entry, selectors=sorted(entry["selectors"]), runtimeKeccak=keccak(code))
    return dict(contracts=contracts, facetCount=FACET_COUNT, selectorCount=SELECTOR_COUNT, sourceCommit=commit,
                forkBlock=pin[0], forkBlockHash=pin[1])


def check_upgrade_evidence(run, cases, candidate, fixture):
    from execution_evidence import read_inside, require
    from phase_two_runtime import ZERO, selector
    row = cases["upgrade-late-rollback"]
    require(row["status"] == "0x0" and "upgradeHooks" in row["requiredState"], "upgrade rollback evidence weakened")
    cut = cases["upgrade-cut"]
    earlier = [(call["to"].lower(), call["selector"].lower()) for call in row["requiredCalls"]]
    require(earlier == [(cut["to"].lower(), cut["selector"].lower())]
            and cut["status"] == "0x1" and cut["selector"] == selector("diamondCut((address,uint8,bytes4[])[],address,bytes)"),
            "upgrade rollback never reached the combined cut before the clean retry")
    state = read_inside(run, row["stateFile"])
    transition = read_inside(run, "combined-upgrade-state.json")
    before, after = transition["before"], transition["after"]
    require(state["before"]["upgradeHooks"] == state["after"]["upgradeHooks"] == before
            and transition["cutTransactionHash"] == cut["transactionHash"], "combined upgrade retry evidence drift")
    pools = {pool["poolId"] for pool in fixture["legacyPools"]}
    require(set(before["pools"]) == set(after["pools"]) == pools and before["pools"] == after["pools"],
            "legacy registrations missing from upgrade evidence")
    require(before["conversionFacet"] == ZERO and after["conversionFacet"].lower() == candidate["conversionFacet"].lower()
            and int(before["phaseWord"], 16) & 0xff == 1 and int(after["phaseWord"], 16) & 0xff == 2
            and int(before["safeNonce"]) + 1 == int(after["safeNonce"])
            and before["poolCreationFee"] == int(state["before"]["topology"]["fee"])
            and after["poolCreationFee"] == 0, "rollback and retry phase, fee or Safe nonce evidence drift")
    require(set(before["hooks"]) == set(after["hooks"]) == {"generalHook", "generalHookV2", "basketHook"},
            "missing V1, V2 or Basket hook rollback evidence")
    require(after["hooks"]["generalHook"] == before["hooks"]["generalHook"],
            "clean cut changed V1 fees, claims or registrations")
    for role, hook in before["hooks"].items():
        require(hook["address"].lower() == candidate[role].lower() and set(hook["pools"]) == pools
                and len(hook["rates"]) == 2 and len(hook["basketAllocation"]) == 4
                and (role == "basketHook" or len(hook["generalAllocation"]) == 3),
                "hook rollback policy evidence incomplete: " + role)
        require(all(pool["registration"][4] == (role == "generalHook") for pool in hook["pools"].values()),
                "legacy registration assigned to the wrong hook")
        weth = candidate["weth"].lower()
        currencies = {ZERO, weth, *(view[1][side].lower() for view in before["pools"].values() for side in (0, 1))}
        require(set(hook["books"]) == currencies and all(set(book) == {"pending", "liability", "claims"}
                for book in hook["books"].values()), "hook rollback books are incomplete: " + role)
        require(after["hooks"][role]["pools"] == hook["pools"] and after["hooks"][role]["books"] == hook["books"],
                "clean cut reassigned a legacy registration or claim: " + role)
    return sha(canonical(transition))


def check_conversion_round_trip(run, cases, candidate):
    from execution_evidence import at_path, read_inside, require
    from phase_two_runtime import selector
    evidence = read_inside(run, "conversion-round-trip.json")
    before, bought, sold = (evidence[phase] for phase in ("before", "bought", "sold"))
    require(before["supply"] == before["shares"] == sold["supply"] == sold["shares"] == 0
            and bought["supply"] == bought["shares"] == evidence["shares"] > 0
            and before["backing"] == sold["backing"] == [0, 0] and len(bought["backing"]) == 2
            and all(amount > 0 for amount in bought["backing"])
            and all(state["zapShares"] == state["zapQuote"] == 0 for state in (before, bought, sold)),
            "conversion round trip supply or backing drift")
    paid, received = before["quote"] - bought["quote"], sold["quote"] - bought["quote"]
    require(0 < paid <= evidence["maximum"] and 0 < evidence["minimum"] <= received,
            "conversion round trip amounts outside bounds")
    for direction, amount in (("buy", paid), ("sell", received)):
        row = cases["conversion-" + direction]
        call, _ = at_path(read_inside(run, row["traceFile"]), row["callPath"])
        require(row["to"].lower() == candidate["conversionZap"].lower() and row["status"] == "0x1"
                and row["transactionHash"] == evidence[direction + "Hash"]
                and row["selector"] == selector(direction + "(bytes32,uint256,address,(uint256,uint256,uint256[],bool,(address[],(address,address,uint24,int24,address)[],bytes[])[]))")
                and row["calldata"][10:74].lower() == evidence["poolId"][2:].lower()
                and int(row["calldata"][74:138], 16) == evidence["shares"]
                and int(call["output"], 16) == amount, "conversion round trip receipt or payout mismatch")
    return sha(canonical(evidence))


def check_rehearsal_run(destination, commit, profile, pin, env, artifact_root):
    from execution_evidence import local_rpc, read_inside, validate_cases, require
    from importlib.util import module_from_spec, spec_from_file_location
    from phase_two_runtime import REWARD_SWAPS, selector, validate_reward_funding
    spec = spec_from_file_location("phase_two", HELPERS / "phase-two.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    env = {**env, **{BLOCK_ENV: str(pin[0]), HASH_ENV: pin[1]}, "STATICS_REHEARSAL_QUALIFICATION": "true",
           "STATICS_REHEARSAL_ARTIFACT_ROOT": str(artifact_root)}
    rpc_url = env["STATICS_REHEARSAL_RPC_URL"]
    current = artifact_root / "current.env"
    try:
        with (destination / f"phase-two-rehearsal-{profile}.log").open("w") as log:
            run_logged([str(ROOT / "scripts/phase-two-rehearsal/run-all.sh")], log, env)
        require(current.is_file(), "fresh rehearsal run pointer missing")
        run = rehearsal_run_path(current, artifact_root)
        summary = json.loads((run / "summary.json").read_text())
        later = run / "later-morpho"
        morpho = json.loads((later / "summary.json").read_text())
        fixture = json.loads((ROOT / "test/fixtures/immutable-hooks-phase-one.json").read_text())
        require(summary.get("status") == "pass" and summary.get("kind") == "local-anvil-fork"
                and summary.get("sourceCommit") == commit and (summary.get("forkBlock"), summary.get("forkBlockHash")) == pin
                and summary.get("facetCount") == FACET_COUNT and summary.get("selectorCount") == SELECTOR_COUNT
                and summary.get("mandatoryCases") == len(module.MANDATORY), "Phase 2 rehearsal summary drift")
        require(morpho.get("status") == "pass" and morpho.get("kind") == "local-anvil-later-morpho"
                and morpho.get("sourceCommit") == commit and (morpho.get("forkBlock"), morpho.get("forkBlockHash")) == pin,
                "later Morpho rehearsal summary drift")
        requirements = json.loads((run / "case-requirements.json").read_text())
        require(set(requirements) == module.MANDATORY, "Phase 2 mandatory case set drift")
        cases = {row["case"]: row for row in validate_cases(run, requirements)}
        check_impairment_evidence(run, requirements)
        gas = check_gas_evidence(run, summary)
        morpho_spec = spec_from_file_location("morpho_rehearsal", HELPERS / "morpho-rehearsal.py")
        morpho_module = module_from_spec(morpho_spec)
        morpho_spec.loader.exec_module(morpho_module)
        require(morpho.get("mandatoryCases") == len(morpho_module.MANDATORY), "later Morpho case count drift")
        later_requirements = json.loads((later / "case-requirements.json").read_text())
        require(set(later_requirements) == morpho_module.MANDATORY, "later Morpho mandatory case set drift")
        validate_cases(later, later_requirements)
        candidate = json.loads((run / "candidate.json").read_text())
        require(candidate["diamond"].lower() == fixture["diamond"].lower()
                and candidate["generalHook"].lower() == fixture["legacyHook"].lower()
                and candidate["generalHookV2"].lower() != fixture["legacyHook"].lower(),
                "pinned rehearsal did not supply the original Diamond and a separate General V2 deployment")
        legacy_weth = local_rpc(rpc_url, "eth_call", [{"to": candidate["generalHook"], "data": selector("weth()")}, "latest"])
        require(len(legacy_weth) == 66, "legacy WETH binding missing")
        candidate["weth"] = "0x" + legacy_weth[-40:]
        upgrade = check_upgrade_evidence(run, cases, candidate, fixture)
        conversion = check_conversion_round_trip(run, cases, candidate)
        funding = validate_reward_funding(read_inside(run, "multi-pool-funding.json"),
            read_inside(run, cases["multi-pool-funding"]["receiptFile"]),
            {name: read_inside(run, cases[name]["receiptFile"]) for labels in REWARD_SWAPS.values() for name in labels},
            candidate)

        def code_at(address):
            return hexbytes(local_rpc(rpc_url, "eth_getCode", [address, "latest"]))

        checked = check_combined_inventory(run, destination, code_at, candidate, commit, pin)
        save(destination / f"combined-contracts-{profile}.json", checked)
        return dict(kind="pinned-combined-cast-anvil", sourceCommit=commit, run=str(run),
                    facetCount=FACET_COUNT, selectorCount=SELECTOR_COUNT, checkedSha256=sha(canonical(checked)),
                    phaseTwoCases=summary["mandatoryCases"], laterMorphoCases=morpho["mandatoryCases"],
                    maximumBasketGas=gas, upgradeStateSha256=upgrade, conversionRoundTripSha256=conversion,
                    rewardFunding=funding, forkBlock=pin[0], forkBlockHash=pin[1],
                    phaseTwoSummarySha256=sha(canonical(summary)), laterMorphoSummarySha256=sha(canonical(morpho)))
    finally:
        if current.is_file():
            run = rehearsal_run_path(current, artifact_root)
            state = dict(line.split("=", 1) for line in (run / "state.env").read_text().splitlines())
            if state["RPC_URL"] == rpc_url and re.fullmatch(rf"statics-p1-[0-9]{{8}}T[0-9]{{6}}Z-{profile}", state["ANVIL_SESSION"]):
                subprocess.run(["tmux", "kill-session", "-t", "=" + state["ANVIL_SESSION"]],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def check_rehearsal(destination, commit):
    """Require the historical and recent combined rehearsals on isolated Anvil forks."""
    root = Path(os.environ.get("STATICS_REHEARSAL_ARTIFACT_ROOT", ROOT / "artifacts/phase-two-rehearsal")).resolve()
    historical_url = os.environ.get("STATICS_REHEARSAL_RPC_URL", "http://127.0.0.1:18545")
    recent_url = os.environ.get("STATICS_REHEARSAL_SECONDARY_RPC_URL", "http://127.0.0.1:18547")
    if historical_url == recent_url:
        raise ValueError("combined rehearsal Anvil listeners must be distinct")
    profiles = {"historical": (historical_pin(), historical_url), "recent": (RECENT_PIN, recent_url)}
    # Each child owns its local port, retained evidence, compiler and broadcast directories.
    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = {}
        for profile, (pin, url) in profiles.items():
            artifact_root = root / f"{destination.name}-{commit[:12]}" / profile
            artifact_root.mkdir(parents=True, exist_ok=False)
            environment = {**os.environ, "STATICS_REHEARSAL_RPC_URL": url,
                           "STATICS_REHEARSAL_ANVIL_SESSION_SUFFIX": profile}
            futures[profile] = workers.submit(
                check_rehearsal_run, destination, commit, profile, pin, environment, artifact_root)
        results = {profile: future.result() for profile, future in futures.items()}
    def routes(profile):
        contracts = json.loads((destination / f"combined-contracts-{profile}.json").read_text())["contracts"]
        return {name: entry["selectors"] for name, entry in contracts.items() if name.startswith("facet-")}
    if routes("historical") != routes("recent"):
        raise ValueError("combined selectors route to different artifacts at the two fork pins")
    save(destination / "phase-two-rehearsal.json", results)
    return results


def freeze(destination, qualification=None):
    names = (*IPFS_NAMES, *CONVERSION_ROLES.values())
    status = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=all"], cwd=ROOT, text=True).splitlines()
    if any(not row[3:].startswith(".solidity-auditor/") for row in status):
        raise ValueError("commit the complete candidate before freezing")
    if not os.environ.get("ROBINHOOD_MAINNET"):
        raise ValueError("load the canonical private RPC environment before running the gate")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=False)
    build = destination / "build"
    roots = ["src/facets", "src/position/PositionNFTFacet.sol", "src/diamond/StaticsInterfaceInit.sol",
             "src/liquidity/StaticsSwapFeeHookV2.sol",
             "src/liquidity/StaticsBasketHook.sol", "src/liquidity/StaticsBasketTokenFactory.sol",
             "src/liquidity/StaticsBasketRewardLedgerDeployer.sol", "src/tokens/StaticsBasketRewardLedger.sol",
             "src/liquidity/StaticsLiquidityManager.sol", "src/diamond/StaticsPublicHookReleaseInit.sol"]
    roots.extend("src/" + ("facets/" if name.endswith("Facet") else "liquidity/") + name + ".sol"
                 for name in CONVERSION_ROLES.values())
    with (destination / "build.log").open("w") as log:
        # Importers of IPFS-restricted roots use this profile in the typed dry run.
        # Pin the same metadata mode for every artifact in this isolated release.
        environment = {**os.environ, "FOUNDRY_BYTECODE_HASH": "ipfs", "FOUNDRY_CBOR_METADATA": "true"}
        subprocess.run(["forge", "build", *roots, "--use", "0.8.33", "--out", str(build / "out"),
                        "--cache-path", str(build / "cache"), "--build-info", "--build-info-path", str(build / "info")],
                       cwd=ROOT, env=environment, stdout=log, stderr=subprocess.STDOUT, check=True)
    reproduced = {}
    compiler = pinned_compiler()
    infos = [json.loads(p.read_text()) for p in sorted((build / "info").glob("*.json"))]
    artifacts = {}
    for path in sorted((build / "out").rglob("*.json")):
        a = json.loads(path.read_text())
        metadata = a.get("metadata")
        if not isinstance(metadata, dict):
            continue
        target = metadata["settings"]["compilationTarget"]
        if len(target) != 1:
            continue
        source, name = next(iter(target.items()))
        if not (is_facet(source) or name in names or name in
                ("StaticsLiquidityManager", "StaticsPublicHookReleaseInit")):
            continue
        creation = hexbytes(a["bytecode"]["object"])
        runtime = hexbytes(a["deployedBytecode"]["object"])
        if not creation:
            continue
        settings = metadata["settings"]
        enforce_ipfs_metadata(settings, creation, runtime)
        if metadata["compiler"]["version"] != "0.8.33+commit.64118f21" or settings.get("evmVersion") != "cancun":
            raise ValueError(f"compiler drift: {name}")
        if settings.get("optimizer") != {"enabled": True, "runs": 200} or settings.get("viaIR", False):
            raise ValueError(f"codegen drift: {name}")
        # Select the build-info whose complete output metadata matches this exact artifact/profile.
        info = next((i for i in infos if i.get("output", {}).get("contracts", {}).get(source, {}).get(name, {}).get("metadata") == a["rawMetadata"]), None)
        if info is None:
            raise ValueError(f"no exact standard JSON input: {name}")
        standard = {k: info["input"][k] for k in ("language", "sources", "settings")}
        if any("content" not in value for value in standard["sources"].values()):
            raise ValueError("source bundle contains URL-only input")
        input_digest = sha(canonical(standard))
        if input_digest not in reproduced:
            output = subprocess.run([str(compiler), "--standard-json"], input=canonical(standard),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
            result = json.loads(output.stdout)
            if any(error.get("severity") == "error" for error in result.get("errors", [])):
                raise ValueError("independent source reproduction failed")
            declarations = {}
            def collect(node):
                if isinstance(node, dict):
                    if node.get("nodeType") == "VariableDeclaration" and node.get("mutability") == "immutable":
                        declarations[str(node["id"])] = node["name"]
                    for child in node.values():
                        collect(child)
                elif isinstance(node, list):
                    for child in node:
                        collect(child)
            collect(result.get("sources", {}))
            reproduced[input_digest] = (result["contracts"], declarations)
        contracts, declarations = reproduced[input_digest]
        exact = contracts[source][name]
        enforce_reproduction(a, exact)

        directory = destination / "contracts" / name
        if name in artifacts:
            if artifacts[name]["creationKeccak"] != keccak(creation):
                raise ValueError(f"ambiguous compiler profiles: {name}")
            continue
        save(directory / "standard-input.json", standard)
        save(directory / "metadata.json", metadata)
        frozen = {k: a[k] for k in ("abi", "bytecode", "deployedBytecode", "methodIdentifiers")}
        frozen["immutableNames"] = {key: declarations[key] for key in a["deployedBytecode"].get("immutableReferences", {})}
        save(directory / "artifact.json", frozen)
        constructor = next((v["inputs"] for v in a["abi"] if v.get("type") == "constructor"), [])
        entry = {"source": source, "name": name, "compiler": metadata["compiler"]["version"],
                 "creationKeccak": keccak(creation), "runtimeTemplateKeccak": keccak(runtime),
                 "creationBytes": len(creation), "runtimeBytes": len(runtime), "ipfs": True,
                 "constructor": constructor, "immutableReferences": a["deployedBytecode"].get("immutableReferences", {}),
                 "inputSha256": sha(canonical(standard)), "artifactSha256": sha(canonical(json.loads((directory / "artifact.json").read_text())))}
        if len(runtime) > 24_576:
            raise ValueError(f"EIP-170 overflow: {name}")
        artifacts[name] = entry
    for name in names:
        if name not in artifacts:
            raise ValueError(f"missing release root: {name}")
    # Assert the factory runtime embeds the same metadata-bearing token creation payload.
    def creation_of(name):
        return hexbytes(json.loads((destination / "contracts" / name / "artifact.json").read_text())["bytecode"]["object"])
    factory = "StaticsBasketTokenFactory"
    code = creation_of(factory)
    if len(code) + 64 > 49_152:
        raise ValueError(f"EIP-3860 overflow: {factory}")
    factory_artifact = json.loads((destination / "contracts" / factory / "artifact.json").read_text())
    enforce_embedded_token(hexbytes(factory_artifact["deployedBytecode"]["object"]),
                           creation_of("StaticsBasketToken"))
    deployer = "StaticsBasketRewardLedgerDeployer"
    deployer_artifact = json.loads((destination / "contracts" / deployer / "artifact.json").read_text())
    enforce_embedded_wallet_rewards(
        code, creation_of(deployer), hexbytes(deployer_artifact["deployedBytecode"]["object"]),
        creation_of("StaticsBasketRewardLedger"),
    )
    dry_run = simulate(destination, artifacts, commit)
    foundry_suites = check_combined_foundry(destination)
    rehearsal = check_rehearsal(destination, commit)
    extra_evidence = qualification(destination, commit) if qualification else None
    if (any(not row[3:].startswith(".solidity-auditor/") for row in
            subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=all"], cwd=ROOT, text=True).splitlines())
            or subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip() != commit):
        raise ValueError("candidate changed during release build")
    manifest = {"format": 1, "compilerBinarySha256": sha(compiler.read_bytes()), "independentReproduction": True,
                "commit": commit, "dryRun": dry_run, "rehearsal": rehearsal, "combinedFoundry": foundry_suites,
                "foundry": subprocess.check_output(["forge", "--version"], text=True).strip(),
                "dependencies": subprocess.check_output(["git", "submodule", "status", "--recursive"], cwd=ROOT, text=True).splitlines(),
                "contracts": artifacts, "deployment": "TO_FILL_AFTER_DEPLOYMENT"}
    if extra_evidence is not None:
        manifest["conversion"] = extra_evidence
    manifest["releaseId"] = sha(canonical(manifest))
    save(destination / "manifest.json", manifest)
    print(json.dumps({"releaseId": manifest["releaseId"], "contracts": len(artifacts), "bundle": str(destination)}))



def enforce_reproduction(artifact, compiled):
    if (hexbytes(artifact["bytecode"]["object"]) != hexbytes(compiled["evm"]["bytecode"]["object"])
            or hexbytes(artifact["deployedBytecode"]["object"]) != hexbytes(compiled["evm"]["deployedBytecode"]["object"])
            or artifact["deployedBytecode"].get("immutableReferences", {}) != compiled["evm"]["deployedBytecode"].get("immutableReferences", {})
            or artifact["rawMetadata"] != compiled["metadata"]):
        raise ValueError("frozen source does not reproduce exact deployment bytecode/metadata")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", help="new isolated release directory; requires a clean committed candidate")
    args = parser.parse_args()
    try:
        freeze(args.destination)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Pre-deployment gate failed: {exc}\n")


if __name__ == "__main__":
    main()
