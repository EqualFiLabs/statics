#!/usr/bin/env python3
"""Qualify Phase 2, including the wallet and conversion cases on the upgraded Diamond."""
import argparse
import importlib.util
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("public_hook_release", ROOT/"scripts/public-hooks/release.py")
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
NAMES = tuple(base.CONVERSION_ROLES.values())


def check_liquidity(fixture):
    lengths = fixture["routeLengths"]
    hops = fixture["routeHops"]
    if (hops not in (1,4) or len(lengths) != fixture["count"]
            or len(fixture["assets"]) != fixture["count"]
            or len(fixture["underlyingPools"]) != sum(lengths)
            or len(fixture["underlyingActiveLiquidity"]) != sum(lengths)
            or fixture["targetQuoteNotional"] != 100_000_000):
        raise ValueError("conversion liquidity bounds are incomplete")
    if any(length != (0 if asset.lower() == fixture["quote"].lower() else hops)
           for asset,length in zip(fixture["assets"],lengths)):
        raise ValueError("conversion underlying liquidity mismatch")
    if any(int(pool,16) == 0 or int(liquidity) <= 0 for pool,liquidity
           in zip(fixture["underlyingPools"],fixture["underlyingActiveLiquidity"])):
        raise ValueError("conversion underlying liquidity mismatch")
    expected = 1_010_000_000_000_000 if fixture["mode"] in ("premium","discount") else 0
    if fixture["secondaryActiveLiquidity"] != expected:
        raise ValueError("conversion secondary liquidity mismatch")


def check_bindings(frozen, values, expected):
    names = frozen["immutableNames"]
    actual = {names[key]: value.lower() for key,value in values.items()}
    wanted = {name:"0x"+value[2:].lower().zfill(64) for name,value in expected.items()}
    if len(actual) != len(values) or actual != wanted:
        raise ValueError("conversion immutable role mismatch")


