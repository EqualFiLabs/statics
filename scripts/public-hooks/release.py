#!/usr/bin/env python3
"""Pre-deployment gate: freeze and independently reproduce exact release bytecode."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
HELPERS = ROOT / "scripts/phase-one-rehearsal/helpers"
sys.path.insert(0, str(HELPERS))
sys.path.append(str(Path(__file__).resolve().parent))
from phase_two_pin import (BLOCK_ENV, HASH_ENV, CANDIDATE_ROLES, CONVERSION_ROLES, CONVERSION_FACET_SIGNATURES,
                           CONVERSION_ZAP_ARGS, CREDIT_FACET_SIGNATURES, CREDIT_SIGNATURES, LENDING_FACET_SIGNATURES,
                           LENDING_RECOVERY_FACET_SIGNATURES, FACET_COUNT, SELECTOR_COUNT, CHAIN_ID, capture_pin, fork_pin)
from rehearsal_rpc import loopback_port, redact, rpc_identities, upstream_url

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
REHEARSAL_SUBMODULES = {
    "lib/createx", "lib/forge-std", "lib/halmos-cheatcodes", "lib/openzeppelin-contracts",
    "lib/openzeppelin-contracts-upgradeable", "lib/v4-periphery", "lib/v4-periphery/lib/permit2",
    "lib/v4-periphery/lib/v4-core", "lib/v4-periphery/lib/v4-core/lib/openzeppelin-contracts",
    "lib/v4-periphery/lib/v4-core/lib/solmate", "verification/morpho/vendor/morpho-blue",
}


def run_logged(arguments, log, environment):
    """Persist child diagnostics only after removing private RPC identities."""
    endpoint = environment.get("ROBINHOOD_MAINNET", "")
    secrets = rpc_identities(endpoint) if endpoint else []
    with subprocess.Popen(arguments, cwd=ROOT, env=environment, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors="replace") as process:
        for line in process.stdout:
            log.write(redact(line, secrets))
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
        raise ValueError("deployed runtime length differs from frozen artifact")
    values = {}
    executable_length = len(template) - 53 if metadata_ipfs(template) else len(template)
    if metadata_ipfs(template) and not metadata_ipfs(deployed):
        raise ValueError("deployed runtime is missing its IPFS CBOR trailer")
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
        raise ValueError("deployed runtime or metadata differs from frozen artifact")
    return values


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


def rehearsal_run_path(current, artifact_root):
    lines = current.read_text().splitlines()
    if len(lines) != 1 or not lines[0].startswith("RUN_DIR="):
        raise ValueError("rehearsal run pointer invalid")
    fields = shlex.split(lines[0])
    if len(fields) != 1 or fields[0] == "RUN_DIR=":
        raise ValueError("rehearsal run pointer invalid")
    run = Path(fields[0].split("=", 1)[1])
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


def _impaired_claim_return(healthy_credit):
    # The rehearsal basket has the BasketToken and two constituents.
    return "0x" + "".join(f"{value:064x}" for value in (32, 3, healthy_credit, 0, 0))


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
    require(call.get("output") == _impaired_claim_return(0), "repeated healthy reward claim paid twice")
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
            and row["calldata"].lower() == data("claimBasketHolderRewards(uint256,uint32)", basket, 1).lower(),
            "direct wallet reward terms differ")
    healthy, frozen, reserve = (int(evidence[k]) for k in ("healthyCredit", "frozenCredit", "frozenReserve"))
    require(healthy > 0 and 0 < frozen <= reserve and reward_token.lower() != asset.lower(),
            "mixed wallet reward evidence missing")
    claim_event = keccak(b"BasketHolderRewardClaimed(uint256,address,address,uint256)")
    require(any(log["address"].lower() == row["to"].lower() and log["topics"][0] == claim_event
                and list(map(lambda x: int(x, 16), log["topics"][1:])) == [basket, int(reward_token, 16), int(wallet, 16)]
                and int(log["data"], 16) == healthy for log in receipt["logs"]), "healthy wallet reward event missing")
    call, _ = at_path(read_inside(run, row["traceFile"]), row["callPath"])
    require(call.get("output") == _impaired_claim_return(healthy), "wallet reward claim return differs")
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
    elif role in CREDIT_FACET_SIGNATURES:
        expected = {}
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
    from combined_bindings import check_bindings
    check_bindings(sys.modules[__name__], run, candidate, contracts, frozen, code_at)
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
            or set(conversion["selectors"]) != {selector(signature) for signature in CONVERSION_FACET_SIGNATURES}):
        raise ValueError("combined rehearsal conversion facet or selectors drift")
    for role, signatures in CREDIT_FACET_SIGNATURES.items():
        credit = facets[CANDIDATE_ROLES[role]]
        if credit["address"] != candidate[role].lower() or set(credit["selectors"]) != {
            selector(signature) for signature in signatures
        }:
            raise ValueError("combined rehearsal credit conversion facet or selectors drift")
    for name, signatures in (("LendingFacet", LENDING_FACET_SIGNATURES),
                             ("LendingRecoveryFacet", LENDING_RECOVERY_FACET_SIGNATURES)):
        if set(facets.get(name, {}).get("selectors", [])) != {selector(signature) for signature in signatures}:
            raise ValueError("combined rehearsal lending selectors drift: " + name)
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
            and before["creditFacets"] == [ZERO] * len(CREDIT_SIGNATURES)
            and [address.lower() for address in after["creditFacets"]]
                == [candidate[role].lower() for role, signatures in CREDIT_FACET_SIGNATURES.items()
                    for _ in signatures]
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
                and row["selector"] == selector(direction + CONVERSION_ZAP_ARGS)
                and row["calldata"][10:74].lower() == evidence["poolId"][2:].lower()
                and int(row["calldata"][74:138], 16) == evidence["shares"]
                and int(call["output"], 16) == amount, "conversion round trip receipt or payout mismatch")
    return sha(canonical(evidence))


def check_rehearsal_run(destination, commit, pin, env, artifact_root):
    from execution_evidence import local_rpc, read_inside, validate_cases, require
    from importlib.util import module_from_spec, spec_from_file_location
    from phase_two_runtime import REWARD_SWAPS, selector, validate_reward_funding
    spec = spec_from_file_location("phase_two", HELPERS / "phase-two.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    env = {**env, **{BLOCK_ENV: str(pin[0]), HASH_ENV: pin[1]}, "STATICS_REHEARSAL_QUALIFICATION": "true",
           "STATICS_REHEARSAL_ARTIFACT_ROOT": str(artifact_root), "STATICS_REHEARSAL_RELEASE_DIR": str(destination)}
    rpc_url = env["STATICS_REHEARSAL_RPC_URL"]
    current = artifact_root / "current.env"
    try:
        with (destination / "phase-two-rehearsal.log").open("w") as log:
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
        from wallet_evidence import check_wallet_cases
        from credit_evidence import check_credit_cases
        wallets = check_wallet_cases(run, candidate, fixture)
        require(wallets == summary["walletCases"], "wallet evidence changed after execution")
        credits = check_credit_cases(run, candidate, fixture, wallets["postUpgradeBlock"])
        require(credits == summary["creditCases"], "credit evidence changed after execution")
        module.check_lifecycle(cases, wallets["postUpgradeBlock"])
        upgrade = check_upgrade_evidence(run, cases, candidate, fixture)
        conversion = check_conversion_round_trip(run, cases, candidate)
        funding = validate_reward_funding(read_inside(run, "multi-pool-funding.json"),
            read_inside(run, cases["multi-pool-funding"]["receiptFile"]),
            {name: read_inside(run, cases[name]["receiptFile"]) for labels in REWARD_SWAPS.values() for name in labels},
            candidate)

        def code_at(address):
            return hexbytes(local_rpc(rpc_url, "eth_getCode", [address, "latest"]))

        checked = check_combined_inventory(run, destination, code_at, candidate, commit, pin)
        save(destination / "combined-contracts.json", checked)
        return dict(chainId=CHAIN_ID, kind="pinned-combined-cast-anvil", sourceCommit=commit, run=str(run),
                    facetCount=FACET_COUNT, selectorCount=SELECTOR_COUNT, checkedSha256=sha(canonical(checked)),
                    phaseTwoCases=summary["mandatoryCases"], laterMorphoCases=morpho["mandatoryCases"],
                    maximumBasketGas=gas, upgradeStateSha256=upgrade, conversionRoundTripSha256=conversion,
                    rewardFunding=funding, walletCases=wallets, creditCases=credits, forkBlock=pin[0], forkBlockHash=pin[1],
                    phaseTwoSummarySha256=sha(canonical(summary)), laterMorphoSummarySha256=sha(canonical(morpho)))
    finally:
        if current.is_file():
            run = rehearsal_run_path(current, artifact_root)
            state = dict(line.split("=", 1) for line in (run / "state.env").read_text().splitlines())
            session = state.get("ANVIL_SESSION", "")
            if state.get("RPC_URL") == rpc_url and re.fullmatch(r"statics-p1-[0-9]{8}T[0-9]{6}Z-[0-9]+-phase-two", session):
                subprocess.run(["tmux", "-L", session, "kill-session", "-t", "=" + session],
                               env={key: value for key, value in env.items() if key != "ROBINHOOD_MAINNET"},
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def check_rehearsal(destination, commit):
    pin = capture_pin(os.environ)
    root = Path(os.environ.get("STATICS_REHEARSAL_ARTIFACT_ROOT", ROOT / "artifacts/phase-two-rehearsal")).resolve()
    artifact_root = root / f"{destination.name}-{commit[:12]}"
    artifact_root.mkdir(parents=True, exist_ok=False)
    environment = {**os.environ, "STATICS_REHEARSAL_ANVIL_SESSION_SUFFIX": "phase-two",
                   "STATICS_REHEARSAL_RPC_URL": os.environ.get("STATICS_REHEARSAL_RPC_URL", "http://127.0.0.1:18545")}
    save(destination / "fork.json", dict(chainId=CHAIN_ID, forkBlock=pin[0], forkBlockHash=pin[1]))
    print(f"Robinhood mainnet fork {pin[0]} {pin[1]}", flush=True)
    return check_rehearsal_run(destination, commit, pin, environment, artifact_root)


def candidate_commit():
    status = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=all",
                                      "--ignore-submodules=none"], cwd=ROOT, text=True).splitlines()
    if status:
        raise ValueError("commit the complete candidate before freezing")
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()


def check_toolchain():
    expected = (ROOT / ".foundry-version").read_text().strip()
    for binary in ("forge", "cast", "anvil"):
        version = subprocess.check_output([binary, "--version"], cwd=ROOT, text=True).splitlines()[0]
        if version.split() != [binary, "Version:", expected.removeprefix("v")]:
            raise ValueError(f"{binary} must match the repository Foundry pin {expected}")
    dependencies = subprocess.check_output(["git", "submodule", "status", "--recursive"], cwd=ROOT, text=True)
    available = {line[1:].split()[1] for line in dependencies.splitlines() if line.startswith(" ")}
    missing = sorted(REHEARSAL_SUBMODULES - available)
    if missing:
        raise ValueError("initialize the documented rehearsal submodules at their pinned revisions: " + ", ".join(missing))


def freeze(destination, qualification):
    names = (*IPFS_NAMES, *CONVERSION_ROLES.values())
    try:
        upstream_url(os.environ)
        loopback_port(os.environ.get("STATICS_REHEARSAL_RPC_URL", "http://127.0.0.1:18545"))
        if BLOCK_ENV in os.environ or HASH_ENV in os.environ:
            fork_pin(os.environ)
        commit = candidate_commit()
        check_toolchain()
        destination = Path(destination).resolve()
        if destination.is_relative_to(ROOT) and subprocess.run(
                ["git", "check-ignore", "-q", "--", str(destination.relative_to(ROOT))], cwd=ROOT).returncode:
            raise ValueError("choose an ignored evidence directory under .tooling/basket-conversion")
        destination.mkdir(parents=True, exist_ok=False)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    except FileExistsError:
        raise SystemExit("choose a new evidence directory for this run") from None
    build = destination / "build"
    roots = ["src/facets", "src/position/PositionNFTFacet.sol", "src/diamond/StaticsInterfaceInit.sol",
             "src/liquidity/StaticsSwapFeeHookV2.sol",
             "src/liquidity/StaticsBasketHook.sol", "src/liquidity/StaticsBasketTokenFactory.sol",
             "src/liquidity/StaticsBasketRewardLedgerDeployer.sol", "src/tokens/StaticsBasketRewardLedger.sol",
             "src/liquidity/StaticsLiquidityManager.sol", "src/diamond/StaticsPublicHookReleaseInit.sol"]
    roots.extend("src/" + ("facets/" if name.endswith("Facet") else "liquidity/") + name + ".sol"
                 for name in CONVERSION_ROLES.values())
    with (destination / "build.log").open("w") as log:
        # Pin the same metadata mode for every artifact in this isolated release.
        environment = {**os.environ, "FOUNDRY_PROFILE": "default", "FOUNDRY_BYTECODE_HASH": "ipfs",
                       "FOUNDRY_CBOR_METADATA": "true"}
        environment.pop("ROBINHOOD_MAINNET")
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
    rehearsal = check_rehearsal(destination, commit)
    extra_evidence = qualification(destination, commit, rehearsal)
    from selector_evidence import collect_witnesses, report, validate_coverage
    original = json.loads((ROOT / "test/fixtures/immutable-hooks-phase-one.json").read_text())
    coverage = report(destination, rehearsal, extra_evidence, original)
    save(destination / "selector-coverage.json", coverage)
    witnesses = collect_witnesses(destination, rehearsal["run"], coverage)
    checked = json.loads((destination / "combined-contracts.json").read_text())
    validate_coverage(destination, checked, original, coverage, witnesses)
    save(destination / "selector-witnesses.json", witnesses)
    from outcome_evidence import collect_outcomes, validate_outcomes
    outcomes = collect_outcomes(rehearsal["run"], coverage, witnesses)
    outcome_counts = validate_outcomes(outcomes, checked, original, coverage, witnesses)
    save(destination / "outcome-evidence.json", outcomes)
    rehearsal["selectorCoverage"] = dict(sha256=sha(canonical(coverage)), counts=coverage["counts"],
                                          witnessesSha256=sha(canonical(witnesses)),
                                          cutTransactionHash=coverage["cutTransactionHash"])
    rehearsal["functionalOutcomes"] = dict(sha256=sha(canonical(outcomes)), counts=outcome_counts)
    print("Diamond selector coverage", json.dumps(coverage["counts"], sort_keys=True), flush=True)
    print("Named functional outcomes", json.dumps(outcome_counts, sort_keys=True), flush=True)
    if candidate_commit() != commit:
        raise ValueError("candidate changed during release build")
    manifest = {"format": 3, "compilerBinarySha256": sha(compiler.read_bytes()), "independentReproduction": True,
                "commit": commit, "rehearsal": rehearsal,
                "foundry": subprocess.check_output(["forge", "--version"], text=True).strip(),
                "dependencies": subprocess.check_output(["git", "submodule", "status", "--recursive"], cwd=ROOT, text=True).splitlines(),
                "contracts": artifacts, "deployment": "TO_FILL_AFTER_DEPLOYMENT"}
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
