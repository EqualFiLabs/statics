"""Run the Statics wallet suite on an isolated verification machine."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

KIT = Path(__file__).resolve().parent
ROOT = Path.cwd()
PROVER = "f5f77783430449791186f7812ebd53addf22cabd"
LEDGER = "src/tokens/StaticsBasketRewardLedger.sol"
CV = {
    "locks": ("src/tokens/StaticsBasketToken.sol", 1, 40, 3),
    "terms": (".tooling/cv/TermsFV.sol", 1, 20, 6),
    "ledger": (LEDGER, 1, 20, 3),
    "fractions": (".tooling/cv/FractionsFV.sol", 1, 20, 1),
    "atomic": (LEDGER, 1, 20, 3),
    "view": (LEDGER, 1, 20, 1),
    "cleared": (LEDGER, 1, 20, 1),
    "cohorts": (LEDGER, 2, 20, 2),
    "roll": (LEDGER, 2, 20, 1),
    "bounded": (LEDGER, 1, 20, 1),
}
EXTRA = {"claim": (LEDGER, 1, 40, 1), "partitions": (LEDGER, 1, 20, 3)}


def require(ok, detail):
    if not ok:
        raise RuntimeError(detail)


def read(*args, cwd=ROOT, env=None):
    return subprocess.check_output(args, cwd=cwd, env=env, text=True).strip()


def run(directory, label, args, env, timeout=600):
    print("Running", label, flush=True)
    dest = directory / (label + ".log")
    with dest.open("x") as log:
        subprocess.run(["timeout", "-k", "12", str(timeout), *args], cwd=directory,
                       env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
    return dest.read_text()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def record(rows, name, code):
    data = bytes.fromhex(code.removeprefix("0x"))
    size = int.from_bytes(data[-2:], "big")
    trailer = data[-size-2:-2]
    require(0 < size < len(data) and b'ipfs\x58\x22\x12\x20' in trailer and b'solc' in trailer, name)
    rows[name] = digest(data)


def foundry_config(directory, env):
    cfg = json.loads(read("forge", "config", "--json", cwd=directory, env=env))
    expected = dict(bytecode_hash="ipfs", cbor_metadata=True, dynamic_test_linking=False,
                    via_ir=False, optimizer=True, optimizer_runs=200, evm_version="cancun")
    for key, value in expected.items():
        require(cfg[key] == value, (key, cfg[key]))
    (directory / "config.json").write_text(json.dumps({**expected, "solc": cfg["solc"]}, indent=2))


def stage(out):
    targets = ["lib", "verification/morpho/vendor"]
    deps = read("git", "submodule", "status", "--recursive", "--", *targets)
    require(deps and not re.search(r"^[+U-]", deps, re.M), "Initialize pinned recursive submodules")
    require(not read("git", "status", "--porcelain", "--untracked-files=no"), "Dirty checkout")
    require(not read("git", "ls-files", "--others", "--", "verification/wallet/cv",
                     "verification/wallet/flows", "verification/wallet/proof",
                     "verification/wallet/diagnostics"), "Untracked verification inputs")
    revision = read("git", "rev-parse", "HEAD")
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    (out / "revision").write_text(revision + "\n" + deps + "\n")
    print(revision, out, flush=True)
    paths = read("git", "ls-files", "--recurse-submodules", "-z", "--", *targets,
                 "src", "test", "script", "scripts/phase-one-rehearsal/helpers",
                 "foundry.toml", "remappings.txt").split("\0")
    for path in paths:
        if not (path.endswith(".sol") or path in ("foundry.toml", "remappings.txt", "test/fixtures/createx-v1.json")):
            continue
        dest = out / "source" / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)
    manifest = {}
    for base in (out / "source", KIT):
        for f in base.rglob("*"):
            if f.is_file() and f.suffix in (".sol", ".toml", ".txt", ".spec", ".py", ".json"):
                manifest[("source/" if base != KIT else "kit/") + str(f.relative_to(base))] = digest(f.read_bytes())
    (out / "inputs.json").write_text(json.dumps(manifest, indent=2, sort_keys=True))


def isolate(out, label, complete=False):
    d = out / label
    for name in ("src", "lib", "foundry.toml", "remappings.txt", "test", "script", "scripts", "verification"):
        if not complete and name in ("test", "script", "scripts", "verification"):
            continue
        f = out / "source" / name
        if f.is_dir():
            shutil.copytree(f, d / name)
        else:
            shutil.copyfile(f, d / name)
    return d


def check_cvl(report, names):
    n = len(names)
    stats = f"numTotal = {n}; numVerified = {n}; numViolated = 0; numTimeout = 0; numError = 0"
    require(report.count("RuleCheckResultsStats:") == 1 and stats in report, "Incomplete CVL totals")
    require(sorted(re.findall(r"^Verified: (\w+)-Assertions$", report, re.M)) == sorted(names), names)
    for name in names:
        require("Verified: " + name + "-Satisfy_" in report and
                "Violated: " + name + "-rule_not_vacuous" in report, "Missing witness for " + name)


def certora(out, env, selection):
    base = Path(os.environ["CERTORA_ROOT"]).resolve()
    install, python = base / "install", base / "venv/bin/python"
    jar = install / "emv.jar"
    require(read("git", "rev-parse", "HEAD", cwd=base / "source") == PROVER, "Certora revision")
    require(not read("git", "status", "--porcelain", "-uno", cwd=base / "source"), "Dirty prover")
    env = dict(env, CERTORA=str(install), PYTHONPATH=str(install), SOLC_VERSION="0.8.33",
               PATH=f"{out}/bin:{install}:{base}/bin:{base}/venv/bin:{env['PATH']}",
               JAVA_TOOL_OPTIONS="-XX:ActiveProcessorCount=3 -Xmx6g")
    read(python, "-c", "from Shared import certoraUtils as u; sys_local=u.is_local(object()); "
         "raise SystemExit(0 if sys_local else 1)", cwd=out, env=env)
    (out / "prover.sha256").write_text(PROVER + " " + digest(jar.read_bytes()))
    require("4.16.0" in read("z3", "--version", env=env), "Certora Z3")
    require("1.4.2" in read("cvc5", "--version", env=env), "Certora cvc5")

    def job(label):
        target, loops, smt, n = (CV | EXTRA)[label]
        d = isolate(out, label)
        foundry_config(d, env)
        shutil.copytree(KIT / "cv", d / ".tooling/cv")
        spec = (KIT / ("cv" if label in CV else "diagnostics") / (label + ".spec"))
        shutil.copyfile(spec, d / spec.name)
        names = re.findall(r"^rule (\w+)\(", spec.read_text(), re.M)
        require(len(names) == len(set(names)) == n, label)
        run(d, label, [python, install / "certoraRun.py", target, "--verify", Path(target).stem + ":" + spec.name,
                       "--jar", jar, "--solc", "solc8.33", "--solc_optimize", "200", "--solc_evm_version", "cancun",
                       "--rule_sanity", "basic", "--loop_iter", str(loops), "--smt_timeout", str(smt), "--packages",
                       "@openzeppelin/contracts=lib/openzeppelin-contracts/contracts",
                       "@uniswap/v4-core=lib/v4-periphery/lib/v4-core"], env, 360)
        report, = d.glob("emv-*/Reports/Results.txt")
        check_cvl(report.read_text(), names)
        rows = {}
        for obj in json.loads((d / ".certora_internal/latest/.certora_build.json").read_text()).values():
            for c in obj["contracts"]:
                for kind in ("constructorBytecode", "bytecode"):
                    record(rows, c["name"] + "." + kind, c[kind])
        require(rows, label)
        (d / "bytecodes.json").write_text(json.dumps(rows, indent=2))
        print("Verified", label, names, flush=True)
        return names

    with ThreadPoolExecutor(max_workers=2) as pool:
        return dict(zip(selection, pool.map(job, selection)))


def environment(out):
    env = {key: os.environ[key] for key in ("HOME", "PATH", "LANG", "JAVA_HOME") if key in os.environ}
    env.update(FOUNDRY_OFFLINE="true", FOUNDRY_DYNAMIC_TEST_LINKING="false", FOUNDRY_BYTECODE_HASH="ipfs",
               FOUNDRY_CBOR_METADATA="true", RAYON_NUM_THREADS="2", TOKIO_WORKER_THREADS="2",
               PYTHONUNBUFFERED="1", GIT_CEILING_DIRECTORIES=str(out), NO_COLOR="1")
    svm = Path(os.environ.get("WALLET_SVM", Path.home() / ".svm")).resolve()
    # Limit compiler discovery to the releases used by the wallet build.
    for version in ("0.8.17", "0.8.19", "0.8.26", "0.8.33"):
        binary = svm / version / ("solc-" + version)
        require("Version: " + version + "+" in read(binary, "--version"), version)
        dest = out / ".svm" / version
        dest.mkdir(parents=True)
        (dest / binary.name).symlink_to(binary)
    solc = svm / "0.8.33/solc-0.8.33"
    tools = out / "bin"
    tools.mkdir()
    (tools / "solc8.33").symlink_to(solc)
    env.update(PATH=f"{tools}:{env['PATH']}", FOUNDRY_SOLC=str(solc), FOUNDRY_PROFILE="formal")
    require("0.8.33+commit.64118f21" in read(solc, "--version"), "Solc version")
    pin = (ROOT / ".foundry-version").read_text().strip()
    tools = {name: read(name, "--version", env=env).splitlines()[0] for name in ("forge", "halmos", "z3", "cvc5")}
    tools["java"] = read("java", "--version", env=env).splitlines()[0]
    require(" 21." in tools["java"], tools)
    require(tools["forge"] == "forge Version: " + pin.removeprefix("v"), tools)
    require("0.3.3" in tools["halmos"] and "4.16.0" in tools["z3"] and "1.4.2" in tools["cvc5"], tools)
    require(read(sys.executable, "-c", "import z3;print(z3.get_version_string())", env=env) == "4.16.0", "z3py")
    (out / "tools.json").write_text(json.dumps(tools, indent=2))
    print(tools, flush=True)
    return env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory outside the checkout")
    parser.add_argument("--only", choices=["cvl", "model", "evm", *EXTRA, "math", "custody"])
    parser.add_argument("--verification-machine", required=True, action="store_true",
                        help="confirm execution on a dedicated verification machine")
    args = parser.parse_args()
    require(KIT == ROOT / "verification/wallet", "Run from the Statics checkout root")
    require(not sys.flags.optimize, "Python assertions must be enabled")
    os.umask(0o077)
    out = args.output.resolve()
    require(not out.is_relative_to(ROOT) and not out.is_relative_to(KIT), "Use an external output directory")
    stage(out)
    env = environment(out)
    results = {}
    if not args.only:
        with ThreadPoolExecutor(max_workers=2) as pool:
            proofs = pool.submit(certora, out, env, list(CV))
            checks = pool.submit(evm, out, env, None)
            results["model"] = model(out, env)
            results["certora"] = proofs.result()
            results["evm"] = checks.result()
    elif args.only in ("cvl", *EXTRA):
        selection = [args.only] if args.only in EXTRA else list(CV)
        results["certora"] = certora(out, env, selection)
    elif args.only == "model":
        results["model"] = model(out, env)
    else:
        results["evm"] = evm(out, env, args.only)
    (out / "passed.json").write_text(json.dumps(results, indent=2))
    print("Passed", args.only or "all required checks", flush=True)


def model(out, env):
    d = out / "model"
    d.mkdir()
    query = d / "queries"
    run(d, "z3", [sys.executable, KIT / "history.py"], dict(env, RESULT_DIR=str(query)))
    rules = json.loads((query / "rules.json").read_text())
    require(len(rules) == len({r["rule"] for r in rules}) == 41, "Model coverage")
    for rule in rules:
        name = rule["rule"]
        require(rule["reach"] == "sat" and rule["negated"] == "unsat"
                and (query / (name + ".witness")).stat().st_size, name)
        answer = run(d, name, ["cvc5", "--lang", "smt2", "--tlimit=10000", query / (name + ".smt2")], env, 20)
        require(answer.strip() == "unsat", name)
    return rules


def artifact(out, name, rows):
    folder = name + (".t.sol" if name.endswith("FV") else ".sol")
    obj = json.loads((out / folder / (name + ".json")).read_text())
    require(obj["metadata"]["settings"]["metadata"]["bytecodeHash"] == "ipfs", name)
    for kind in ("bytecode", "deployedBytecode"):
        record(rows, name + "." + kind, obj[kind]["object"])
    return obj


def check_forge(log, n):
    require(f": {n} tests passed, 0 failed, 0 skipped" in log and log.count("[PASS]") == n, n)


# MatrixFV uses deposit amount minus one as the bit index.
MATRICES = {"MatrixFV": ("test_pair", 256, 4), "BilateralFV": ("test_matrix", 128, 8)}


def check_forge_sections(log, contract):
    prefix, cases, width = MATRICES[contract]
    expected = {
        f"{prefix}{index}()": ((1 << width) - 1) << first
        for index, first in enumerate(range(0, cases, width))
    }
    parts = re.split(r"^Ran \d+ tests? for .+:(\w+)$", log, flags=re.M)
    suites = [output for name, output in zip(parts[1::2], parts[2::2]) if name == contract]
    require(len(suites) == 1, f"Expected one Forge suite for {contract}")
    tests = re.split(r"^\[PASS\] (\w+\([^)]*\))(?:[ \t].*)?$", suites[0], flags=re.M)
    seen = set()
    for name, output in zip(tests[1::2], tests[2::2]):
        if not name.startswith(prefix):
            continue
        require(name in expected and name not in seen, f"Unexpected or duplicate Forge section {contract}.{name}")
        masks = re.findall(r"^[ \t]+matrix coverage: (.*)$", output, flags=re.M)
        require(len(masks) == 1 and re.fullmatch(r"0x[0-9a-fA-F]{64}", masks[0])
                and int(masks[0], 16) == expected[name], f"Incomplete matrix coverage for {contract}.{name}")
        seen.add(name)
    missing = sorted(expected.keys() - seen)
    require(not missing, f"Missing Forge sections for {contract}: {missing}")


def flows(out, env):
    d = isolate(out, "flows", complete=True)
    shutil.copytree(KIT / "flows", d / "test/liquidity", dirs_exist_ok=True)
    default = dict(env, HOME=str(out), FOUNDRY_PROFILE="default")
    del default["FOUNDRY_SOLC"]
    foundry_config(d, default)
    base = "BasketMarketRevenue,BasketConversionWallet,ProtocolPoolMaintenance,NativeBasketRewards,CanonicalPoolLifecycle,BasketConversionInvariant"
    for label, suite, runs, count in (("baseline", base, 64, 28), ("wallet", "FullExitFV,BilateralFV,WalletHistoryFV", 1024, 20)):
        log = run(d, label, ["forge", "test", "--offline", "--match-path", "test/liquidity/{" + suite + "}.t.sol",
                             "--threads", "3", "--fuzz-runs", str(runs), "--fuzz-seed", "0x876abc", "-vv"], default)
        check_forge(log, count)
        if label == "baseline":
            require("runs: 256, calls: 12800, reverts: 0" in log, "Invariant campaign")
        else:
            check_forge_sections(log, "BilateralFV")
            require(log.count("runs: 1024") == 2, "Wallet fuzz campaigns")
    rows = {}
    for name in ("StaticsBasketToken StaticsBasketRewardLedger BasketHolderRewardsFacet ProtocolPoolMaintenanceFacet "
                 "StaticsBasketHook StaticsBasketConversionRouter StaticsBasketConversionHook StaticsBasketConversionZap "
                 "PositionManager Permit2 BasketConversionFacet BasketRedemptionFacet BilateralFV FullExitFV WalletHistoryFV").split():
        artifact(d / "out", name, rows)
    pm = artifact(d / "out", "PoolManager", rows)
    require(pm["metadata"]["compiler"]["version"].startswith("0.8.26+") and
            not pm["bytecode"]["linkReferences"], "PoolManager compiler or links")
    (d / "bytecodes.json").write_text(json.dumps(rows, indent=2))
    return pm


def verify_manager(log, pm, rows):
    _, raw = log.split("unknown deployed bytecode:")
    data = "".join(s.strip() for s in raw.splitlines() if re.fullmatch("(?:0x)?[0-9a-f]+", s.strip()))
    runtime = bytes.fromhex(data.removeprefix("0x"))
    deployed = pm["deployedBytecode"]
    template = bytes.fromhex(deployed["object"].removeprefix("0x"))
    slot, = [ref for refs in deployed["immutableReferences"].values() for ref in refs]
    i = slot["start"]
    require(slot["length"] == 32 and runtime[:i] == template[:i] and runtime[i+32:] == template[i+32:]
            and runtime[i:i+32] != template[i:i+32], "PoolManager runtime mismatch")
    record(rows, "PoolManager.runtime", data)


SYMBOLIC = {
    "MathFV": ("^check_(age|hourCeiling|rayCarry)", 3),
    "WalletFV": ("^check_", 7),
    "CreditFV": ("^check_", 2),
    "CustodyFV": ("^edge_", 9),
    "ZapFV": ("^check_", 2),
    "CollectionFV": ("^check_", 1),
    "ActualManagerFV": ("^check_", 1),
}


def check_symbolic(contract, data, expected, *, diagnostic=False):
    cases = data["test_results"][".tooling/proof/" + contract + ".t.sol:" + contract]
    require(data["exitcode"] == 0 and len(data["test_results"]) == 1 and
            len(cases) == len({case["name"] for case in cases}) == expected, contract)
    for case in cases:
        name = case["name"]
        # The optional unrestricted queries have input-dependent path counts.
        # The required collection and wallet harnesses have fixed branch counts.
        _, successful, blocked = case["num_paths"]
        require(case["exitcode"] == case["num_models"] == case["num_bounded_loops"] == blocked == 0
                and successful > 0, name)
        if not diagnostic:
            paths = 4 if name.endswith("(bool,bool)") else 2
            if name.endswith("()") or name.startswith("check_hourCeiling("):
                paths = 1
            require(successful == paths, name)
    return [case["name"] for case in cases]


def evm(out, env, only):
    pm = flows(out, env)
    d = isolate(out, "symbolic")
    src = ".tooling/proof"
    shutil.copytree(KIT / "proof", d / src)
    stub = d / src / "ActualManagerFV.t.sol"
    original = stub.read_text()
    require(original.count('hex"00"') == 1, "Manager placeholder")
    stub.write_text(original.replace('hex"00"', 'hex"' + pm["bytecode"]["object"].removeprefix("0x") + '"'))
    env = dict(env, FOUNDRY_TEST=src, FOUNDRY_SRC=src, FOUNDRY_LIBS="[]", FOUNDRY_OUT="out",
               FOUNDRY_CACHE_PATH="cache")
    foundry_config(d, env)
    concrete = dict(env, FOUNDRY_CODE_SIZE_LIMIT="250000")
    tests = ["forge", "test", "--threads", "2", "-vv"]
    check_forge(run(d, "witness", tests + ["--no-match-contract", "^MatrixFV$"], concrete), 45)
    matrix = run(d, "matrix", tests + ["--match-contract", "^MatrixFV$", "--match-test", "^test_pair"], concrete)
    check_forge(matrix, 64)
    check_forge_sections(matrix, "MatrixFV")
    selection = SYMBOLIC
    if only == "math":
        selection = {"MathFV": ("^check_(backingRoundTrip|feeRemainder|splitFunding)", 3)}
    if only == "custody":
        selection = {"CustodyFV": ("^check_", 8)}
    results, rows = {}, {}
    for contract, (pattern, n) in selection.items():
        path = d / (contract + ".json")
        log = run(d, contract, ["halmos", "--root", d, "--contract", contract, "--match-test", pattern,
                                  "--storage-layout", "generic", "--loop", "32", "--solver", "z3",
                                  "--solver-threads", "2", "--solver-timeout-branching", "5s",
                                  "--solver-timeout-assertion", "30s", "--solver-max-memory", "2048",
                                  "--forge-build-out", "out", "--json-output", path], env, 500)
        results[contract] = check_symbolic(contract, json.loads(path.read_text()), n,
                                           diagnostic=only in ("math", "custody"))
        artifact(d / "out", contract, rows)
        if contract == "ActualManagerFV":
            verify_manager(log, pm, rows)
    (d / "bytecodes.json").write_text(json.dumps(rows, indent=2))
    return {"halmos": results, "foundry": {"baseline": 28, "wallet": 20, "witness": 45, "matrix": 64}}


if __name__ == "__main__":
    main()