def check_execution(directory, commit, evidence, deep=False):
    report = json.loads((directory/"manifest.json").read_text())
    pin = json.loads((ROOT/"test/fixtures/basket-conversion/fork-pin.json").read_text())
    if report["commit"] != commit or report["fork"] != pin or report["kind"] != "local-anvil-receipts":
        raise ValueError("conversion evidence candidate or fork mismatch")
    counts = (16,) if deep else (2,3,4,7,16)
    modes = ("buy","sell") if deep else ("buy","sell","premium","discount")
    idles = (26*3600,) if deep else (0,3600,26*3600)
    hops = 4 if deep else 1
    if report.get("routeHops") != hops:
        raise ValueError("conversion route depth mismatch")
    expected = {(count,mode,path,idle,repeat,hops) for count in counts for mode in modes
        for path in (("hook","zap") if mode in ("buy","sell") else ("hook",))
        for idle in idles for repeat in (False,True)}
    actual = {(row["count"],row["mode"],row["path"],row["idleSeconds"],row["repeat"],row["routeHops"]) for row in report["results"]}
    if actual != expected or len(actual) != len(report["results"]):
        raise ValueError("conversion receipt matrix is incomplete or duplicated")
    for relative, digest in report["sourceSha256"].items():
        if base.sha((ROOT/relative).read_bytes()) != digest:
            raise ValueError("conversion source changed after qualification")
    if set(report["sourceSha256"]) != {str(p.relative_to(ROOT)) for p in (ROOT/"src").rglob("*.sol")}:
        raise ValueError("conversion evidence omits source files")
    for name,digest in report["evidenceSha256"].items():
        if Path(name).name != name or base.sha((directory/name).read_bytes()) != digest:
            raise ValueError("conversion evidence digest mismatch")
    required_files = {row["case"]+".json" for row in report["results"]}
    suffix = "-4hop" if deep else ""
    fixtures = {f"{count}-{mode}{suffix}-fixture.json" for count in counts for mode in modes}
    required_files |= fixtures
    if not required_files.issubset(report["evidenceSha256"]):
        raise ValueError("conversion evidence omits required receipts or fixtures")
    for row in report["results"]:
        item = json.loads((directory/(row["case"]+".json")).read_text())
        if any(item[key] != value for key,value in row.items()):
            raise ValueError("conversion summary differs from receipt evidence")
        fixture = json.loads((directory/f"{row['count']}-{row['mode']}{suffix}-fixture.json").read_text())
        tx,receipt = item["transaction"],item["receipt"]
        target = fixture["router"] if row["path"] == "hook" else fixture["zap"]
        if (tx["to"].lower() != target.lower() or tx["from"].lower() != fixture["buyer"].lower()
                or tx["input"] != fixture[row["path"]+"Data"] or tx["blockHash"] != receipt["blockHash"]):
            raise ValueError("conversion receipt target, caller or calldata mismatch")
        if (int(receipt["status"],16) != 1 or tx["hash"] != receipt["transactionHash"]
                or item["gasUsed"] != int(receipt["gasUsed"],16) or item["gasUsed"] >= 2**24*9//10):
            raise ValueError("invalid qualified conversion receipt")
        if item["calls"][0]["input"] != tx["input"] or item["calls"][0]["to"].lower() != tx["to"].lower():
            raise ValueError("conversion trace is not bound to its transaction")
    for filename in sorted(fixtures):
        fixture = json.loads((directory/filename).read_text())
        if fixture["commit"] != commit:
            raise ValueError("stale exported conversion fixture")
        if fixture["routeHops"] != hops or fixture["count"] != int(filename.split("-")[0]):
            raise ValueError("conversion fixture route depth or asset count mismatch")
        check_liquidity(fixture)
        check_contract_bindings(fixture, evidence)
    return {"manifestSha256":base.sha((directory/"manifest.json").read_bytes()),"receipts":len(actual),
        "maximumGas":max(row["gasUsed"] for row in report["results"]),"qualifiedGasMaximum":2**24*9//10,
        "facetCount":base.FACET_COUNT,"selectorCount":base.SELECTOR_COUNT}


def check_contract_bindings(fixture, evidence):
    for label,name in zip(("hook","zap","router","facet"),NAMES):
        frozen = json.loads((evidence/"contracts"/name/"artifact.json").read_text())
        immutable_values = base.check_runtime(frozen,base.hexbytes(fixture[label+"Runtime"]))
        values = ([fixture["poolManager"],fixture["core"]] if label == "hook" else
                  [fixture["hook"],fixture["zap"],fixture["router"],fixture["poolManager"]] if label == "facet" else
                  [fixture["poolManager"],fixture["core"],fixture["hook"]])
        expected_constructor = "0x"+"".join(value[2:].lower().zfill(64) for value in values)
        if fixture[label+"Constructor"].lower() != expected_constructor:
            raise ValueError("conversion constructor or immutable binding mismatch")
        roles = ({"poolManager":fixture["poolManager"],"core":fixture["core"]} if label == "hook" else
                 {"conversionHook":fixture["hook"],"conversionZap":fixture["zap"],"conversionRouter":fixture["router"],"manager":fixture["poolManager"]} if label == "facet" else
                 {"poolManager":fixture["poolManager"],"core":fixture["core"],"hook":fixture["hook"]})
        check_bindings(frozen,immutable_values,roles)
        if len(base.hexbytes(frozen["bytecode"]["object"])) + len(base.hexbytes(fixture[label+"Constructor"])) > 49_152:
            raise ValueError("conversion initcode size overflow")
    hook_artifact = json.loads((evidence/"contracts"/NAMES[0]/"artifact.json").read_text())
    init_hash = base.keccak(base.hexbytes(hook_artifact["bytecode"]["object"]) + base.hexbytes(fixture["hookConstructor"]))
    predicted = base.keccak(b"\xff" + base.hexbytes(fixture["deployer"]) + base.hexbytes(fixture["hookSalt"]) + base.hexbytes(init_hash))[-40:]
    if predicted != fixture["hook"][2:].lower():
        raise ValueError("conversion CREATE2 binding mismatch")
    if int(fixture["hook"],16) & ((1<<14)-1) != 0x2888:
        raise ValueError("conversion hook permission bits differ")


def check_wallet_roundtrips(directory, commit, evidence):
    report = json.loads((directory/"manifest.json").read_text())
    pin = json.loads((ROOT/"test/fixtures/basket-conversion/fork-pin.json").read_text())
    if (report["commit"] != commit or report["fork"] != pin or not report["walletRoundTrips"]
            or report["routeHops"] != 4 or report["kind"] != "local-anvil-receipts"):
        raise ValueError("wallet round-trip evidence belongs to a different candidate")
    expected_sources = {str(p.relative_to(ROOT)): base.sha(p.read_bytes()) for p in (ROOT/"src").rglob("*.sol")}
    if report["sourceSha256"] != expected_sources:
        raise ValueError("wallet round-trip source changed after qualification")
    for name, digest in report["evidenceSha256"].items():
        if Path(name).name != name or base.sha((directory/name).read_bytes()) != digest:
            raise ValueError("wallet round-trip evidence digest mismatch")

    cases = {row["case"]: row for row in report["results"]}
    expected_cases = {f"wallet-{profile}-{path}-{direction}"
                      for profile in ("fresh", "established") for path in ("hook", "zap")
                      for direction in ("buy", "sell", "claim")}
    if set(cases) != expected_cases or len(cases) != len(report["results"]):
        raise ValueError("wallet round-trip evidence matrix is incomplete or duplicated")
    execution_spec = importlib.util.spec_from_file_location("wallet_execution", ROOT/"scripts/basket-conversion/execution.py")
    execution = importlib.util.module_from_spec(execution_spec)
    execution_spec.loader.exec_module(execution)
    for profile in ("fresh", "established"):
        fixture_file = f"16-buy-4hop-{profile}-fixture.json"
        if fixture_file not in report["evidenceSha256"]:
            raise ValueError("wallet round-trip fixture missing")
        fixture = json.loads((directory/fixture_file).read_text())
        if (fixture["walletProfile"] != profile or fixture["commit"] != commit or fixture["count"] != 16
                or fixture["routeHops"] != 4 or sum(h == 0 for h in fixture["routeLengths"]) != 1):
            raise ValueError("wallet round-trip fixture conditions changed")
        check_liquidity(fixture)
        check_contract_bindings(fixture, evidence)
        for path in ("hook", "zap"):
            observed = {}
            adapter = fixture["router"] if path == "hook" else fixture["zap"]
            payloads = (fixture[path+"Data"], fixture["roundTripRouterSellData" if path == "hook" else "roundTripZapSellData"],
                        execution.calldata("claimBasketHolderReward(uint256,address)", fixture["basketId"], fixture["assets"][0]))
            for direction, target, payload in zip(("buy", "sell", "claim"), (adapter, adapter, fixture["core"]), payloads):
                case = f"wallet-{profile}-{path}-{direction}"
                filename = case + ".json"
                if filename not in report["evidenceSha256"]:
                    raise ValueError("wallet round-trip receipt missing")
                item = json.loads((directory/filename).read_text())
                tx, receipt = item["transaction"], item["receipt"]
                if any(item[key] != value for key, value in cases[case].items()):
                    raise ValueError("wallet round-trip summary differs from receipt evidence")
                if (tx["to"].lower() != target.lower() or tx["from"].lower() != fixture["buyer"].lower()
                        or tx["input"] != payload or tx["blockHash"] != receipt["blockHash"]
                        or item["calls"][0]["input"] != payload or item["calls"][0]["to"].lower() != target.lower()
                        or receipt["status"] != "0x1" or tx["hash"] != receipt["transactionHash"]
                        or item["gasUsed"] != int(receipt["gasUsed"], 16) or item["gasUsed"] >= execution.CAP):
                    raise ValueError("wallet round-trip receipt target, state or gas mismatch")
                if direction != "claim":
                    shares = fixture["roundTripSellShares"] if direction == "sell" else fixture["shares"]
                    execution.qualify(item["before"], item["after"], {**fixture, "mode": direction, "shares": shares},
                                      receipt, path)
                observed[direction] = item
            buy, sell, claim = (observed[key] for key in ("buy", "sell", "claim"))
            if (buy["before"]["buyerPositions"] != 0 or bool(buy["before"]["buyerWallet"][0]) != (profile == "established")
                    or buy["after"]["buyerWallet"][1] != int(fixture["shares"]) or buy["before"]["ownTokenRewards"]["reserve"] <= 0
                    or not all(asset["basketRewards"]["reserve"] > 0 for asset in buy["before"]["assets"])
                    or buy["after"] != sell["before"] or sell["after"] != claim["before"]
                    or sell["after"]["buyerShares"] != 0 or sell["after"]["buyerPositions"] != 0
                    or bool(claim["paid"]) != (profile == "established")
                    or claim["paid"] != sell["after"]["assets"][0]["basketRewards"]["buyerEarned"]
                    or claim["after"]["assets"][0]["basketRewards"]["buyerEarned"] != 0
                    or claim["before"]["assets"][0]["physical"] - claim["after"]["assets"][0]["physical"] != claim["paid"]):
                raise ValueError("wallet round-trip economics or post-exit claim differ")
    return {"manifestSha256": base.sha((directory/"manifest.json").read_bytes()), "receipts": len(cases),
            "maximumGas": max(item["gasUsed"] for item in cases.values())}


def check_upgrade(directory, commit):
    spec = importlib.util.spec_from_file_location("conversion_upgrade", ROOT/"scripts/basket-conversion/upgrade.py")
    upgrade = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(upgrade)
    return upgrade.check_report(directory, commit)


def run_required_foundry_test(path, test, log_path, environment):
    with log_path.open("w") as log:
        base.run_logged(["forge", "test", "--match-path", path, "--match-test", "^" + test,
                         "--color", "never", "-vv"], log, environment)
    if f"[PASS] {test}()" not in log_path.read_text():
        raise ValueError(f"required conversion qualification test did not pass: {test}")


def hook_salt(run):
    path = run.root.parent / "broadcast/DeployPhaseTwoRehearsal.s.sol/4663/runCombined-latest.json"
    transactions = json.loads(path.read_text())["transactions"]
    [deployment] = [item for item in transactions if item["contractName"] == "StaticsBasketConversionHook"
                    and item["transactionType"] == "CREATE2"]
    tx = deployment["transaction"]
    if (tx["to"].lower() != "0x4e59b44847b379578588920ca78fbf26c0b4956c"
            or deployment["contractAddress"].lower() != run.candidate["conversionHook"].lower()):
        raise ValueError("conversion hook deployment differs from Safe candidate")
    return tx["input"][:66]


def run_matrix(run, destination):
    """Use the same post-cut tip for Foundry setup, every mined receipt and wallet cases."""
    header = run.rpc("eth_getBlockByNumber", ["latest", False])
    output = destination / "conversion"
    environment = {
        **os.environ, "FOUNDRY_BYTECODE_HASH": "ipfs", "FOUNDRY_CBOR_METADATA": "true",
        "STATICS_CONVERSION_CANDIDATE": str(run.root / "candidate.json"),
        "STATICS_CONVERSION_POSTCUT_RPC": run.url, "STATICS_CONVERSION_POSTCUT_HASH": header["hash"],
        "STATICS_CONVERSION_HOOK_SALT": hook_salt(run), "FOUNDRY_NO_STORAGE_CACHING": "true",
    }
    commands = [
        ["python3", "scripts/basket-conversion/run-fork.py", "--output", str(output / "strategy.log")],
        ["python3", "scripts/basket-conversion/execution.py", "--output", str(output / "execution")],
        ["python3", "scripts/basket-conversion/execution.py", "--counts", "16", "--modes", "buy", "sell",
         "--route-hops", "4", "--output", str(output / "deep-routes")],
        ["python3", "scripts/basket-conversion/execution.py", "--wallet-roundtrips",
         "--output", str(output / "wallet-roundtrips")],
    ]
    for i, command in enumerate(commands):
        with (destination / f"conversion-{i}.log").open("w") as log:
            base.run_logged(command, log, environment)
        if run.rpc("eth_getBlockByNumber", ["latest", False])["hash"] != header["hash"]:
            raise ValueError("conversion did not restore the post-upgrade snapshot")
        run.verify_conversion_bindings()


def qualify(destination, commit, rehearsal):
    import execution
    environment = {**os.environ, "FOUNDRY_BYTECODE_HASH": "ipfs", "FOUNDRY_CBOR_METADATA": "true",
                   "STATICS_CONVERSION_UPGRADE_FORK": "true"}
    output = destination / "conversion"
    run_required_foundry_test("test/deployment/BasketConversionUpgradeFork.t.sol",
                              "testCombinedPhaseTwoCutFirstBuyAndSellWithoutSeed",
                              destination / "conversion-combined-cut.log", environment)
    candidate = json.loads((Path(rehearsal["run"]) / "candidate.json").read_text())
    post_cut = rehearsal["walletCases"]["postUpgradeBlock"]
    for group in ("execution", "deep-routes", "wallet-roundtrips"):
        for path in (output / group).glob("*-fixture.json"):
            fixture = json.loads(path.read_text())
            execution.check_candidate(fixture, candidate, post_cut["hash"])
            if fixture["postCutBlock"] != int(post_cut["number"], 16):
                raise ValueError("conversion and wallet cases used different blocks")
    report = check_execution(output / "execution", commit, destination)
    report["deepRoutes"] = check_execution(output / "deep-routes", commit, destination, deep=True)
    report["walletRoundTrips"] = check_wallet_roundtrips(output / "wallet-roundtrips", commit, destination)
    report["upgrade"] = check_upgrade(output / "upgrade", commit)
    report["postUpgradeBlock"] = post_cut
    strategies = (output / "strategy.json").read_bytes()
    execution.fork.check_strategies(json.loads(strategies))
    report["strategySha256"] = base.sha(strategies)
    report["evidenceDirectory"] = str(output.relative_to(destination))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination")
    args = parser.parse_args()
    if not __debug__:
        raise ValueError("qualification requires Python assertions")
    base.freeze(args.destination, qualification=qualify)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Child commands can include private fork identities in exception text.
        raise SystemExit("Conversion release gate failed: " + type(error).__name__) from None
