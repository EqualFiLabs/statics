"""Run the Statics wallet suite on an isolated verification machine."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import subprocess
import sys

KIT = Path(__file__).resolve().parent
ROOT = Path.cwd()
PROVER = "f5f77783430449791186f7812ebd53addf22cabd"
LEDGER = "src/tokens/StaticsBasketRewardLedger.sol"
CV = {
    "locks": ("src/tokens/StaticsBasketToken.sol", 1, 40),
    "terms": (".tooling/cv/TermsFV.sol", 1, 20),
    "ledger": (LEDGER, 1, 20),
    "fractions": (".tooling/cv/FractionsFV.sol", 1, 20),
    "atomic": (LEDGER, 1, 20),
    "view": (LEDGER, 1, 20),
    "cleared": (LEDGER, 1, 20),
    "cohorts": (LEDGER, 2, 20),
    "roll": (LEDGER, 2, 20),
    "bounded": (LEDGER, 1, 20),
    "claimwitnesses": (LEDGER, 1, 20),
}
EXTRA = {"claim": (LEDGER, 1, 40), "partitions": (LEDGER, 1, 20)}

# Each entry pins the CVL expression and its generated report name, without source coordinates.
CLAIM_WITNESS = ("amount>0 && elsewhere>0 && neighbor>0 && dust>0", "amount__0__elsewhere__0__neighbor__0__dust__0")
CVL_WITNESSES = {
    "locks": {
        "lockOnlyMovesSpendability": ("amount > 0 && lockedBalanceOf(w) == b",
                                     "amount__0__StaticsBasketToken_lockedBalanceOfaccountw__b"),
        "closePreservesSibling": ("burned > 0 && locked < l", "burned__0__locked__l"),
        "debitPreservesLock": ("amount > 0 && l > 0 && balanceOf(w) == l",
                              "amount__0__l__0__StaticsBasketToken_balanceOfaccountw__l"),
        "staleLockRefreshesBeforeIncrease": ("amount > 0 && r < l", "amount__0__r__l"),
        "staleDebitRefreshesLock": ("amount > 0 && r > 0", "amount__0__r__0"),
        "debitBeyondEffectiveLockReverts": ("status == 2 && r < l", "status__2__r__l"),
        "spendabilityUsesEffectiveLock": ("status == 2 && r < l", "status__2__r__l"),
    },
    "terms": {
        "allocation": ("part > 0 && part < gross && part*10000 < scaled", "part__0__part__gross__part__10000__scaled"),
        "alignedMaturity": ("due == to_mathint(t) + 86400", "due__to_mathintt__86400"),
        "topUpAge": ("start>s && start<t", "start__s__start__t"),
        "backingInverse": ("added > 0 && s > 0", "added__0__s__0"),
        "euclideanCarry": ("v>0 && rem>0 && rem<r", "v__0__rem__0__rem__r"),
        "twoDeposits": ("a>0 && b>0 && rem>0 && rem2<rem", "a__0__b__0__rem__0__rem2__rem"),
    },
    "ledger": {
        "claimOnce": CLAIM_WITNESS,
        "dustSeparate": ("credit>0 && taken>0", "credit__0__taken__0"),
        "fundingBook": ("r>0 && f>0 && owed>0 && currentContract.books[a].indexRemainder < r",
                        "r__0__f__0__owed__0__currentContract_booksa_indexRemainder__r"),
    },
    "fractions": {"fractionPreserved": ("payment>0 && prior>0 && next>0 && next<prior",
                                         "payment__0__prior__0__next__0__next__prior")},
    "atomic": {
        "exactSingle": ("amount>0", "amount__0"),
        "afterClaim": ("amount>0", "amount__0"),
        "nonInterference": ("paid>0 && x>0 && y>0", "paid__0__x__0__y__0"),
    },
    "view": {"clearedView": (
        "currentContract.wallets[w].mature>0 && currentContract.wallets[w].rewards[a].fraction>0 && "
        "currentContract.activationCheckpoints[require_uint40(currentContract.wallets[w].eligibleAt/3600)]>0",
        "currentContract_walletsw_mature__0__currentContract_walletsw_rewardsa_fraction__0__"
        "currentContract_activationCheckpointsrequire_uint40currentContract_walletsw_eligibleAt__3600__0",
    )},
    "cleared": {"claimOnce": CLAIM_WITNESS},
    "cohorts": {
        "pendingClaim": ("paid>0 && currentContract.wallets[w].mature>0", "paid__0__currentContract_walletsw_mature__0"),
        "activatedClaim": ("paid>0 && m>0 && p>0", "paid__0__m__0__p__0"),
    },
    "roll": {"rollOnClaim": ("m>0 && p>0 && index>0 && paid>0", "m__0__p__0__index__0__paid__0")},
    "bounded": {"claimOnce": CLAIM_WITNESS},
    "claimwitnesses": dict.fromkeys(("witnessZero", "witnessCurrent", "witnessAccrual"), CLAIM_WITNESS),
    "claim": {"claimOnce": CLAIM_WITNESS},
    "partitions": dict.fromkeys(("claimZero", "claimCurrent", "claimAccrual"), CLAIM_WITNESS),
}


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
    require(not read("git", "ls-files", "--others", "--", "verification/wallet"),
            "Untracked verification inputs")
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


def check_cvl_source(source, expected):
    source = re.sub(r"//[^\n]*|/\*.*?\*/", "", source, flags=re.S)
    rules = re.split(r"^\s*rule\s+(\w+)\s*(?=\()", source, flags=re.M)
    check_inventory(rules[1::2], expected, "CVL source rules")
    for name, body in zip(rules[1::2], rules[2::2]):
        clauses = re.findall(r"\bsatisfy\s+([^;]+);", body)
        expression, _ = expected[name]
        require([re.sub(r"\s+", "", clause) for clause in clauses] == [re.sub(r"\s+", "", expression)],
                "CVL positive witness clause for " + name)


def check_cvl(report, label, expected):
    n = len(expected)
    stats = f"numTotal = {n}; numVerified = {n}; numViolated = 0; numTimeout = 0; numError = 0"
    totals = re.findall(r"RuleCheckResultsStats: ([^\n]+)$", report, re.M)
    require(report.count("RuleCheckResultsStats:") == 1 and totals == [stats], "Incomplete CVL totals")
    statuses = re.findall(r"^(?:Verified|Violated|Timeout|Error|Unknown|Skipped): [^\n]+$", report, re.M)
    locations = r"_\(" + re.escape(label) + r"_spec_[1-9]\d*_[1-9]\d*\)$"
    normalized = []
    for status in statuses:
        if "-Satisfy_" in status:
            status, count = re.subn(locations, "", status)
            require(count == 1, "Invalid CVL witness location for " + label)
        normalized.append(status)
    required = []
    for name, (_, witness) in expected.items():
        required.extend((f"Verified: {name}-Assertions", f"Verified: {name}-Satisfy_{witness}",
                         f"Violated: {name}-rule_not_vacuous"))
    check_inventory(normalized, required, "CVL results for " + label)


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
        target, loops, smt = (CV | EXTRA)[label]
        d = isolate(out, label)
        foundry_config(d, env)
        shutil.copytree(KIT / "cv", d / ".tooling/cv")
        spec = (KIT / ("cv" if label in CV else "diagnostics") / (label + ".spec"))
        shutil.copyfile(spec, d / spec.name)
        expected = CVL_WITNESSES[label]
        check_cvl_source(spec.read_text(), expected)
        run(d, label, [python, install / "certoraRun.py", target, "--verify", Path(target).stem + ":" + spec.name,
                       "--jar", jar, "--solc", "solc8.33", "--solc_optimize", "200", "--solc_evm_version", "cancun",
                       "--rule_sanity", "basic", "--loop_iter", str(loops), "--smt_timeout", str(smt), "--packages",
                       "@openzeppelin/contracts=lib/openzeppelin-contracts/contracts",
                       "@uniswap/v4-core=lib/v4-periphery/lib/v4-core"], env, 360)
        report, = d.glob("emv-*/Reports/Results.txt")
        check_cvl(report.read_text(), label, expected)
        rows = {}
        for obj in json.loads((d / ".certora_internal/latest/.certora_build.json").read_text()).values():
            for c in obj["contracts"]:
                for kind in ("constructorBytecode", "bytecode"):
                    record(rows, c["name"] + "." + kind, c[kind])
        require(rows, label)
        (d / "bytecodes.json").write_text(json.dumps(rows, indent=2))
        print("Verified", label, list(expected), flush=True)
        return list(expected)

    with ThreadPoolExecutor(max_workers=2) as pool:
        return dict(zip(selection, pool.map(job, selection)))


def environment(out):
    env = {key: os.environ[key] for key in ("HOME", "PATH", "LANG", "JAVA_HOME") if key in os.environ}
    env.update(FOUNDRY_OFFLINE="true", FOUNDRY_DYNAMIC_TEST_LINKING="false", FOUNDRY_BYTECODE_HASH="ipfs",
               FOUNDRY_CBOR_METADATA="true", RAYON_NUM_THREADS="2", TOKIO_WORKER_THREADS="2",
               PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1", GIT_CEILING_DIRECTORIES=str(out), NO_COLOR="1")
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
    parser.add_argument("--only", choices=["cvl", "model", "evm", *EXTRA, "math", "custody", "capacity", "usd-credit", "credit-revenue", "selective-credit-model"])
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
    elif args.only == "selective-credit-model":
        results["model"] = model(out, env, ("credit",))
    elif args.only == "usd-credit":
        results["model"] = model(out, env, ("quote_credit",))
        results["evm"] = quote_credit_evm(out, env)
        results["refinements"] = {"quoteCredit": check_quote_credit_refinement(results)}
    elif args.only == "credit-revenue":
        results["model"] = model(out, env, ("credit_revenue", "credit", "quote_credit"))
        results["evm"] = quote_credit_evm(out, env, revenue=True)
        results["refinements"] = {
            "basketCreditRevenue": check_credit_revenue_refinement(results),
            "quoteCredit": check_quote_credit_refinement(results),
        }
    else:
        results["evm"] = evm(out, env, args.only)
    if not args.only:
        dispositions = check_diagnostic_dispositions(results)
        (out / "diagnostics.json").write_text(json.dumps(dispositions, indent=2))
        results["diagnostics"] = dispositions
        results["refinements"] = check_production_refinements(results)
        results["refinements"]["quoteCredit"] = check_quote_credit_refinement(results)
        results["refinements"]["basketCreditRevenue"] = check_credit_revenue_refinement(results)
        (out / "refinements.json").write_text(json.dumps(results["refinements"], indent=2))
    (out / "passed.json").write_text(json.dumps(results, indent=2))
    print("Passed", args.only or "all required checks", flush=True)


REACH_QUERY_MODELS = {"credit", "accrual", "claims", "isolation", "settlement", "conversion", "quote_credit", "credit_revenue"}
MODEL_RULES = {
    "history": {
        "empty", "claimsCovered", "indexToAggregate", "fund", "checkpoint", "claim", "takeDust",
        "flushCarry", "changeWeightAfterFlush", "firstActivation", "lastExit", "noRewardMovement",
        "collateralIsolation", "walletSumBase", "walletSumStep", "activationSnapshot", "fundingGrowth",
        "settlementRefinesCheckpoint", "claimNoNewIndex", "pendingZeroNeutral", "pendingFirst",
        "liveRingSlotsDistinct", "hourWindow", "weightedTopupBelowDelay", "feeConservation",
        "fallbackOutsideTip", "pendingInitialization", "pendingCredit", "pendingDebit", "synchronizeOrWait",
        "sentinel", "zeroPendingHasNoActivation", "arbitraryActivationExactDebit", "arbitraryActivationNoReplay",
        "claimInventoryStart", "claimInventoryAccrual", "claimInventoryReassign", "claimInventoryCollect",
        "claimInventoryStaker", "claimInventoryPOL", "receiptAfterRecheck",
    },
    "encoding": (
        {f"{family}{width:02}" for family in ("wordRoundTrip", "widthSelection", "laneIsolation")
         for width in range(1, 33)} |
        {f"canonicalLeadingBytes{count:02}" for count in range(1, 17)} |
        {"headerAndPayloadLength"}
    ),
    "masks": {
        "maskValidExactlyNonemptySubset", "maskUpperBitsRejected", "maskCanonicalPosition",
        "maskPartitionComposition", "maskRepeatDoesNotPay", "maskCustodyAndDustIsolation", "maskAtomicCommit",
    },
    "credit": {
        "creditPartition", "creditDrawCash", "creditRepayCash", "creditClaimCashAndLock",
        "creditOffsetCashAndLock", "creditRepayReleasesCoverage", "creditDefaultCostCovered",
        "creditRecoveryPreservesCoverage", "creditRecoveryCash", "creditRecoveryWithoutBurn",
        "creditMaximumFold", "creditCeilingMinimality", "creditImpairmentLock",
        "backingUnlocked", "backingExactBurn", "creditWalletReserveIsolation", "creditFrozenCash",
        "creditRecoveryHistoryUpper", "creditRecoveryHistoryWitness", "creditZeroBurnHistoryWitness",
        "creditWithdrawalHistory", "creditRetiredHistory", "creditBurnAndLockHistory",
        "creditOriginationFeeCarry", "creditOriginationRemainder", "creditRecoveryRepresentable",
        "custodyRecoveryMove", "custodyRecoveryClaim", "creditPendingFirstBurn", "creditRecoveryOrder",
        "creditRepayRecoveryOrder", "creditIncreaseAndExtensionBoundary", "creditRecoveryGraceBoundary",
        "creditClosedIdCannotReopen", "creditBorrowerAuthority",
    },
    "credit_revenue": {
        "creditRevenueBothEligible", "creditRevenueOnlyHolders", "creditRevenueOnlyStakers",
        "creditRevenueNeitherEligible", "creditRevenueOriginationFrame", "creditRevenueExtensionFrame",
        "creditRevenueRecoveryFrame", "creditRevenueBasisPointProducts",
        "creditRevenueHealthyRepaymentFrame", "creditRevenueImpairedRepaymentFrame",
        "creditRevenueLowWordProductBound", "creditRevenueLowWordMulmod", "creditRevenueFloorSumFitsGross",
    },
    "quote_credit": {
        "quoteCreditBorrowBooks", "quoteCreditRepayBooks", "quoteCreditBorrowRepayMixed",
        "quoteCreditExtendBooks", "quoteCreditRepayImpairedWriteOff", "quoteCreditBorrowerReceivesAndLocks",
        "quoteCreditThirdPartyRepayFrame", "quoteCreditExtendMaturity", "quoteCreditZeroHopIdentity",
        "quoteCreditZeroRepayPayment", "quoteCreditZeroExtendPayment", "quoteCreditBoundFoldBase",
        "quoteCreditBuyBound", "quoteCreditSellBound",
        "quoteCreditBuyInventoryFrame", "quoteCreditSellInventoryFrame",
        "quoteCreditReleasedBackingUsage", "quoteCreditUnchangedLockStillNeedsConsent",
        "quoteCreditOmittedConsent", "quoteCreditSkippedLeg",
    },
    "accrual": {
        "accrualProductOrder", "accrualProductAdditivity", "accrualWideComparison", "accrualWideBounds",
        "accrualCapacityExact", "accrualCapacityRejectsFirstOverflow", "accrualNormalizeIndexDelta",
        "accrualCapacityAfterRollover", "accrualSplitFunding", "accrualRingCoversIdle", "accrualRingLiveSlotsDistinct",
        "accrualRingReusePreservesCheckpoint", "accrualWeightedAgeBelowDelay", "accrualTopupStaysInFutureRing",
        "accrualRingScanPrefix", "accrualRollPartitionsWithoutFunding", "accrualEffectiveWalletFold",
        "accrualMixedDebitAfterSync", "accrualCreditRebucketsPending", "accrualNoopLeavesDeferredMaturity",
        "accrualLazyEqualsEagerScaled", "accrualLazyEqualsEagerCredit", "accrualReserveStartsEmpty",
        "accrualReserveFund", "accrualReserveCheckpoint", "accrualReserveDenominatorChange", "accrualReserveClose",
        "accrualReserveRestart", "accrualReservePayout", "accrualReserveRouteDust", "accrualFractionRequiresLivePeriod",
        "accrualClosedFractionCannotResurrect", "accrualSaturationPreservesExitAndClaim",
    },
    "claims": {
        "claimNewMaturityPreservesEntitlement", "claimCachedMaturityPreservesEntitlement",
        "claimUnselectedPositionFrame", "claimSelectedClearsWholeCreditOnly", "claimRepeatAfterShareReceipt",
        "claimRollDustAndReservationFrame", "claimBatchOpeningCreditMatchesEntitlement",
        "claimBatchVisitPreservesBeneficiaryFrame", "claimBatchOptOutKeepsCredit", "claimBatchPrefixPayoutConservation",
        "claimBatchSuccessfulEndpointRoutesDust", "claimEmptyBatchRoutesOnlyDust",
        "claimBatchLateFailureRollsBackPrefix", "claimBatchRetryMatchesSuccessfulFold",
    },
    "settlement": {
        "swapFeeRateProductBounds", "swapExactInputFeeAndFill", "swapExactOutputFeeProduct",
        "swapExactOutputMinimumGross", "swapExactInputSignedSettlement", "swapExactOutputSignedSettlement",
        "swapAllocationPolDisabled", "swapAllocationPolProfile", "swapAllocationPolOverride",
        "swapAllocationPolOverrideCapped", "swapAllocationRoundsToTreasury", "swapMaintenanceTipProductBound",
        "swapCollectionKeepsHolderAndGlobal", "swapCollectionZeroEligibility", "swapCollectionChecksAggregateCapacity",
        "swapCollectionLosesEligibility", "swapCollectionLosesCapacity", "swapCollectionReceiptRecheck",
        "swapCollectionConservesAllTimingCombinations", "swapPricingThroughCollection", "swapBasketTokenPayment",
        "redemptionBackingProductBound", "redemptionHolderProductBound", "redemptionFeeCappedAtProceeds",
        "redemptionFeeEqualToProceeds", "redemptionFeeLeavesPositivePayout",
    },
    "conversion": (
        {f"conversion{direction}{transition}" for direction in ("Buy", "Sell")
         for transition in ("HopStart", "HopStep", "HopIdentity", "HopZero", "ConstituentSettlement",
                            "CurrencySettlement", "LegFoldStart", "LegFold", "WalletSettlement",
                            "ExistingAllowance", "LateLimitRollback")} |
        {"conversionRoutedSellExactPrefund", "conversionRoutedSellPrefundRefund",
         "conversionRoutedSellPrefundRefundUnavailable", "conversionRoutedSellQuoteLimitRollback",
         "conversionRoutedSellPreservesOpeningBudget", "conversionRoutedSellUnderprefundRollback",
         "conversionExternalSellSettlementPermission", "conversionBuySettlementPermission"}
    ),
    "isolation": (
        {f"isolation{transition}{basket}"
         for transition in ("Mint", "Borrow", "Extend", "Repay", "Recover", "Redeem", "Fund", "Claim", "RouteDust")
         for basket in ("First", "Second")} |
        {
            "isolationInitialize", "isolationAdvanceTime", "isolationDonate", "isolationFundedTreasuryWithdrawal",
            "isolationRejectBackingOverspend", "isolationRejectRewardsOverspend", "isolationRejectFeesOverspend",
            "isolationRepayFirstThenRecoverSecond", "isolationRecoverSecondThenRepayFirst",
            "isolationRepaySecondThenRecoverFirst", "isolationRecoverFirstThenRepaySecond",
            "isolationTerminalRedemptionDustAndWithdrawal",
        }
    ),
}


def check_inventory(actual, expected, label):
    measured = set(actual)
    require(len(actual) == len(measured) and measured == set(expected),
            (label, "missing", sorted(set(expected) - measured), "unexpected", sorted(measured - set(expected)),
             "duplicate entries", len(actual) - len(measured)))


def check_model(query, expected, *, independent_reach=False):
    rules = json.loads((query / "rules.json").read_text())
    require(isinstance(rules, list) and all(
        isinstance(rule, dict) and set(rule) == {"rule", "reach", "negated"} and isinstance(rule["rule"], str)
        for rule in rules
    ), "Malformed model rules")
    check_inventory([rule["rule"] for rule in rules], expected, "Model rules")
    check_inventory([path.stem for path in query.glob("*.smt2")], expected, "Model queries")
    check_inventory([path.stem for path in query.glob("*.witness")], expected, "Model witnesses")
    reach = query / "reach"
    if independent_reach:
        check_inventory([path.stem for path in reach.glob("*.smt2")], expected, "Model reach queries")
    require(not list(query.glob("*.failure")), "Model counterexample")
    for rule in rules:
        name = rule["rule"]
        witness = (query / (name + ".witness")).read_text().strip()
        require(rule["reach"] == "sat" and rule["negated"] == "unsat" and witness, name)
        if independent_reach:
            require(witness.startswith("[") and witness.endswith("]") and witness[1:-1].strip(),
                    (name, "Malformed model reach witness"))
            with (reach / (name + ".smt2")).open() as script:
                require(script.readline().rstrip("\n") == f"; reach {name}", (name, "Model reach query identity"))
    return rules


def model(out, env, selection=None):
    rules = MODEL_RULES if selection is None else {label: MODEL_RULES[label] for label in selection}
    results = {}
    for label, expected in rules.items():
        d = out / "model" / label
        d.mkdir(parents=True)
        query = d / "queries"
        run(d, "z3", [sys.executable, KIT / (label + ".py")], dict(env, RESULT_DIR=str(query)))
        independent_reach = label in REACH_QUERY_MODELS
        results[label] = check_model(query, expected, independent_reach=independent_reach)
        for rule in results[label]:
            name = rule["rule"]
            answer = run(d, name, ["cvc5", "--lang", "smt2", "--tlimit=10000", query / (name + ".smt2")], env, 20)
            require(answer.strip() == "unsat", name)
            if independent_reach:
                reach_query = query / "reach" / (name + ".smt2")
                reach = run(d, "reach-" + name, ["cvc5", "--lang", "smt2", "--tlimit=10000", reach_query], env, 20)
                require(reach.strip() == "sat", (name, "Model reach result"))
        if label == "masks":
            coverage = json.loads((query / "coverage.json").read_text())
            require(coverage == {"validFullWidthMasks": 131071}, "Full-width mask coverage")
            results["validFullWidthMasks"] = coverage["validFullWidthMasks"]
    return results


def artifact(out, name, rows, *, source=None):
    folder = source or name + (".t.sol" if name.endswith("FV") else ".sol")
    obj = json.loads((out / folder / (name + ".json")).read_text())
    require(obj["metadata"]["settings"]["metadata"]["bytecodeHash"] == "ipfs", name)
    for kind in ("bytecode", "deployedBytecode"):
        record(rows, name + "." + kind, obj[kind]["object"])
    return obj


def check_forge(log, n, suites=None):
    summaries = re.findall(
        r"^Ran (\d+) test suites?(?: in [^:\n]+)?: (\d+) tests passed, (\d+) failed, (\d+) skipped"
        r"(?: \((\d+) total tests\))?$", log, flags=re.M,
    )
    require(len(summaries) == 1, "Expected one complete Forge summary")
    count, passed, failed, skipped, total = summaries[0]
    require(int(passed) == n and failed == skipped == "0" and (not total or int(total) == n)
            and (suites is None or int(count) == suites)
            and len(re.findall(r"^\[PASS\] ", log, re.M)) == n
            and not re.search(r"^\[(?:FAIL|SKIP)\b", log, re.M), "Incomplete Forge results")


def cases(names):
    return {name + "()" for name in names.split()}


# MatrixFV uses deposit amount minus one as the bit index.
MATRICES = {
    "MatrixFV": ("test_pair", 256, 4), "BilateralFV": ("test_matrix", 128, 8),
    "IndexCapacityMatrixFV": ("test_headroom", 256, 4),
    "IndexedAmountCapacityMatrixFV": ("test_headroom", 256, 4),
    "FundingArithmeticMatrixFV": ("test_quotient", 256, 4),
}


def matrix_sections(contract):
    prefix, count, width = MATRICES[contract]
    return {
        f"{prefix}{index}()": ((1 << width) - 1) << first
        for index, first in enumerate(range(0, count, width))
    }


BASELINE_INVARIANT = "invariantSharedCustodyAndPoolIsolation()"
BASELINE_INVARIANT_SUITE = "test/liquidity/BasketConversionInvariant.t.sol:BasketConversionInvariantTest"
BASELINE_REGRESSIONS = {
    "test/liquidity/CanonicalPoolLifecycle.t.sol:CanonicalPoolLifecycleTest": cases("""
        testCanonicalPoolFeeOverrideIsOwnerControlledAndUsesRegisteredPool
        testCreatorSuppliesPoolConfigurationWithAnIndependentBasketHook
        testIntegrationIdentityCanOnlyBeInstalledOnce testLaunchHelpersRejectDirectCalls
        testProtocolPoolFeeRateRejectsUnregisteredPoolId testSingleAssetBasketCreatesOneDerivedCanonicalPool
        testSixteenAssetBasketCreatesOnePoolPerConstituent testThreeAssetBasketCreatesOnePoolPerConstituent
    """),
    "test/liquidity/BasketConversionWallet.t.sol:BasketConversionWalletTest": cases("""
        testLateBoundsRollBackActualWalletAndRewardReservationChanges
        testSixteenConstituentZapAndRouterBothChargeOneFeeAndSettleWalletBalances
        testWalletCreditBlocksBothSellsAndFullExitPreservesPriorEarnings
    """),
    "test/liquidity/NativeBasketRewards.t.sol:NativeBasketRewardsTest": cases("""
        testActivePolAndMaintenanceTipLeaveLostPendingHolderShareWithTreasury
        testCurrencyEligibilityUsesBasketRewardAssetsAndMatureHoldings
        testEligibleSwapAndSettlementDoNotReadFullPoolOrBasketViews
        testImpairedExitPreservesFrozenCreditAndPaysOtherAsset
        testInactivePolPreservesEligibleBasketAndStaticsRewards testNativeBasketShareDoesNotInflateZeroPolMaintenanceTip
        testNativeFeesPayEligibleWethBasketRewards testNativeFeesStillFallBackBeforeHolderEligibility
        testNativeFeesStillFallBackWhenBasketHasNoWeth testRestrictedStakerRewardsFundAndPayThroughOriginatingPool
    """),
    "test/liquidity/BasketMarketRevenue.t.sol:BasketMarketRevenueTest": cases("""
        testBilateralRewardsWithBasketZeroAsCurrencyOne testBilateralRewardsWithBasketZeroAsCurrencyZero
        testEachBasketEligibilityFallsBackIndependentlyWithAndWithoutPol
        testNestedCanonicalPoolRewardsEachTokenInsteadOfTheParentConstituentBook
        testPoolCreatorControlsPaidActivationInsteadOfEitherBasketCreator
    """),
    "test/liquidity/ProtocolPoolMaintenance.t.sol:ProtocolPoolMaintenanceTest": cases("""
        testRevenueSettlementIsPermissionlessSingleCurrencyAndTreasuryFunded
    """),
    BASELINE_INVARIANT_SUITE: {BASELINE_INVARIANT},
}

WALLET_FLOWS = {
    "test/liquidity/FullExitFV.t.sol:FullExitFV": cases("""
        test_claimEveryLegAfterRouterExit test_claimEveryLegAfterZapExit
    """),
    "test/liquidity/BilateralFV.t.sol:BilateralFV": set(matrix_sections("BilateralFV")) | {
        "testFuzz_bilateralSettlement(uint256)",
    },
    "test/liquidity/WalletHistoryFV.t.sol:WalletHistoryFV": {"testFuzz_history(uint256)"},
}

COLLECTION_WITNESSES = cases("test_expired test_receipt test_tooEarly test_warmDuring")
WALLET_WITNESSES = {
    ".tooling/proof/ActualManagerFV.t.sol:ActualManagerFV": COLLECTION_WITNESSES,
    ".tooling/proof/CollectionFV.t.sol:CollectionFV": COLLECTION_WITNESSES,
    ".tooling/proof/CreditFV.t.sol:CreditFV": cases("""
        testReachabilityRecoveryLarge testReachabilityRecoverySmall
        testReachabilityWarmupLarge testReachabilityWarmupSmall
    """),
    ".tooling/proof/WalletFV.t.sol:WalletFV": cases("""
        test_capacityfalse test_capacitytrue test_exclusions test_maxBook test_restartfalse test_restarttrue
        test_ring test_sellBuyfalse test_sellBuytrue test_topupfalse test_topuptrue
    """),
    ".tooling/proof/ZapFV.t.sol:ZapFV": cases("test_buyBound test_mature test_pending test_sellBound"),
    ".tooling/proof/CustodyFV.t.sol:CustodyFV": cases("""
        test_finalRedemption test_redemption
        test_reachabilityBasketTokenFundingAndPayout test_reachabilityDuplicateBatchPaysOnlyOnce
        test_reachabilityOptOutRejectsSingleAndSkipsDuplicateBatch test_reachabilityPaysWalletAfterExitAndIsolatesSharedAsset
        test_reachabilityPrimaryFeeTreasuryFallback test_reachabilityPrimaryFeeWalletSplit
        test_reachabilityV4FeeReceiptTreasuryFallback test_reachabilityV4FeeReceiptWalletSplit
        test_sweep_basketTokenFundingAndPayout test_sweep_duplicateBatchPaysOnlyOnce
        test_sweep_optOutRejectsSingleAndSkipsDuplicateBatch test_sweep_paysWalletAfterExitAndIsolatesSharedAsset
        test_sweep_primaryFeeTreasuryFallback test_sweep_primaryFeeWalletSplit
        test_sweep_v4FeeReceiptTreasuryFallback test_sweep_v4FeeReceiptWalletSplit
    """),
}

CUSTODY_MATRIX = {".tooling/proof/MatrixFV.t.sol:MatrixFV": set(matrix_sections("MatrixFV"))}


CREDIT_FLOWS = {
    "test/liquidity/CreditBackingFlowFV.t.sol:CreditBackingFlowFV": cases("""
        test_RepayThenRecoverWithHealthyRedemption test_RecoverThenRepayWithImpairedRedemption
    """),
    "test/liquidity/SelectiveCreditFlowFV.t.sol:SelectiveCreditFlowFV": cases("""
        test_SelectiveRecoveryOrdersPreserveBooks test_SelectiveConsentAndSettlement
        test_SelectiveIncreaseMaintainsIndependentTermsAndFeeCarry
        test_SelectiveImpairmentFreezesReserveAndReleasesStaleLock
    """),
}

# Each required successful symbolic branch has a concrete witness using the same fixture.
CREDIT_TRANSITIONS = {
    "check_CloseOrder(bool)": cases("testReachabilityRepayThenRecover testReachabilityRecoverThenRepay"),
    "check_ExtensionRollback()": cases("testReachabilityExtensionRollbackAndRetry"),
    "check_LockedRedemption(bool)": cases("testReachabilityHealthyLockedRedemption testReachabilityImpairedLockedRedemption"),
}
SELECTIVE_MATH_TRANSITIONS = {
    "check_ExactBackingIncrement(bool)": cases("test_WholeShareIncrement test_FractionalIncrement"),
    "check_RoundedRequirementAndFeeCarry(bool)": cases("test_PenaltyDominates test_LtvDominates"),
}
CREDIT_WITNESSES = {
    ".tooling/proof/CreditBackingFV.t.sol:CreditBackingFV": set().union(*CREDIT_TRANSITIONS.values()),
    ".tooling/proof/SelectiveCreditMathFV.t.sol:SelectiveCreditMathFV":
        set().union(*SELECTIVE_MATH_TRANSITIONS.values()) | cases("test_FullWidthMathAndOverflowBoundary"),
}


REWARD_FLOWS = {
    "test/liquidity/AccrualFlowFV.t.sol:AccrualFlowFV": cases("""
        test_EagerAndDeferredActivationAcrossIdleAndSlotReuse test_MovesWholeCarryToTreasuryOnDenominatorChanges
        test_ClosedPeriodDustAndRestartDoNotReviveFractions test_SaturationAfterPendingActivationPreservesClaimsAndExit
    """),
    "test/liquidity/ClaimHistoryFlowFV.t.sol:ClaimHistoryFlowFV": cases("""
        test_MaskedClaimCarriesFractionsAtConfiguredPositions test_BeneficiaryBatchLimitLateFailureAndRetry
    """),
    "test/liquidity/IsolationFlowFV.t.sol:IsolationFlowFV": cases("""
        test_RepayThenRecoverAcrossBaskets test_RecoverThenRepayAcrossBaskets
    """),
}

REWARD_TRANSITIONS = {
    "AccrualFV": {
        "check_CapacityAfterPendingActivation(bool)": cases("""
            testReachabilityIndexCapacityAfterActivation testReachabilityIndexedAmountCapacityAfterActivation
        """),
        "check_SplitFundingInSamePeriod(bool)": cases("""
            testReachabilitySplitFundingSmallThenLarge testReachabilitySplitFundingLargeThenSmall
        """),
        "check_DeferredActivationAfterIdleAndReuse(bool)": cases("""
            testReachabilityDeferredActivationAfterPendingDebit testReachabilityDeferredActivationAfterMixedDebit
        """),
        "check_ClosedPeriodFractionsStayDiscarded()": cases("testReachabilityClosedPeriodFractionsStayDiscarded"),
    },
    "ClaimHistoryFV": {
        "check_MaskedClaimAfterMaturity(bool)": cases("""
            test_MaskedClaimRollsMaturity test_MaskedClaimUsesRecordedMaturity
        """),
        "check_BeneficiaryBatchRollback(bool)": cases("""
            test_BeneficiaryBatchRollbackForward test_BeneficiaryBatchRollbackReverse
        """),
    },
    "IsolationFV": {
        "check_CloseAndExitOrder(bool)": cases("""
            testReachabilityRepayExitThenRecoverExit testReachabilityRecoverExitThenRepayExit
        """),
        "check_LateRedemptionRollback()": cases("testReachabilityLateRedemptionRollbackAndRetry"),
    },
}
REWARD_WITNESSES = {
    f".tooling/proof/{contract}.t.sol:{contract}": set().union(*checks.values())
    for contract, checks in REWARD_TRANSITIONS.items()
}


SETTLEMENT_FLOWS = {
    "test/liquidity/SettlementFlowFV.t.sol:SettlementFlowFV": cases("""
        test_PricedClaimsSurviveHolderMaturityUntilPaidInBasketToken
        test_DelayedCollectionFallsBackWhenEligibilityDisappears
        test_DelayedCollectionFallsBackWhenCapacityShrinks
        test_RedemptionFeeAboveProceedsCapsAtBacking
    """),
    "test/liquidity/ConversionCustodyFlowFV.t.sol:ConversionCustodyFlowFV": cases("""
        test_ZapBuyMultihopCustodyAndLateRollback test_ZapSellMultihopCustodyAndLateRollback
        test_RoutedSellMultihopCustodyAndLateRollback test_RepeatedRoutedSellsPreserveSettlementState
    """),
}

ROUTER_REGRESSIONS = {
    "test/liquidity/BasketConversion.t.sol:BasketConversionTest": cases("""
        testRealHookBuyPrefundedSellAndBacking
        testThirdPartySellSettlesBasketInputAfterSwap
        testRouterPartiallyPrefundedSellNetsOrdinaryPoolBuy
        testRouterRejectsNegativeFinalBasketDeltaWithPoolInventory
        testMintSellArbitrageWithNoQuoteAllowance testBuyRedeemArbitrageWithNoQuoteAllowance
    """),
}

SETTLEMENT_TRANSITIONS = {
    "SettlementFV": {
        "check_ExactInputBasketTokenSettlement(bool)": cases("""
            testReachabilityExactInputHolderPayout testReachabilityExactInputDelayedFallback
        """),
        "check_ExactOutputBasketTokenSettlement(bool)": cases("""
            testReachabilityExactOutputHolderPayout testReachabilityExactOutputDelayedFallback
        """),
        "check_RedemptionFeeCap()": cases("testReachabilityRedemptionFeeCap"),
    },
    "ConversionCustodyFV": {
        "check_CompactRoundTrip(bool)": cases("""
            testReachabilityCompactSmallRoundTrip testReachabilityCompactLargeRoundTrip
        """),
        "check_CompactLateFailureAndRetry(bool)": cases("""
            testReachabilityCompactLateBuyFailureAndRetry testReachabilityCompactLateSellFailureAndRetry
        """),
    },
}

SETTLEMENT_WITNESSES = {
    f".tooling/proof/{contract}.t.sol:{contract}": set().union(*checks.values())
    for contract, checks in SETTLEMENT_TRANSITIONS.items()
}


COMPACT_REGRESSIONS = {
    "test/libraries/LibPackedAmounts.t.sol:LibPackedAmountsTest": cases("""
        testGoldenVectors testZeroEncodingAtConstituentLimit testRejectsInvalidWidthsAndLengths
        testRejectsRedundantWidth testRejectsInvalidConstituentCount
    """) | {"testFuzzRoundTripAcrossWidths(uint256[16],uint256,uint256)"},
    "test/basket/PackedBasketAmounts.t.sol:PackedBasketAmountsTest": cases("""
        testPackedMintAndRedemptionRejectMalformedAmountsAndSettleCanonicalAmounts
        testPackedImpairedRedemptionRejectsMalformedAmountsAndPaysHealthyAsset
        testPackedExtensionRejectsMalformedAmountsAndChargesQuotedFees
    """),
    "test/liquidity/BasketConversionCompact.t.sol:BasketConversionCompactTest": cases("""
        testChangedPresetRejectsStaleBuyAndExecutesNewRoutes
        testPresetLookupUsesPoolAndDirectionAndRejectsClearedPreset testRejectsMixedAndEmptyRouting
        testMalformedLimitsRejectBeforePrefundOrCustodyOnBothAdapters testHookIndependentlyRejectsMalformedLimits
        testCompactZapReplacesArraySelectors testSecondConstituentBoundsApplyWithPermissiveAggregateLimit
    """),
    "test/rewards/BasketHolderRewards.t.sol:BasketHolderRewardsTest": cases("""
        testFundingCreditsMeasuredReceiptAndInexactPayoutPreservesCredit testFundingChecksAssetMembershipOnce
        testRewardTokenCallbacksCannotReenterCustodyOrPayTwice testRewardClaimPreservesCreditDuringCustodyShortfall
        testUnsupportedRestrictedAndPendingOnlyFundingAreAtomic testBatchesHonorLimitsDuplicatesAndWalletWidePreferences
        testBasketTokenPayoutUsesExactAuthorityAndIsPendingOnReceipt
        testRepeatedDustSyncKeepsClaimsPayableAfterAllHoldersExit
    """),
    "test/rewards/BasketWalletLifecycle.t.sol:BasketWalletLifecycleTest": {
        "testWalletCanMintTradeExitAndClaimAllSeventeenRewardAssets()",
        "testLockedSharesMatureAndRecoveryBurnConsumesPendingBeforeEarnedWeight()",
    },
    "test/liquidity/FlashArbitrage.t.sol:FlashArbitrageTest": cases("""
        testFlashMintAndCanonicalSalesProduceFeeAwareConstituentProfit
        testProductionReceiverReturnsNetConstituentProfitToExecutor testProductionReceiverRejectsExpiredQuoteBeforePullingTopUps
        testProductionReceiverInvalidPoolRollsBackTopUpsAndFlashState
        testProductionReceiverUnprofitableRouteRollsBackTopUpsAndFlashState
        testProductionReceiverBuysAndRedeemsMultiAssetBasketForConstituentProfit
        testProductionReceiverPreservesPreexistingBalancesDuringBuyAndRedeem
        testProductionReceiverRejectsExpiredBuyRouteBeforeFlash testProductionReceiverRejectsMalformedOrOverfundedBuyRoutes
        testProductionReceiverRejectsUnauthenticatedCallbacks testCanonicalSwapRoutesOnlySelectedLegToGlobalStakers
        testUnprofitableRouteRevertsWithoutChangingAnyProtocolOrPoolBook
        testUnprofitableBuyAndRedeemRevertsWithoutChangingProtocolOrPoolBooks testProductionReceiverRejectsNoncanonicalBuyPool
    """) | {
        "testFuzzUnderpricedArbitrageAcrossQuantitiesFeesAndDivergence(uint256,uint256,uint256,uint256,uint256,uint256)",
        "testFuzzOverpricedArbitrageAcrossQuantitiesFeesAndDivergence(uint256,uint256,uint256,uint256,uint256,uint256)",
    },
    "test/liquidity/RestrictedBasketArbitrage.t.sol:RestrictedBasketArbitrageTest": cases("""
        testMintAndSellSettlesRestrictedTopUpsAndProfitWithoutSpendingOldBalances
        testBuyAndRedeemSettlesRestrictedProfitWithoutSpendingOldBalances
        testUnregisteredReceiverAndOutOfScopeSettlementCannotMoveRestrictedTokens
        testProfitBoundFailureRollsBackRestrictedTopUpsAndAuthorizations
        testScopedTicketsRejectWrongExecutorReplayAndPreexistingBalance
    """),
}

COMPACT_FLOWS = {
    "test/liquidity/BatchHistoryFV.t.sol:BatchHistoryFV": {
        "test_batchHistoryAcrossWarmUpAndExit()", "testFuzz_batchHistoryAcrossWarmUpAndExit(uint256)",
    },
    "test/liquidity/ConversionBoundsFV.t.sol:ConversionBoundsFV": cases("""
        test_ZapBuyCommittedBoundsAndRollback test_ZapSellCommittedBoundsAndRollback
        test_RouterHookBuyCommittedBoundsAndRollback test_RouterHookSellCommittedBoundsAndRollback
    """),
}

COMPACT_WITNESSES = {
    ".tooling/proof/PresetResolutionFV.t.sol:PresetResolutionFV": cases("""
        test_BuyPresetWithZeroSecondLimit test_SellPresetWithMaximumSecondByte
    """),
    ".tooling/proof/PackedFV.t.sol:PackedFV": cases("""
        testPackedAllShapes testPackedZerosAllCounts testPackedRejectsMalformedShapes
        testPackedRejectsInvalidHeadersAndCounts
    """),
    ".tooling/proof/PackedSettlementFV.t.sol:PackedSettlementFV": cases("""
        test_ExactWidthPackedMint test_LargerPackedMint test_HealthyPackedRedemption test_ImpairedPackedRedemption
        test_ExactPackedExtension test_OverpaidPackedExtension test_ArrayMintAndPackedMintMatch
    """),
    ".tooling/proof/MaskFV.t.sol:MaskFV": cases("""
        test_smallMasks test_maximumBasketMaskBoundaries test_lateTransferFailureRestoresPaidShareAndDust
    """),
}

PACKED_COVERAGE = {
    "packed canonical vectors": 1024,
    "packed malformed vectors": 1520,
}


def check_forge_inventory(log, expected):
    check_forge(log, sum(map(len, expected.values())), len(expected))
    parts = re.split(r"^Ran (\d+) tests? for ([^\n]+)$", log, flags=re.M)
    suites = list(zip(parts[1::3], parts[2::3], parts[3::3]))
    check_inventory([suite for _, suite, _ in suites], expected, "Forge suites")
    for count, suite, output in suites:
        names = re.findall(r"^\[PASS\] (\w+\([^)]*\))(?:[ \t].*)?$", output, flags=re.M)
        require(int(count) == len(names), suite)
        check_inventory(names, expected[suite], suite)
    return {suite: output for _, suite, output in suites}


def check_coverage(log, expected):
    for label, count in expected.items():
        seen = re.findall(r"^[ \t]+" + re.escape(label) + r": (.*)$", log, flags=re.M)
        require(seen == [str(count)], (label, count, seen))


def check_claim_partition_coverage(suites):
    suite = ".tooling/proof/ProductionAccountingFV.t.sol:ProductionAccountingFV"
    require(suite in suites, "Missing claim partition witness suite")
    parts = re.split(r"^\[PASS\] (\w+\([^)]*\))(?:[ \t].*)?$", suites[suite], flags=re.M)
    logs = [output for name, output in zip(parts[1::2], parts[2::2])
            if name == "testReachabilitySymbolicClaimPartitions()"]
    require(len(logs) == 1, "Missing or duplicate claim partition witness")
    expected = {"claim partition histories": 25, "claim partition coverage": 33554431}
    check_coverage("\n".join(suites.values()), expected)
    check_coverage(logs[0], expected)
    return expected


def check_denominator_wrapper_coverage(suites):
    suite = ".tooling/proof/ProductionAccountingFV.t.sol:ProductionAccountingFV"
    require(suite in suites, "Missing denominator wrapper witness suite")
    parts = re.split(r"^\[PASS\] (\w+\([^)]*\))(?:[ \t].*)?$", suites[suite], flags=re.M)
    logs = [output for name, output in zip(parts[1::2], parts[2::2])
            if name == "testReachabilitySymbolicDenominatorMixedRemainders()"]
    require(len(logs) == 1, "Missing or duplicate denominator wrapper witness")
    expected = {"denominator wrapper histories": 4, "denominator wrapper coverage": 15}
    check_coverage("\n".join(suites.values()), expected)
    check_coverage(logs[0], expected)
    return expected


def check_fuzz_runs(log, signatures, runs):
    for signature in signatures:
        pattern = r"^\[PASS\] " + re.escape(signature) + r" \(runs: (\d+),"
        require(re.findall(pattern, log, flags=re.M) == [str(runs)], (signature, runs))


def check_invariant_runs(log, signature, runs, calls, reverts):
    pattern = r"^\[PASS\] " + re.escape(signature) + r" \(runs: (\d+), calls: (\d+), reverts: (\d+)\)$"
    require(re.findall(pattern, log, flags=re.M) == [(str(runs), str(calls), str(reverts))],
            (signature, runs, calls, reverts))


def check_forge_sections(log, contract, expected_counts=None):
    prefix, _, _ = MATRICES[contract]
    expected = matrix_sections(contract)
    parts = re.split(r"^Ran \d+ tests? for .+:(\w+)$", log, flags=re.M)
    suites = [output for name, output in zip(parts[1::2], parts[2::2]) if name == contract]
    require(len(suites) == 1, f"Expected one Forge suite for {contract}")
    tests = re.split(r"^\[PASS\] (\w+\([^)]*\))(?:[ \t].*)?$", suites[0], flags=re.M)
    seen, coverage = set(), {}
    for name, output in zip(tests[1::2], tests[2::2]):
        if not name.startswith(prefix):
            continue
        require(name in expected and name not in seen, f"Unexpected or duplicate Forge section {contract}.{name}")
        masks = re.findall(r"^[ \t]+matrix coverage: (.*)$", output, flags=re.M)
        require(len(masks) == 1 and re.fullmatch(r"0x[0-9a-fA-F]{64}", masks[0])
                and int(masks[0], 16) == expected[name], f"Incomplete matrix coverage for {contract}.{name}")
        check_coverage(output, expected_counts or {})
        coverage[name] = dict(mask=f"0x{int(masks[0], 16):064x}", **(expected_counts or {}))
        seen.add(name)
    missing = sorted(expected.keys() - seen)
    require(not missing, f"Missing Forge sections for {contract}: {missing}")
    return coverage


POOL_KEY = "(address,address,uint24,int24,address)"
SWAP_PARAMS = "(bool,int256,uint160)"
CONVERSION_ROUTE = f"(address[],{POOL_KEY}[],bytes[])"
CONVERSION_REQUEST = f"(uint256,uint256,bytes,bytes32,{CONVERSION_ROUTE}[])"
CONVERSION_STEP = f"({POOL_KEY},{SWAP_PARAMS},bytes)"
COMPACT_ABI = {
    "BasketMintFacet": {"mint(uint256,uint256,address,bytes)": ("uint256[]",)},
    "BasketRedemptionFacet": {
        "redeem(uint256,uint256,address,bytes)": ("uint256[]",),
        "redeemImpaired(uint256,uint256,address,bytes)": ("uint256[]",),
    },
    "LendingFacet": {"extend(uint256,bytes)": ("uint256[]",)},
    "BasketHolderRewardsFacet": {"claimBasketHolderRewards(uint256,uint32)": ("uint256[]",)},
    "BasketConversionFacet": {
        "mintBasketConversion(bytes32,uint256,address,uint256[])": (),
        "prefundBasketConversion(bytes32,address,uint256)": (),
    },
    "StaticsBasketConversionHook": {
        f"setPreset(bytes32,bool,{CONVERSION_ROUTE}[])": (),
        "preset(bytes32,bool)": (CONVERSION_ROUTE + "[]",),
        f"beforeSwap(address,{POOL_KEY},{SWAP_PARAMS},bytes)": ("bytes4", "int256", "uint24"),
    },
    "StaticsBasketConversionZap": {
        f"buy(bytes32,uint256,address,{CONVERSION_REQUEST})": ("uint256",),
        f"sell(bytes32,uint256,address,{CONVERSION_REQUEST})": ("uint256",),
        "unlockCallback(bytes)": ("bytes",),
    },
    "StaticsBasketConversionRouter": {
        f"execute(bytes32,{CONVERSION_STEP}[],uint256,(uint256,uint256,uint256,uint256))": ("int256",),
        "unlockCallback(bytes)": ("bytes",),
    },
    "StaticsFlashArbitrageReceiver": {
        f"executeMintAndSell(uint256,uint256,{POOL_KEY}[],uint256[],uint256[],uint256)": ("address[]", "uint256[]"),
        f"executeBuyAndRedeem(uint256,uint256,{POOL_KEY}[],uint256[],uint256[],uint256)": ("address[]", "uint256[]"),
        "onStaticsFlashLoan(address,uint256,address[],uint256[],uint256[],bytes)": ("bytes32",),
        "unlockCallback(bytes)": ("bytes",),
    },
}


def abi_type(item):
    kind = item["type"]
    if not kind.startswith("tuple"):
        return kind
    components = ",".join(map(abi_type, item["components"]))
    return "(" + components + ")" + kind[len("tuple"):]


def check_abi(abi, expected, contract):
    names = {name.split("(", 1)[0] for name in expected}
    signatures, outputs = [], {}
    for item in abi:
        if item["type"] != "function" or item["name"] not in names:
            continue
        signature = item["name"] + "(" + ",".join(map(abi_type, item["inputs"])) + ")"
        signatures.append(signature)
        outputs[signature] = tuple(map(abi_type, item["outputs"]))
    check_inventory(signatures, expected, contract + " ABI")
    require(outputs == expected, (contract, "ABI return types", outputs))


def forge_named(directory, label, expected, args, env):
    paths = [key.rsplit(":", 1)[0] for key in expected]
    path_filter = paths[0] if len(paths) == 1 else "{" + ",".join(paths) + "}"
    log = run(directory, label, args + ["--match-path", path_filter], env)
    suites = check_forge_inventory(log, expected)
    return log, suites


def flow_environment(out, env):
    d = isolate(out, "flows", complete=True)
    shutil.copytree(KIT / "flows", d / "test/liquidity", dirs_exist_ok=True)
    default = dict(env, HOME=str(out), FOUNDRY_PROFILE="default")
    del default["FOUNDRY_SOLC"]
    foundry_config(d, default)
    forge = ["forge", "test", "--offline", "--threads", "3", "--fuzz-seed", "0x876abc", "-vv"]
    return d, default, forge


def quote_credit_flows(d, forge, env):
    forge_named(d, "quote-credit-flows", QUOTE_CREDIT_FLOWS, forge, env)
    rows = {}
    for name in QUOTE_CREDIT_ARTIFACTS:
        obj = artifact(d / "out", name, rows)
        if name in QUOTE_CREDIT_ABI:
            check_abi(obj["abi"], QUOTE_CREDIT_ABI[name], name)
            rows[name + ".abi"] = digest(json.dumps(obj["abi"], sort_keys=True).encode())
    (d / "quote-credit-bytecodes.json").write_text(json.dumps(rows, indent=2))
    return rows


def flows(out, env):
    d, default, forge = flow_environment(out, env)
    _, baseline = forge_named(d, "baseline", BASELINE_REGRESSIONS, forge + ["--fuzz-runs", "64"], default)
    check_invariant_runs(baseline[BASELINE_INVARIANT_SUITE], BASELINE_INVARIANT, 256, 12800, 0)
    wallet, _ = forge_named(d, "wallet", WALLET_FLOWS, forge + ["--fuzz-runs", "1024"], default)
    check_forge_sections(wallet, "BilateralFV")
    check_fuzz_runs(wallet, ["testFuzz_bilateralSettlement(uint256)", "testFuzz_history(uint256)"], 1024)
    regressions, _ = forge_named(d, "compact-regressions", COMPACT_REGRESSIONS,
                                 forge + ["--fuzz-runs", "64"], default)
    check_fuzz_runs(regressions, [name for names in COMPACT_REGRESSIONS.values()
                                 for name in names if name.startswith("testFuzz")], 64)
    compact, _ = forge_named(d, "compact-flows", COMPACT_FLOWS, forge + ["--fuzz-runs", "1024"], default)
    check_fuzz_runs(compact, [name for names in COMPACT_FLOWS.values()
                             for name in names if name.startswith("testFuzz")], 1024)
    forge_named(d, "credit-flows", CREDIT_FLOWS, forge, default)
    forge_named(d, "reward-flows", REWARD_FLOWS, forge, default)
    forge_named(d, "settlement-flows", SETTLEMENT_FLOWS, forge, default)
    forge_named(d, "production-flows", PRODUCTION_FLOWS, forge, default)
    quote_credit_flows(d, forge, default)
    router_tests = sorted(signature.split("(")[0] for tests in ROUTER_REGRESSIONS.values() for signature in tests)
    router_pattern = r"^(?:" + "|".join(map(re.escape, router_tests)) + r")(?:\(\))?$"
    forge_named(d, "router-regressions", ROUTER_REGRESSIONS, forge + ["--match-test", router_pattern], default)

    rows = {}
    companions = ("StaticsBasketToken StaticsBasketRewardLedger ProtocolPoolMaintenanceFacet "
                  "StaticsBasketHook GlobalRewardsFacet PositionManager Permit2 BilateralFV FullExitFV "
                  "WalletHistoryFV").split()
    flow_suites = COMPACT_FLOWS | CREDIT_FLOWS | REWARD_FLOWS | SETTLEMENT_FLOWS | PRODUCTION_FLOWS
    flow_contracts = [suite.rsplit(":", 1)[1] for suite in flow_suites]
    for name in (*companions, *COMPACT_ABI, *flow_contracts):
        obj = artifact(d / "out", name, rows)
        if name in COMPACT_ABI:
            check_abi(obj["abi"], COMPACT_ABI[name], name)
            rows[name + ".abi"] = digest(json.dumps(obj["abi"], sort_keys=True).encode())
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


REWARD_SYMBOLIC = {
    "AccrualFV": {
        "check_CapacityAfterPendingActivation(bool)": 2,
        "check_SplitFundingInSamePeriod(bool)": 2,
        "check_DeferredActivationAfterIdleAndReuse(bool)": 2,
        "check_ClosedPeriodFractionsStayDiscarded()": 1,
    },
    "ClaimHistoryFV": {"check_MaskedClaimAfterMaturity(bool)": 2, "check_BeneficiaryBatchRollback(bool)": 2},
    "IsolationFV": {"check_CloseAndExitOrder(bool)": 2, "check_LateRedemptionRollback()": 1},
}

SETTLEMENT_SYMBOLIC = {
    "SettlementFV": {
        "check_ExactInputBasketTokenSettlement(bool)": 2,
        "check_ExactOutputBasketTokenSettlement(bool)": 2,
        "check_RedemptionFeeCap()": 1,
    },
    "ConversionCustodyFV": {
        "check_CompactRoundTrip(bool)": 2,
        "check_CompactLateFailureAndRetry(bool)": 2,
    },
}


CREDIT_REVENUE_SYMBOLIC = {
    "CreditRevenueFV": {
        "check_CreditRevenueSplit(uint16,uint16,uint16,bool,bool)": 4,
        "check_DefaultCreditRevenueSplit(uint64,bool,bool)": 4,
    },
}
CREDIT_REVENUE_FUZZ = "testFuzz_FullWidthCreditRevenue(uint256,uint16,uint16,bool,bool)"
CREDIT_REVENUE_WITNESSES = {
    ".tooling/proof/CreditRevenueFV.t.sol:CreditRevenueFV": cases("""
        test_BothEligibleWithDust test_OnlyHolderEligible test_OnlyStakerEligible test_NeitherEligible
        test_FullWidthAmount
    """) | {CREDIT_REVENUE_FUZZ},
}

SELECTIVE_DRAW = "(uint256,bool,uint256,bytes,uint256,bytes)"

QUOTE_CREDIT_ABI = {
    "LendingFacet": {
        f"borrow({SELECTIVE_DRAW},address)": ("uint256", "uint256[]"),
        "repay(uint256,bytes)": (),
        "offset(uint256,bytes)": (),
        "extend(uint256,bytes)": ("uint256[]",),
        "claimReleased(uint256,address,uint256)": (),
        "basketCreditFeeAllocation()": ("uint16", "uint16"),
        "setBasketCreditFeeAllocation(uint16,uint16)": (),
    },
    "LendingRecoveryFacet": {
        "recover(uint256)": (),
        "closeImpaired(uint256)": (),
        "syncCreditLock(uint256,address)": ("uint256",),
        f"quoteBorrow(address,{SELECTIVE_DRAW})": (
            "(address[],uint256[],uint256[],uint256[],uint256[],uint40,uint256,uint256,uint256,uint256[],uint256,uint256)",
        ),
        "quoteRecovery(uint256)": (
            "(uint256,uint256,uint256,uint256,uint256,address[],uint256[],uint256[],uint256[])",
        ),
        "loan(uint256)": ("(uint256,address,uint256,uint40,address[],uint256[],uint256[],uint256)",),
        "walletCredit(uint256,address)": (
            "(uint256,uint256,uint256,uint256,address[],uint256[],uint256[],uint256[],uint256[],uint256[],uint256[])",
        ),
        "requiredCreditLock(uint256,address)": ("uint256",),
        "quoteExtension(uint256)": ("address[]", "uint256[]"),
        "outstandingPrincipal(uint256,address)": ("uint256",),
        "recoveryGracePeriod()": ("uint256",),
    },
    "BasketCreditConversionFacet": {
        f"borrowToQuote(bytes32,{SELECTIVE_DRAW},{CONVERSION_REQUEST})": ("uint256", "uint256"),
    },
    "BasketCreditPaymentFacet": {
        f"repayWithQuote(bytes32,uint256,bytes,{CONVERSION_REQUEST})": ("uint256",),
        f"extendWithQuote(bytes32,uint256,{CONVERSION_REQUEST})": ("uint256",),
    },
    "StaticsBasketConversionZap": {
        f"sellPrincipal((bytes32,uint256,address,uint256[],uint256[]),{CONVERSION_REQUEST})": ("uint256",),
        f"buyCredit((bytes32,uint256,address,uint256[],uint256,bool),{CONVERSION_REQUEST})": ("uint256",),
    },
}

QUOTE_CREDIT_ARTIFACTS = ("QuoteCreditFlowFV", *QUOTE_CREDIT_ABI, "PoolManager")

QUOTE_CREDIT_FLOWS = {
    "test/liquidity/QuoteCreditFlowFV.t.sol:QuoteCreditFlowFV": cases("""
        test_BorrowToQuoteMatchesDirectAndRollsBackLateLimit
        test_ThirdPartyQuoteRepayMatchesDirectAndChargesExactCost
        test_PartialQuoteRepayMatchesDirectAndSkipsUnselectedLeg
        test_QuoteExtensionMatchesDirectAtMaturityAndKeepsCollateral
        test_ImpairedQuoteRepayAndRetiredMarketDirectRepay
        test_CreditRevenueGovernanceAndRecovery
    """),
}

QUOTE_CREDIT_TRANSITIONS = {
    "check_QuoteCreditRoundTrip(bool)": cases("test_SmallRoundTrip test_LargeRoundTrip"),
    "check_QuoteCreditExtension(bool)": cases("test_ExtensionWithFee test_ExtensionWithoutFee"),
    "check_QuoteCreditRepayment(bool)": cases(
        "test_HealthyRepaymentPreservesSibling test_ImpairedRepaymentPreservesSibling"
    ),
}
QUOTE_CREDIT_SYMBOLIC = {"QuoteCreditFV": dict.fromkeys(QUOTE_CREDIT_TRANSITIONS, 2)}
QUOTE_CREDIT_WITNESSES = {
    ".tooling/proof/QuoteCreditFV.t.sol:QuoteCreditFV": set().union(*QUOTE_CREDIT_TRANSITIONS.values()),
}


PRODUCTION_FLOWS = {
    "test/liquidity/ComposedCustodyFlowFV.t.sol:ComposedCustodyFlowFV": cases("""
        test_ThreeBasketCreditSettlementAndRestart test_ImpairedBasketPreservesHealthySiblings
    """),
}

PRODUCTION_TRANSITIONS = {
    "ProductionAccountingFV": {
        "check_SymbolicClaimConservation(uint16,uint16)": cases("""
            testReachabilitySymbolicClaimMinimum testReachabilitySymbolicClaimMaximum
            testReachabilitySymbolicClaimDust testReachabilitySymbolicClaimCarry testReachabilitySymbolicClaimPartitions
        """),
        "check_SymbolicClaimFrame(uint16,uint16)": cases("""
            testReachabilitySymbolicClaimMinimum testReachabilitySymbolicClaimMaximum
            testReachabilitySymbolicClaimDust testReachabilitySymbolicClaimCarry testReachabilitySymbolicClaimPartitions
        """),
        "check_SymbolicDenominatorChange(uint16,uint16)": cases("""
            testReachabilitySymbolicDenominatorMinimum testReachabilitySymbolicDenominatorMaximum
            testReachabilitySymbolicDenominatorExactSplit testReachabilitySymbolicDenominatorMixedRemainders
        """),
        "check_IndexCapacityFrontier(uint16)": cases("""
            testReachabilityIndexCapacityMinimum testReachabilityIndexCapacityMaximum
        """),
        "check_IndexedAmountCapacityFrontier(uint16)": cases("""
            testReachabilityIndexedAmountCapacityMinimum testReachabilityIndexedAmountCapacityMaximum
        """),
        "check_IndexCapacityCommit(uint16)": cases("""
            testReachabilityIndexCapacityMinimum testReachabilityIndexCapacityMaximum
        """),
        "check_IndexedAmountCapacityCommit(uint16)": cases("""
            testReachabilityIndexedAmountCapacityMinimum testReachabilityIndexedAmountCapacityMaximum
        """),
    },
    "RouterSettlementFV": {
        "check_RouterSalePreservesOpening(uint256,uint256,uint256)": cases("test_WitnessRouterSalePreservesOpening"),
        "check_ExternalSaleAddsInbound(uint256,uint256,uint256)": cases("test_WitnessExternalSaleAddsInbound"),
        "check_BuyAddsOutbound(uint256,uint256,uint256)": cases("test_WitnessBuyAddsOutbound"),
        "check_LateBoundRollbackAndRetry(uint256,uint256,uint256)": cases("test_WitnessLateBoundRollbackAndRetry"),
    },
}

PRODUCTION_WITNESSES = {
    f".tooling/proof/{contract}.t.sol:{contract}": set().union(*checks.values())
    for contract, checks in PRODUCTION_TRANSITIONS.items()
}
PRODUCTION_WITNESSES[".tooling/proof/RouterSettlementFV.t.sol:RouterSettlementFV"] |= cases("""
    test_ClosedMarketRejectsWithoutChangingOpening test_UnrelatedCallerCannotEnterHook
""")

ACCOUNTING_MIN_PATHS = {
    "check_SymbolicClaimConservation(uint16,uint16)": 1,
    "check_SymbolicClaimFrame(uint16,uint16)": 1,
    "check_SymbolicDenominatorChange(uint16,uint16)": 1,
}

PRODUCTION_SYMBOLIC = {
    "ProductionAccountingFV": dict(ACCOUNTING_MIN_PATHS),
    "RouterSettlementFV": {
        "check_RouterSalePreservesOpening(uint256,uint256,uint256)": 2,
        "check_ExternalSaleAddsInbound(uint256,uint256,uint256)": 2,
        "check_BuyAddsOutbound(uint256,uint256,uint256)": 2,
        "check_LateBoundRollbackAndRetry(uint256,uint256,uint256)": 2,
    },
}


def check_accounting_path_policy():
    # Accounting branch-pruning totals vary with solver scheduling. The named
    # properties, complete execution and independent witness census stay required.
    expected = {
        "check_SymbolicClaimConservation(uint16,uint16)": 1,
        "check_SymbolicClaimFrame(uint16,uint16)": 1,
        "check_SymbolicDenominatorChange(uint16,uint16)": 1,
    }
    for actual in (ACCOUNTING_MIN_PATHS, PRODUCTION_SYMBOLIC.get("ProductionAccountingFV"),
                   SYMBOLIC.get("ProductionAccountingFV")):
        require(isinstance(actual, dict) and actual == expected
                and all(type(value) is int for value in actual.values()), "Required accounting path policy")
    return expected


CAPACITY_CHECKS = {
    "check_IndexCapacityFrontier(uint16)": "IndexCapacityMatrixFV",
    "check_IndexCapacityCommit(uint16)": "IndexCapacityMatrixFV",
    "check_IndexedAmountCapacityFrontier(uint16)": "IndexedAmountCapacityMatrixFV",
    "check_IndexedAmountCapacityCommit(uint16)": "IndexedAmountCapacityMatrixFV",
}
CAPACITY_MATRIX = {
    f".tooling/proof/CapacityMatrixFV.t.sol:{contract}": set(matrix_sections(contract))
    for contract in ("IndexCapacityMatrixFV", "IndexedAmountCapacityMatrixFV")
}

FUNDING_ARITHMETIC_WITNESSES = {
    ".tooling/proof/FundingArithmeticFV.t.sol:FundingArithmeticFV": cases("""
        test_ResidueZeroMinimum test_ResidueZeroMaximum test_ResidueOneMinimum
        test_ResidueOneMaximum test_ResidueTwoMinimum test_ResidueTwoMaximum
    """),
}
FUNDING_ARITHMETIC_MATRIX = {
    ".tooling/proof/FundingArithmeticMatrixFV.t.sol:FundingArithmeticMatrixFV":
        set(matrix_sections("FundingArithmeticMatrixFV")),
}
FUNDING_ARITHMETIC_COUNTS = {
    "funding arithmetic histories": 3072,
    "mixed payout histories": 12288,
}
FUNDING_ARITHMETIC_ARTIFACTS = {
    "FundingArithmeticFacts": "FundingArithmeticFacts.sol",
    "FundingArithmeticFV": "FundingArithmeticFV.t.sol",
    "FundingArithmeticMatrixFV": "FundingArithmeticMatrixFV.t.sol",
    "ProductionAccountingFV": "ProductionAccountingFV.t.sol",
}
FUNDING_ARITHMETIC_CONSUMERS = {
    "halmos|ProductionAccountingFV|check_SymbolicClaimConservation(uint16,uint16)",
    "halmos|ProductionAccountingFV|check_SymbolicClaimFrame(uint16,uint16)",
    "halmos|ProductionAccountingFV|check_SymbolicDenominatorChange(uint16,uint16)",
}


def funding_arithmetic_references():
    return sorted(
        f"foundry|{group}|{suite}|{name}"
        for group, inventory in (("fundingArithmeticWitnesses", FUNDING_ARITHMETIC_WITNESSES),
                                 ("fundingArithmeticMatrix", FUNDING_ARITHMETIC_MATRIX))
        for suite, names in inventory.items() for name in names
    )


def funding_arithmetic_sources(base=None):
    base = KIT if base is None else base
    return {"proof/" + source: digest((base / "proof" / source).read_bytes())
            for source in FUNDING_ARITHMETIC_ARTIFACTS.values()}


def funding_arithmetic_evidence(bytecodes, coverage, sources=None):
    keys = {name + "." + kind for name in FUNDING_ARITHMETIC_ARTIFACTS
            for kind in ("bytecode", "deployedBytecode")}
    require(isinstance(bytecodes, dict) and keys <= set(bytecodes)
            and all(isinstance(bytecodes[key], str) and re.fullmatch(r"[0-9a-f]{64}", bytecodes[key])
                    for key in keys), "Missing funding arithmetic bytecodes")
    expected_coverage = {f"test_quotient{i}()": {
        "mask": f"0x{15 << (4 * i):064x}", "funding arithmetic histories": 3072,
        "mixed payout histories": 12288} for i in range(64)}
    require(isinstance(coverage, dict) and all(isinstance(row, dict)
            and type(row.get("funding arithmetic histories")) is int
            and type(row.get("mixed payout histories")) is int for row in coverage.values())
            and coverage == expected_coverage, "Incomplete funding arithmetic execution")
    return dict(kind="finite exhaustive EVM execution", status="passed",
                quotientMin=0, quotientMax=65535, residues=[0, 1, 2], amountMin=0, amountMax=196607,
                histories=196608, historiesPerSection=3072,
                mixedWholeMin=0, mixedWholeMax=65535, mixedThirdResidues=[0, 1, 2],
                mixedQuarterResidues=[0, 1, 2, 3], mixedHistories=786432, mixedHistoriesPerSection=12288,
                suite=".tooling/proof/FundingArithmeticMatrixFV.t.sol:FundingArithmeticMatrixFV",
                sectionCoverage=coverage, sourceBindings=funding_arithmetic_sources() if sources is None else sources,
                artifactBindings={key: bytecodes[key] for key in sorted(keys)},
                consumers=sorted(FUNDING_ARITHMETIC_CONSUMERS), dependencies=funding_arithmetic_references())


def capacity_evidence():
    return {
        check: dict(kind="finite exhaustive production execution", originalQuery="uncredited",
                    headroomMin=0, headroomMax=65535, histories=65536,
                    suite=f".tooling/proof/CapacityMatrixFV.t.sol:{contract}")
        for check, contract in CAPACITY_CHECKS.items()
    }


def production_checks(contract):
    return set(PRODUCTION_SYMBOLIC[contract]) | (set(CAPACITY_CHECKS) if contract == "ProductionAccountingFV" else set())


PRODUCTION_REQUIRED_WITNESSES = {
    ".tooling/proof/ProductionAccountingFV.t.sol:ProductionAccountingFV": cases("""
        testReachabilitySymbolicClaimMinimum testReachabilitySymbolicClaimMaximum
        testReachabilitySymbolicClaimDust testReachabilitySymbolicClaimCarry testReachabilitySymbolicClaimPartitions
        testReachabilitySymbolicDenominatorMinimum testReachabilitySymbolicDenominatorMaximum
        testReachabilitySymbolicDenominatorExactSplit testReachabilitySymbolicDenominatorMixedRemainders
        testReachabilityIndexCapacityMinimum testReachabilityIndexCapacityMaximum
        testReachabilityIndexedAmountCapacityMinimum testReachabilityIndexedAmountCapacityMaximum
    """),
    ".tooling/proof/RouterSettlementFV.t.sol:RouterSettlementFV": cases("""
        test_WitnessRouterSalePreservesOpening test_WitnessExternalSaleAddsInbound
        test_WitnessBuyAddsOutbound test_WitnessLateBoundRollbackAndRetry
        test_ClosedMarketRejectsWithoutChangingOpening test_UnrelatedCallerCannotEnterHook
    """),
}


SYMBOLIC = {
    "MathFV": {"check_age(uint16)": 2, "check_hourCeiling(uint32)": 1, "check_rayCarry(uint128,uint16)": 2},
    "WalletFV": {
        "check_topup(bool)": 2, "check_restart(bool)": 2, "check_sellBuy(bool)": 2,
        "check_exclusions()": 1, "check_capacity(bool)": 2, "check_ring()": 1, "check_maxBook()": 1,
    },
    "CreditFV": {
        "check_WarmupBorrowAndRepay(bool)": 2, "check_RecoveryAndSiblingRepaymentPreserveOwedRewards(bool)": 2,
    },
    "CustodyFV": dict.fromkeys(
        (f"edge_{name}(bool)" for name in (
            "afterRedemption", "paysWalletAfterExitAndIsolatesSharedAsset", "optOutRejectsSingleAndSkipsDuplicateBatch",
            "duplicateBatchPaysOnlyOnce", "basketTokenFundingAndPayout", "primaryFeeWalletSplit",
            "primaryFeeTreasuryFallback", "v4FeeReceiptWalletSplit", "v4FeeReceiptTreasuryFallback",
        )), 2,
    ),
    "ZapFV": {"check_zap(bool)": 2, "check_limitRollback(bool)": 2},
    "CollectionFV": {"check_collection(bool,bool)": 4},
    "ActualManagerFV": {"check_collection(bool,bool)": 4},
    "PackedFV": {
        "check_oneBytePayload(uint8,uint8)": 1, "check_twoByteCanonical(uint8,uint8,uint8)": 2,
        "check_wideRoundTrip(uint256)": 1, "check_badLength(uint8)": 1,
    },
    "PackedSettlementFV": {
        "check_PackedMint(bool)": 2, "check_PackedRedemption(bool)": 2, "check_PackedExtension(bool)": 2,
    },
    "PresetResolutionFV": {"check_DirectionalPresetPreservesIndependentLimits(bool,uint8)": 2},
    "MaskFV": {"check_selected(uint32)": 7, "check_invalid(uint32)": 2},
    "CreditBackingFV": {name: len(witnesses) for name, witnesses in CREDIT_TRANSITIONS.items()},
    "SelectiveCreditMathFV": {name: len(witnesses) for name, witnesses in SELECTIVE_MATH_TRANSITIONS.items()},
    **REWARD_SYMBOLIC,
    **SETTLEMENT_SYMBOLIC,
    **QUOTE_CREDIT_SYMBOLIC,
    **CREDIT_REVENUE_SYMBOLIC,
    **PRODUCTION_SYMBOLIC,
}

CAPACITY_DIAGNOSTICS = {"ProductionAccountingFV": dict.fromkeys(CAPACITY_CHECKS, 1)}

DIAGNOSTIC_SYMBOLIC = {
    "math": {"MathFV": {
        "check_backingRoundTrip(uint64,uint64)", "check_feeRemainder(uint64)", "check_splitFunding(uint96,uint96,uint16)",
    }},
    "custody": {"CustodyFV": {
        "check_paysWalletAfterExitAndIsolatesSharedAsset(uint256,uint256)",
        "check_optOutRejectsSingleAndSkipsDuplicateBatch(uint256)",
        "check_duplicateBatchPaysOnlyOnce(uint256)",
        "check_basketTokenFundingAndPayout(uint256)",
        "check_primaryFeeWalletSplit(uint256)",
        "check_primaryFeeTreasuryFallback(uint256)",
        "check_v4FeeReceiptWalletSplit(uint256)",
        "check_v4FeeReceiptTreasuryFallback(uint256)",
    }},
}



# Independent obligations for every retained optional query. The JSON specification
# supplies the property, domain, premises and limitations without changing this inventory.
CLAIM_DECOMPOSITION = (
    "certora|atomic|exactSingle", "certora|atomic|afterClaim", "certora|atomic|nonInterference",
    "certora|view|clearedView", "certora|ledger|claimOnce",
)
SHARED_ASSET_MATRIX = tuple(
    f"foundry|matrix|.tooling/proof/MatrixFV.t.sol:MatrixFV|test_pair{index}()" for index in range(64)
)
DIAGNOSTIC_REQUIREMENTS = {
    "cvl|claim|claimOnce": ("composed", CLAIM_DECOMPOSITION),
    "cvl|partitions|claimZero": ("composed", CLAIM_DECOMPOSITION + ("certora|claimwitnesses|witnessZero",)),
    "cvl|partitions|claimCurrent": ("composed", CLAIM_DECOMPOSITION + ("certora|claimwitnesses|witnessCurrent",)),
    "cvl|partitions|claimAccrual": ("composed", CLAIM_DECOMPOSITION + ("certora|claimwitnesses|witnessAccrual",)),
    "halmos|MathFV|check_backingRoundTrip(uint64,uint64)": ("subsumed", (
        "certora|terms|backingInverse",
    )),
    "halmos|MathFV|check_feeRemainder(uint64)": ("subsumed", (
        "certora|terms|allocation",
    )),
    "halmos|MathFV|check_splitFunding(uint96,uint96,uint16)": ("subsumed", (
        "certora|terms|twoDeposits",
        "certora|terms|euclideanCarry",
    )),
    "halmos|CustodyFV|check_paysWalletAfterExitAndIsolatesSharedAsset(uint256,uint256)": ("enumerated", (
        "halmos|CustodyFV|edge_paysWalletAfterExitAndIsolatesSharedAsset(bool)",
        "model|isolation|isolationClaimFirst",
    ) + SHARED_ASSET_MATRIX),
    "halmos|CustodyFV|check_optOutRejectsSingleAndSkipsDuplicateBatch(uint256)": ("enumerated", (
        "halmos|CustodyFV|edge_optOutRejectsSingleAndSkipsDuplicateBatch(bool)",
        "model|claims|claimBatchOptOutKeepsCredit",
        "foundry|witness|.tooling/proof/CustodyFV.t.sol:CustodyFV|test_sweep_optOutRejectsSingleAndSkipsDuplicateBatch()",
    )),
    "halmos|CustodyFV|check_duplicateBatchPaysOnlyOnce(uint256)": ("enumerated", (
        "halmos|CustodyFV|edge_duplicateBatchPaysOnlyOnce(bool)",
        "model|claims|claimBatchVisitPreservesBeneficiaryFrame",
        "foundry|witness|.tooling/proof/CustodyFV.t.sol:CustodyFV|test_sweep_duplicateBatchPaysOnlyOnce()",
    )),
    "halmos|CustodyFV|check_basketTokenFundingAndPayout(uint256)": ("enumerated", (
        "halmos|CustodyFV|edge_basketTokenFundingAndPayout(bool)",
        "model|claims|claimRepeatAfterShareReceipt",
        "foundry|witness|.tooling/proof/CustodyFV.t.sol:CustodyFV|test_sweep_basketTokenFundingAndPayout()",
    )),
    "halmos|CustodyFV|check_primaryFeeWalletSplit(uint256)": ("enumerated", (
        "halmos|CustodyFV|edge_primaryFeeWalletSplit(bool)",
        "model|history|feeConservation",
        "foundry|witness|.tooling/proof/CustodyFV.t.sol:CustodyFV|test_sweep_primaryFeeWalletSplit()",
    )),
    "halmos|CustodyFV|check_primaryFeeTreasuryFallback(uint256)": ("enumerated", (
        "halmos|CustodyFV|edge_primaryFeeTreasuryFallback(bool)",
        "model|history|feeConservation",
        "foundry|witness|.tooling/proof/CustodyFV.t.sol:CustodyFV|test_sweep_primaryFeeTreasuryFallback()",
    )),
    "halmos|CustodyFV|check_v4FeeReceiptWalletSplit(uint256)": ("enumerated", (
        "halmos|CustodyFV|edge_v4FeeReceiptWalletSplit(bool)",
        "model|history|receiptAfterRecheck",
        "foundry|witness|.tooling/proof/CustodyFV.t.sol:CustodyFV|test_sweep_v4FeeReceiptWalletSplit()",
    )),
    "halmos|CustodyFV|check_v4FeeReceiptTreasuryFallback(uint256)": ("enumerated", (
        "halmos|CustodyFV|edge_v4FeeReceiptTreasuryFallback(bool)",
        "model|history|receiptAfterRecheck",
        "foundry|witness|.tooling/proof/CustodyFV.t.sol:CustodyFV|test_sweep_v4FeeReceiptTreasuryFallback()",
    )),
}

SWEEP_DOMAINS = {
    "test_sweep_optOutRejectsSingleAndSkipsDuplicateBatch()": (1 << 256) - 1,
    "test_sweep_duplicateBatchPaysOnlyOnce()": (1 << 256) - 1,
    "test_sweep_basketTokenFundingAndPayout()": (1 << 256) - 1,
    "test_sweep_primaryFeeWalletSplit()": (1 << 256) - 2,
    "test_sweep_primaryFeeTreasuryFallback()": (1 << 256) - 2,
    "test_sweep_v4FeeReceiptWalletSplit()": (1 << 256) - 1,
    "test_sweep_v4FeeReceiptTreasuryFallback()": (1 << 256) - 1,
}



def check_diagnostic_sweeps(log):
    suite = ".tooling/proof/CustodyFV.t.sol:CustodyFV"
    headers = re.split(r"^Ran \d+ tests? for ([^\n]+)$", log, flags=re.M)
    blocks = dict(zip(headers[1::2], headers[2::2]))
    require(suite in blocks, "Missing diagnostic sweep suite")
    parts = re.split(r"^\[PASS\] (\w+\([^)]*\))[^\n]*$", blocks[suite], flags=re.M)
    cases = dict(zip(parts[1::2], parts[2::2]))
    measured = {}
    for name, expected in SWEEP_DOMAINS.items():
        require(name in cases, (name, "Missing diagnostic sweep"))
        masks = re.findall(r"^  diagnostic sweep coverage: (0x[0-9a-fA-F]{64})$", cases[name], re.M)
        require(len(masks) == 1 and int(masks[0], 16) == expected, (name, "Diagnostic sweep domain"))
        require(cases[name].count("diagnostic sweep coverage:") == 1, (name, "Malformed diagnostic sweep"))
        measured[name] = masks[0].lower()
    require(sum(block.count("diagnostic sweep coverage:") for block in blocks.values()) == len(SWEEP_DOMAINS),
            "Unexpected diagnostic sweep coverage")
    return measured


def diagnostic_identities():
    return ({f"cvl|{label}|{name}" for label in EXTRA for name in CVL_WITNESSES[label]}
            | {f"halmos|{contract}|{name}" for contracts in DIAGNOSTIC_SYMBOLIC.values()
               for contract, names in contracts.items() for name in names})


def require_passed_evidence(results, reference, identity):
    parts = reference.split("|")
    require(len(parts) >= 3, (identity, "Malformed evidence reference", reference))
    family, group, name = parts[:3]
    if family == "certora":
        actual = results.get("certora", {}).get(group, [])
        require(name in CVL_WITNESSES[group] and actual.count(name) == 1,
                (identity, "Missing verified CVL evidence", reference))
    elif family == "model":
        actual = [rule for rule in results.get("model", {}).get(group, []) if rule.get("rule") == name]
        require(name in MODEL_RULES[group] and actual == [dict(rule=name, reach="sat", negated="unsat")],
                (identity, "Missing model evidence", reference))
    elif family == "halmos":
        actual = results.get("evm", {}).get("halmos", {}).get(group, [])
        require(name in SYMBOLIC[group] and actual.count(name) == 1,
                (identity, "Missing symbolic evidence", reference))
    else:
        require(family == "foundry" and len(parts) == 4, (identity, "Unknown evidence", reference))
        suite, name = parts[2:]
        actual = results.get("evm", {}).get("foundryInventories", {}).get(group, {}).get(suite, [])
        require(actual.count(name) == 1, (identity, "Missing executable evidence", reference))


def foundry_witness_evidence(evm_results, group, expected, label):
    observed = evm_results.get("foundryInventories", {}).get(group, {})
    check_inventory(list(observed), expected, label)
    references = []
    for suite, names in expected.items():
        check_inventory(observed[suite], names, suite)
        references.extend(f"foundry|{group}|{suite}|{name}" for name in sorted(names))
    return references


def require_artifact_digests(bindings, identity):
    for key, value in bindings.items():
        require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value), (identity, key))


def check_quote_credit_refinement(results):
    identity = "quoteCredit"
    evidence = []
    model_rules = results.get("model", {}).get("quote_credit", [])
    check_inventory([rule["rule"] for rule in model_rules], MODEL_RULES["quote_credit"], "Quote credit model")
    for name in sorted(MODEL_RULES["quote_credit"]):
        evidence.append(f"model|quote_credit|{name}")

    evm_results = results.get("evm", {})
    checks = evm_results.get("halmos", {}).get("QuoteCreditFV", [])
    expected_checks = {
        "check_QuoteCreditRoundTrip(bool)",
        "check_QuoteCreditExtension(bool)",
        "check_QuoteCreditRepayment(bool)",
    }
    check_inventory(checks, expected_checks, "Quote credit symbolic checks")
    check_inventory(list(QUOTE_CREDIT_TRANSITIONS), expected_checks, "Quote credit witness transitions")
    require(QUOTE_CREDIT_SYMBOLIC == {"QuoteCreditFV": dict.fromkeys(expected_checks, 2)},
            "Quote credit Boolean coverage")
    for name in sorted(expected_checks):
        evidence.append(f"halmos|QuoteCreditFV|{name}")

    expected_inventories = {
        "quoteCreditFlows": {
            "test/liquidity/QuoteCreditFlowFV.t.sol:QuoteCreditFlowFV": cases("""
                test_BorrowToQuoteMatchesDirectAndRollsBackLateLimit
                test_ThirdPartyQuoteRepayMatchesDirectAndChargesExactCost
                test_PartialQuoteRepayMatchesDirectAndSkipsUnselectedLeg
                test_QuoteExtensionMatchesDirectAtMaturityAndKeepsCollateral
                test_ImpairedQuoteRepayAndRetiredMarketDirectRepay
                test_CreditRevenueGovernanceAndRecovery
            """),
        },
        "quoteCreditWitnesses": {
            ".tooling/proof/QuoteCreditFV.t.sol:QuoteCreditFV": cases("""
                test_SmallRoundTrip test_LargeRoundTrip
                test_ExtensionWithFee test_ExtensionWithoutFee
                test_HealthyRepaymentPreservesSibling test_ImpairedRepaymentPreservesSibling
            """),
        },
    }
    for group, expected in expected_inventories.items():
        evidence.extend(foundry_witness_evidence(evm_results, group, expected, "Quote credit executable suites"))
    witnesses = [name for names in QUOTE_CREDIT_TRANSITIONS.values() for name in names]
    check_inventory(witnesses, next(iter(expected_inventories["quoteCreditWitnesses"].values())),
                    "Quote credit paired witnesses")
    require(all(len(names) == 2 for names in QUOTE_CREDIT_TRANSITIONS.values()), "Quote credit endpoint pairs")

    artifacts = evm_results.get("quoteCreditFlowBytecodes", {})
    expected_artifacts = {
        f"{name}.{kind}" for name in QUOTE_CREDIT_ARTIFACTS for kind in ("bytecode", "deployedBytecode")
    } | {f"{name}.abi" for name in QUOTE_CREDIT_ABI}
    check_inventory(list(artifacts), expected_artifacts, "Quote credit flow artifacts")
    bounded = evm_results.get("bytecodes", {})
    bounded_artifacts = {
        f"{name}.{kind}" for name in ("QuoteCreditFV", "QuoteCreditHostFV")
        for kind in ("bytecode", "deployedBytecode")
    }
    require_artifact_digests({**artifacts, **{key: bounded.get(key) for key in bounded_artifacts}}, identity)
    for reference in evidence:
        require_passed_evidence(results, reference, identity)
    return dict(
        evidence=evidence,
        status="passed within documented bounds",
        flowArtifacts=artifacts,
        boundedArtifacts={key: bounded[key] for key in sorted(bounded_artifacts)},
    )


def check_credit_revenue_refinement(results):
    identity = "basketCreditRevenue"
    required_rules = {
        "creditRevenueBothEligible", "creditRevenueOnlyHolders", "creditRevenueOnlyStakers",
        "creditRevenueNeitherEligible", "creditRevenueOriginationFrame", "creditRevenueExtensionFrame",
        "creditRevenueRecoveryFrame", "creditRevenueBasisPointProducts",
        "creditRevenueHealthyRepaymentFrame", "creditRevenueImpairedRepaymentFrame",
        "creditRevenueLowWordProductBound", "creditRevenueLowWordMulmod", "creditRevenueFloorSumFitsGross",
    }
    check_inventory([rule["rule"] for rule in results.get("model", {}).get("credit_revenue", [])],
                    required_rules, "Credit revenue model")
    evidence = [f"model|credit_revenue|{rule}" for rule in sorted(required_rules)]
    expected_checks = {
        "check_CreditRevenueSplit(uint16,uint16,uint16,bool,bool)": 4,
        "check_DefaultCreditRevenueSplit(uint64,bool,bool)": 4,
    }
    evm_results = results.get("evm", {})
    check_inventory(evm_results.get("halmos", {}).get("CreditRevenueFV", []), expected_checks, identity)
    require(CREDIT_REVENUE_SYMBOLIC == {"CreditRevenueFV": expected_checks}, "Credit revenue eligibility paths")
    evidence.extend(f"halmos|CreditRevenueFV|{name}" for name in sorted(expected_checks))
    fuzz = "testFuzz_FullWidthCreditRevenue(uint256,uint16,uint16,bool,bool)"
    fuzz_runs = evm_results.get("creditRevenueFuzz", {})
    require(isinstance(fuzz_runs, dict) and fuzz_runs == {fuzz: 1024} and type(fuzz_runs[fuzz]) is int,
            "Missing full-width credit revenue fuzz campaign")

    witnesses = {
        ".tooling/proof/CreditRevenueFV.t.sol:CreditRevenueFV": cases("""
            test_BothEligibleWithDust test_OnlyHolderEligible test_OnlyStakerEligible test_NeitherEligible
            test_FullWidthAmount
        """) | {fuzz},
    }
    evidence.extend(foundry_witness_evidence(
        evm_results, "creditRevenueWitnesses", witnesses, "Credit revenue witness suites"))
    for group, suite, names in (
        ("creditFlows", "CreditBackingFlowFV", cases("""
            test_RepayThenRecoverWithHealthyRedemption test_RecoverThenRepayWithImpairedRedemption
        """)),
        ("productionFlows", "ComposedCustodyFlowFV", cases("""
            test_ThreeBasketCreditSettlementAndRestart test_ImpairedBasketPreservesHealthySiblings
        """)),
        ("quoteCreditFlows", "QuoteCreditFlowFV", cases("""
            test_CreditRevenueGovernanceAndRecovery test_BorrowToQuoteMatchesDirectAndRollsBackLateLimit
            test_QuoteExtensionMatchesDirectAtMaturityAndKeepsCollateral
        """)),
    ):
        qualified = f"test/liquidity/{suite}.t.sol:{suite}"
        evidence.extend(f"foundry|{group}|{qualified}|{name}" for name in sorted(names))
    for reference in evidence:
        require_passed_evidence(results, reference, identity)
    bounded = evm_results.get("bytecodes", {})
    flows = evm_results.get("quoteCreditFlowBytecodes", {})
    bindings = {
        "CreditRevenueFV.bytecode": bounded.get("CreditRevenueFV.bytecode"),
        "CreditRevenueFV.deployedBytecode": bounded.get("CreditRevenueFV.deployedBytecode"),
        **{f"{name}.{kind}": flows.get(f"{name}.{kind}")
           for name in ("LendingFacet", "LendingRecoveryFacet", "BasketCreditConversionFacet", "BasketCreditPaymentFacet")
           for kind in ("abi", "deployedBytecode")},
    }
    require_artifact_digests(bindings, identity)
    return dict(evidence=evidence, status="passed within documented bounds", artifacts=bindings,
                fullWidthFuzzRuns=fuzz_runs[fuzz])


def check_diagnostic_dispositions(results, rows=None):
    """Bind every optional property disposition to evidence accepted in this full run.

    A disposition discharges the property in its stated domain. It never credits
    an unexecuted optional solver query. Partial replays cannot produce this record.
    """
    if rows is None:
        rows = json.loads((KIT / "diagnostic-dispositions.json").read_text())
    require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows), "Malformed dispositions")
    check_inventory([row.get("identity") for row in rows], DIAGNOSTIC_REQUIREMENTS, "Diagnostic dispositions")
    check_inventory(list(DIAGNOSTIC_REQUIREMENTS), diagnostic_identities(), "Retained diagnostics")
    accepted = []
    for row in rows:
        identity = row["identity"]
        require(set(row) == {"identity", "disposition", "source", "sourceSha256", "domain", "property",
                             "assumptions", "limitations", "evidence", "supportingSources"}, (identity, "Disposition fields"))
        mode, required = DIAGNOSTIC_REQUIREMENTS[identity]
        require(row["disposition"] == mode, (identity, "Unsupported disposition"))
        for field in ("domain", "property"):
            require(isinstance(row[field], str) and row[field].strip(), (identity, field))
        for field in ("assumptions", "limitations", "evidence"):
            require(isinstance(row[field], list) and row[field]
                    and all(isinstance(item, str) and item.strip() for item in row[field]), (identity, field))
        check_inventory(row["evidence"], required, (identity, "Required disposition evidence"))
        kind, group, _ = identity.split("|", 2)
        source = f"diagnostics/{group}.spec" if kind == "cvl" else f"proof/{group}.t.sol"
        require(row["source"] == source and row["sourceSha256"] == digest((KIT / source).read_bytes()),
                (identity, "Diagnostic source drift"))
        support = {f"cv/{reference.split('|')[1]}.spec" for reference in required
                   if reference.startswith("certora|")}
        if mode == "subsumed":
            support.add("cv/TermsFV.sol")
        if identity.endswith("uint256,uint256)"):
            support.add("proof/MatrixFV.t.sol")
        require(isinstance(row["supportingSources"], dict), (identity, "Supporting sources"))
        check_inventory(list(row["supportingSources"]), support, (identity, "Supporting sources"))
        for path in support:
            require(row["supportingSources"][path] == digest((KIT / path).read_bytes()),
                    (identity, "Supporting source drift", path))
        if mode == "composed":
            body = (KIT / "cv/atomic.spec").read_text().split("rule afterClaim", 1)[1].split("rule ", 1)[0]
            require("assertcurrentContract.wallets[w].pending==0;" in re.sub(r"\s+", "", body),
                    "Claim composition requires pending preservation before clearedView")
        for reference in required:
            require_passed_evidence(results, reference, identity)
        accepted.append(dict(row, originalQuery="uncredited"))
    sweeps = results.get("evm", {}).get("diagnosticSweeps", {})
    require(sweeps == {name: f"0x{mask:064x}" for name, mask in SWEEP_DOMAINS.items()},
            "Incomplete original custody domains")
    return accepted



# These links connect quantified model properties to production-code checks and
# concrete custody histories. Each method retains its own stated input domain.
REFINEMENT_MODELS = {
    "indexCapacity": (
        "model|accrual|accrualCapacityExact", "model|accrual|accrualCapacityAfterRollover",
        "model|accrual|accrualSaturationPreservesExitAndClaim"),
    "rewardsAndClaims": (
        "model|accrual|accrualReserveFund", "model|accrual|accrualReserveClose",
        "model|accrual|accrualLazyEqualsEagerCredit", "model|claims|claimUnselectedPositionFrame"),
    "backingAndCredit": (
        "model|credit|creditDrawCash", "model|credit|creditRepayCash", "model|credit|creditRecoveryCash",
        "model|credit|creditFrozenCash", "model|credit|backingUnlocked", "model|credit|backingExactBurn",
        "model|credit|creditRecoveryPreservesCoverage", "model|credit|creditRecoveryOrder",
        "model|credit|creditRepayRecoveryOrder", "model|credit|creditBurnAndLockHistory"),
    "custodyIsolation": (
        "model|isolation|isolationFundedTreasuryWithdrawal",
        "model|isolation|isolationRejectRewardsOverspend",
        "model|isolation|isolationTerminalRedemptionDustAndWithdrawal"),
    "routedSettlement": (
        "model|conversion|conversionRoutedSellPreservesOpeningBudget",
        "model|conversion|conversionExternalSellSettlementPermission",
        "model|conversion|conversionBuySettlementPermission"),
}


def refinement_references():
    references = {name: list(required) for name, required in REFINEMENT_MODELS.items()}
    for contract, checks in PRODUCTION_TRANSITIONS.items():
        suite = f".tooling/proof/{contract}.t.sol:{contract}"
        for check, witnesses in checks.items():
            if contract == "RouterSettlementFV":
                property_id = "routedSettlement"
            elif "Capacity" in check:
                property_id = "indexCapacity"
            else:
                property_id = "rewardsAndClaims"
            if check in CAPACITY_CHECKS:
                capacity_suite = f".tooling/proof/CapacityMatrixFV.t.sol:{CAPACITY_CHECKS[check]}"
                references[property_id].extend(
                    f"foundry|capacityMatrix|{capacity_suite}|{name}" for name in sorted(CAPACITY_MATRIX[capacity_suite]))
            else:
                references[property_id].append(f"halmos|{contract}|{check}")
            references[property_id].extend(f"foundry|productionWitnesses|{suite}|{name}"
                                           for name in sorted(witnesses))
    credit = references["backingAndCredit"]
    credit.extend(f"model|credit|{name}" for name in sorted(MODEL_RULES["credit"]) if f"model|credit|{name}" not in credit)
    for suite, names in CREDIT_FLOWS.items():
        credit.extend(f"foundry|creditFlows|{suite}|{name}" for name in sorted(names))
    for suite, names in CREDIT_WITNESSES.items():
        credit.extend(f"foundry|creditWitnesses|{suite}|{name}" for name in sorted(names))
    for contract in ("CreditBackingFV", "CreditFV", "SelectiveCreditMathFV"):
        credit.extend(f"halmos|{contract}|{name}" for name in sorted(SYMBOLIC[contract]))
    for suite, names in PRODUCTION_FLOWS.items():
        for property_id in ("backingAndCredit", "custodyIsolation"):
            references[property_id].extend(f"foundry|productionFlows|{suite}|{name}" for name in sorted(names))
    references["indexCapacity"].append(
        "foundry|rewardFlows|test/liquidity/AccrualFlowFV.t.sol:AccrualFlowFV|"
        "test_SaturationAfterPendingActivationPreservesClaimsAndExit()")
    references["rewardsAndClaims"].append(
        "foundry|rewardFlows|test/liquidity/AccrualFlowFV.t.sol:AccrualFlowFV|"
        "test_MovesWholeCarryToTreasuryOnDenominatorChanges()")
    references["rewardsAndClaims"].extend(funding_arithmetic_references())
    router_suite = ".tooling/proof/RouterSettlementFV.t.sol:RouterSettlementFV"
    for name in ("test_ClosedMarketRejectsWithoutChangingOpening()", "test_UnrelatedCallerCannotEnterHook()"):
        references["routedSettlement"].append(f"foundry|productionWitnesses|{router_suite}|{name}")
    for suite, names in SETTLEMENT_FLOWS.items():
        if suite.endswith(":ConversionCustodyFlowFV"):
            references["routedSettlement"].extend(f"foundry|settlementFlows|{suite}|{name}" for name in sorted(names))
    # One complete endpoint history witnesses both frontier prediction and
    # commitment. Keep that shared evidence once in the property-level union.
    return {name: list(dict.fromkeys(required)) for name, required in references.items()}


def check_funding_arithmetic_evidence(results):
    matrix_suite = ".tooling/proof/FundingArithmeticMatrixFV.t.sol:FundingArithmeticMatrixFV"
    witness_suite = ".tooling/proof/FundingArithmeticFV.t.sol:FundingArithmeticFV"
    expected_sections = {f"test_quotient{i}()" for i in range(64)}
    expected_witnesses = cases("""
        test_ResidueZeroMinimum test_ResidueZeroMaximum test_ResidueOneMinimum
        test_ResidueOneMaximum test_ResidueTwoMinimum test_ResidueTwoMaximum
    """)
    expected_artifacts = {
        "FundingArithmeticFacts": "FundingArithmeticFacts.sol",
        "FundingArithmeticFV": "FundingArithmeticFV.t.sol",
        "FundingArithmeticMatrixFV": "FundingArithmeticMatrixFV.t.sol",
        "ProductionAccountingFV": "ProductionAccountingFV.t.sol",
    }
    expected_consumers = {
        "halmos|ProductionAccountingFV|check_SymbolicClaimConservation(uint16,uint16)",
        "halmos|ProductionAccountingFV|check_SymbolicClaimFrame(uint16,uint16)",
        "halmos|ProductionAccountingFV|check_SymbolicDenominatorChange(uint16,uint16)",
    }
    require(MATRICES.get("FundingArithmeticMatrixFV") == ("test_quotient", 256, 4),
            "Complete funding arithmetic quotient domain")
    require(FUNDING_ARITHMETIC_COUNTS == {"funding arithmetic histories": 3072, "mixed payout histories": 12288}
            and all(type(value) is int for value in FUNDING_ARITHMETIC_COUNTS.values()),
            "Complete funding arithmetic section count")
    require(FUNDING_ARITHMETIC_MATRIX == {matrix_suite: expected_sections},
            "Required funding arithmetic sections")
    require(FUNDING_ARITHMETIC_WITNESSES == {witness_suite: expected_witnesses},
            "Required funding arithmetic endpoint witnesses")
    require(FUNDING_ARITHMETIC_ARTIFACTS == expected_artifacts,
            "Required funding arithmetic source and artifact bindings")
    require(FUNDING_ARITHMETIC_CONSUMERS == expected_consumers, "Required conditional funding consumers")
    record = results.get("evm", {}).get("fundingArithmeticEvidence")
    require(isinstance(record, dict), "Missing funding arithmetic evidence")
    require(all(type(record.get(key)) is int for key in (
        "quotientMin", "quotientMax", "amountMin", "amountMax", "histories", "historiesPerSection",
        "mixedWholeMin", "mixedWholeMax", "mixedHistories", "mixedHistoriesPerSection")),
        "Malformed funding arithmetic domain")
    require(all(isinstance(record.get(key), list) and all(type(value) is int for value in record[key])
                for key in ("residues", "mixedThirdResidues", "mixedQuarterResidues")), "Malformed funding residues")
    coverage = record.get("sectionCoverage")
    require(isinstance(coverage, dict) and all(isinstance(row, dict)
            and type(row.get("funding arithmetic histories")) is int
            and type(row.get("mixed payout histories")) is int for row in coverage.values()),
            "Malformed funding arithmetic counters")
    expected_coverage = {f"test_quotient{i}()": {
        "mask": f"0x{15 << (4 * i):064x}", "funding arithmetic histories": 3072,
        "mixed payout histories": 12288} for i in range(64)}
    bytecodes = results.get("evm", {}).get("bytecodes")
    keys = {name + "." + kind for name in expected_artifacts for kind in ("bytecode", "deployedBytecode")}
    require(isinstance(bytecodes, dict) and keys <= set(bytecodes)
            and all(isinstance(bytecodes[key], str) and re.fullmatch(r"[0-9a-f]{64}", bytecodes[key])
                    for key in keys), "Missing accepted funding bytecodes")
    dependencies = sorted(
        f"foundry|{group}|{suite}|{name}"
        for group, suite, names in (("fundingArithmeticMatrix", matrix_suite, expected_sections),
                                   ("fundingArithmeticWitnesses", witness_suite, expected_witnesses)) for name in names
    )
    # Pin the accepted schema independently of the record producer and configurable inventories.
    expected = dict(kind="finite exhaustive EVM execution", status="passed",
                    quotientMin=0, quotientMax=65535, residues=[0, 1, 2], amountMin=0, amountMax=196607,
                    histories=196608, historiesPerSection=3072,
                    mixedWholeMin=0, mixedWholeMax=65535, mixedThirdResidues=[0, 1, 2],
                    mixedQuarterResidues=[0, 1, 2, 3], mixedHistories=786432, mixedHistoriesPerSection=12288,
                    suite=matrix_suite,
                    sectionCoverage=expected_coverage,
                    sourceBindings={"proof/" + source: digest((KIT / "proof" / source).read_bytes())
                                    for source in expected_artifacts.values()},
                    artifactBindings={key: bytecodes[key] for key in sorted(keys)},
                    consumers=sorted(expected_consumers), dependencies=dependencies)
    require(record == expected, "Incomplete or stale funding arithmetic evidence")
    # Every consumer uses the same complete finite lemma; none can omit one of its sections.
    for reference in [*record["consumers"], *record["dependencies"]]:
        require_passed_evidence(results, reference, "funding arithmetic composition")
    return record["dependencies"]


def check_capacity_evidence(evm_results):
    expected_capacity = {
        "check_IndexCapacityFrontier(uint16)": "IndexCapacityMatrixFV",
        "check_IndexCapacityCommit(uint16)": "IndexCapacityMatrixFV",
        "check_IndexedAmountCapacityFrontier(uint16)": "IndexedAmountCapacityMatrixFV",
        "check_IndexedAmountCapacityCommit(uint16)": "IndexedAmountCapacityMatrixFV",
    }
    require(CAPACITY_CHECKS == expected_capacity, "Required exhaustive capacity obligations")
    expected_suites = {f".tooling/proof/CapacityMatrixFV.t.sol:{name}" for name in set(expected_capacity.values())}
    check_inventory(list(CAPACITY_MATRIX), expected_suites, "Required capacity matrix suites")
    for suite in expected_suites:
        contract = suite.rsplit(":", 1)[1]
        require(MATRICES[contract] == ("test_headroom", 256, 4), "Complete headroom domain")
        check_inventory(list(CAPACITY_MATRIX[suite]), {f"test_headroom{i}()" for i in range(64)},
                        suite + " exhaustive sections")
    capacity = evm_results.get("capacityEvidence")
    require(isinstance(capacity, dict), "Missing capacity dispositions")
    for row in capacity.values():
        require(isinstance(row, dict) and all(type(row.get(key)) is int
                for key in ("headroomMin", "headroomMax", "histories")), "Malformed capacity domain")
    # Pin the accepted domain independently of the producer and configurable inventory.
    expected_capacity_evidence = {
        check: dict(kind="finite exhaustive production execution", originalQuery="uncredited",
                    headroomMin=0, headroomMax=65535, histories=65536,
                    suite=f".tooling/proof/CapacityMatrixFV.t.sol:{contract}")
        for check, contract in expected_capacity.items()
    }
    require(capacity == expected_capacity_evidence, "Incomplete capacity dispositions")


def check_production_refinements(results):
    require(set(results) >= {"model", "certora", "evm", "diagnostics"}, "Incomplete full replay")
    check_accounting_path_policy()
    check_inventory([row.get("identity") for row in results["diagnostics"]],
                    DIAGNOSTIC_REQUIREMENTS, "Required earlier dispositions")
    properties = {"indexCapacity", "rewardsAndClaims", "backingAndCredit", "custodyIsolation", "routedSettlement"}
    check_inventory(list(REFINEMENT_MODELS), properties, "Required production model families")
    expected_symbolic = {
        "ProductionAccountingFV": {
            "check_SymbolicClaimConservation(uint16,uint16)",
            "check_SymbolicClaimFrame(uint16,uint16)",
            "check_SymbolicDenominatorChange(uint16,uint16)",
        },
        "RouterSettlementFV": {
            "check_RouterSalePreservesOpening(uint256,uint256,uint256)",
            "check_ExternalSaleAddsInbound(uint256,uint256,uint256)",
            "check_BuyAddsOutbound(uint256,uint256,uint256)",
            "check_LateBoundRollbackAndRetry(uint256,uint256,uint256)",
        },
    }
    check_inventory(list(PRODUCTION_SYMBOLIC), expected_symbolic, "Required production symbolic contracts")
    for contract, identities in expected_symbolic.items():
        check_inventory(list(PRODUCTION_SYMBOLIC[contract]), identities,
                        contract + " required symbolic identities")
    check_capacity_evidence(results["evm"])
    funding_references = check_funding_arithmetic_evidence(results)
    references = refinement_references()
    check_inventory(list(references), properties, "Production properties")
    require(set(funding_references) | FUNDING_ARITHMETIC_CONSUMERS <= set(references["rewardsAndClaims"]),
            "Missing conditional funding refinement dependencies")
    check_inventory(list(PRODUCTION_TRANSITIONS), PRODUCTION_SYMBOLIC, "Production transition contracts")
    check_inventory(list(PRODUCTION_WITNESSES), PRODUCTION_REQUIRED_WITNESSES, "Production witness suites")
    for suite, expected in PRODUCTION_REQUIRED_WITNESSES.items():
        check_inventory(list(PRODUCTION_WITNESSES[suite]), expected, suite + " endpoint witnesses")
    coverage = results["evm"].get("claimPartitionCoverage")
    require(isinstance(coverage, dict) and all(type(value) is int for value in coverage.values())
            and coverage == {"claim partition histories": 25, "claim partition coverage": 33554431},
            "Incomplete claim partition coverage")
    denominator_coverage = results["evm"].get("denominatorWrapperCoverage")
    require(isinstance(denominator_coverage, dict)
            and all(type(value) is int for value in denominator_coverage.values())
            and denominator_coverage == {"denominator wrapper histories": 4, "denominator wrapper coverage": 15},
            "Incomplete denominator wrapper coverage")
    required_flows = {"test/liquidity/ComposedCustodyFlowFV.t.sol:ComposedCustodyFlowFV": cases("""
        test_ThreeBasketCreditSettlementAndRestart test_ImpairedBasketPreservesHealthySiblings
    """)}
    check_inventory(list(PRODUCTION_FLOWS), required_flows, "Composed production suites")
    for suite, expected in required_flows.items():
        check_inventory(list(PRODUCTION_FLOWS[suite]), expected, suite + " composed histories")
    for contract, checks in PRODUCTION_TRANSITIONS.items():
        check_inventory(list(checks), production_checks(contract), contract + " production transitions")
        require(all(checks.values()), (contract, "Missing production witness"))
    expected_witnesses = {
        contract: {check: sorted(witnesses) for check, witnesses in checks.items()}
        for contract, checks in PRODUCTION_TRANSITIONS.items()
    }
    require(results["evm"].get("productionTransitionWitnesses") == expected_witnesses,
            "Incomplete production transition witnesses")
    accepted = {}
    for name, required in references.items():
        require(len(required) == len(set(required)), (name, "Duplicate refinement evidence"))
        for reference in required:
            require_passed_evidence(results, reference, name)
        accepted[name] = dict(evidence=required, status="passed within documented bounds")
    return accepted

def check_reward_transition_witnesses(transitions, expected):
    check_inventory(list(transitions), expected, "Reward transition contracts")
    for contract, checks in transitions.items():
        check_inventory(list(checks), expected[contract], contract)
        witnesses = [witness for names in checks.values() for witness in names]
        require(len(set(witnesses)) == len(witnesses), (contract, "Repeated concrete witness"))
        for signature, names in checks.items():
            require(len(names) == expected[contract][signature] > 0, (contract, signature, "Witness count"))


def check_symbolic(contract, data, expected, *, diagnostic=False):
    minimums = check_accounting_path_policy() if contract == "ProductionAccountingFV" else {}
    suite = f".tooling/proof/{contract}.t.sol:{contract}"
    require(isinstance(data, dict), contract)
    results = data.get("test_results")
    require(type(data.get("exitcode")) is int and data["exitcode"] == 0
            and isinstance(results, dict) and set(results) == {suite}, contract)
    tests = results[suite]
    require(isinstance(tests, list) and all(isinstance(test, dict) and isinstance(test.get("name"), str)
                                           for test in tests), (contract, "Malformed symbolic tests"))
    names = [test["name"] for test in tests]
    check_inventory(names, expected, contract)
    for test in tests:
        name = test["name"]
        paths = test.get("num_paths")
        require(isinstance(paths, list) and len(paths) == 3 and all(type(value) is int for value in paths),
                (name, "Malformed path counts"))
        total, successful, blocked = paths
        statuses = (test.get("exitcode"), test.get("num_models"), test.get("num_bounded_loops"), blocked)
        require(all(type(value) is int and value == 0 for value in statuses) and total >= successful > 0, name)
        if name in minimums:
            require(isinstance(expected, dict) and type(expected[name]) is int and expected[name] == minimums[name],
                    (name, "Required accounting path minimum"))
            require(successful >= minimums[name], (name, successful, minimums[name]))
        elif not diagnostic:
            require(successful == expected[name], (name, successful, expected[name]))
    return names



def run_symbolic_contract(directory, contract, expected, env, diagnostic=False):
    # Isolate the new composed checks so one contract cannot hide an expensive
    # property behind another. Every raw report is checked before aggregation.
    production = contract in PRODUCTION_SYMBOLIC
    accounting = contract == "ProductionAccountingFV"
    separate_reports = production or contract in CREDIT_REVENUE_SYMBOLIC
    groups = [{name: expected[name]} for name in sorted(expected)] if separate_reports else [expected]
    command = (shlex.join([sys.executable, "-B", str(KIT / "solver_portfolio.py")]) if accounting
               else "cvc5 --lang=smt2 --produce-models")
    solver = (["--solver-command", command] if production else ["--solver", "z3"])
    tests, log, part_paths = [], "", []
    for index, selected in enumerate(groups):
        names = (re.escape(signature.split("(", 1)[0]) for signature in sorted(selected))
        pattern = r"^(?:" + "|".join(names) + r")(?:\(|$)"
        label = f"{contract}-{index:02d}" if separate_reports else contract
        path = directory / (label + ".json")
        log = run(directory, label, ["halmos", "--root", directory, "--contract", contract, "--match-test", pattern,
                                   "--storage-layout", "solidity" if accounting else "generic",
                                   "--loop", "32", *solver,
                                   "--solver-threads", "2", "--solver-timeout-branching", "1ms" if accounting else "5s",
                                   "--solver-timeout-assertion", "300s" if accounting else "120s" if production else "30s",
                                   "--solver-max-memory", "2048", "--forge-build-out", "out",
                                   "--json-output", path], env, 3600 if accounting else 900 if production else 500)
        data = json.loads(path.read_text())
        check_symbolic(contract, data, selected, diagnostic=diagnostic)
        suite = f".tooling/proof/{contract}.t.sol:{contract}"
        tests.extend(data["test_results"][suite])
        part_paths.append(path.name)
    combined = dict(exitcode=0, test_results={f".tooling/proof/{contract}.t.sol:{contract}": tests})
    check_symbolic(contract, combined, expected, diagnostic=diagnostic)
    if separate_reports:
        combined["checkedReports"] = part_paths
        (directory / (contract + ".json")).write_text(json.dumps(combined, indent=2))
    return combined, log

def run_capacity_matrix(directory, tests, env):
    # Each section aggregates 1,024 independent histories. Its test budget is
    # separate from the gas limits of individual deployed protocol operations.
    log = run(directory, "capacity-matrix", tests + [
        "--match-contract", "^(IndexCapacityMatrixFV|IndexedAmountCapacityMatrixFV)$",
        "--match-test", r"^test_headroom[0-9]+(?:\(|$)", "--gas-limit", "4294967296",
    ], env)
    check_forge_inventory(log, CAPACITY_MATRIX)
    for contract in ("IndexCapacityMatrixFV", "IndexedAmountCapacityMatrixFV"):
        check_forge_sections(log, contract)
    return log


def run_funding_arithmetic_matrix(directory, tests, env):
    log = run(directory, "funding-arithmetic-matrix", tests + [
        "--match-contract", "^FundingArithmeticMatrixFV$",
        "--match-test", r"^test_quotient[0-9]+(?:\(|$)",
    ], env)
    check_forge_inventory(log, FUNDING_ARITHMETIC_MATRIX)
    coverage = check_forge_sections(log, "FundingArithmeticMatrixFV", FUNDING_ARITHMETIC_COUNTS)
    return log, coverage


def credit_revenue_witnesses(directory, tests, env):
    log, _ = forge_named(
        directory, "credit-revenue-witnesses", CREDIT_REVENUE_WITNESSES,
        tests + ["--fuzz-runs", "1024", "--fuzz-seed", "0x876abc"], env,
    )
    check_fuzz_runs(log, [CREDIT_REVENUE_FUZZ], 1024)
    return {CREDIT_REVENUE_FUZZ: 1024}


def quote_credit_evm(out, env, *, revenue=False):
    flow, default, forge = flow_environment(out, env)
    flow_artifacts = quote_credit_flows(flow, forge, default)
    inventories = quote_credit_inventories()
    if revenue:
        for group, suites in (("creditFlows", CREDIT_FLOWS), ("productionFlows", PRODUCTION_FLOWS)):
            forge_named(flow, group, suites, forge, default)
            inventories[group] = {suite: sorted(names) for suite, names in suites.items()}

    d = isolate(out, "symbolic")
    src = ".tooling/proof"
    shutil.copytree(KIT / "proof", d / src)
    env = dict(env, FOUNDRY_TEST=src, FOUNDRY_SRC=src, FOUNDRY_LIBS="[]", FOUNDRY_OUT="out",
               FOUNDRY_CACHE_PATH="cache")
    foundry_config(d, env)
    concrete = dict(env, FOUNDRY_CODE_SIZE_LIMIT="250000")
    tests = ["forge", "test", "--threads", "2", "-vv"]
    forge_named(d, "quote-credit-witnesses", QUOTE_CREDIT_WITNESSES, tests, concrete)
    selection = dict(QUOTE_CREDIT_SYMBOLIC)
    fuzz = {}
    if revenue:
        fuzz = credit_revenue_witnesses(d, tests, concrete)
        inventories["creditRevenueWitnesses"] = {
            suite: sorted(names) for suite, names in CREDIT_REVENUE_WITNESSES.items()
        }
        selection.update({contract: SYMBOLIC[contract]
                          for contract in ("CreditRevenueFV", "CreditFV", "CreditBackingFV", "SelectiveCreditMathFV", "PackedSettlementFV")})
        for group, suites in (
            ("creditWitnesses", CREDIT_WITNESSES),
            ("basicCreditWitnesses", {suite: names for suite, names in WALLET_WITNESSES.items()
                                      if suite.endswith(":CreditFV")}),
            ("packedCreditWitnesses", {suite: names for suite, names in COMPACT_WITNESSES.items()
                                       if suite.endswith(":PackedSettlementFV")}),
        ):
            forge_named(d, group, suites, tests, concrete)
            inventories[group] = {suite: sorted(names) for suite, names in suites.items()}

    rows, checks = {}, {}
    for contract, expected in selection.items():
        data, _ = run_symbolic_contract(d, contract, expected, env)
        checks[contract] = check_symbolic(contract, data, expected)
        artifact(d / "out", contract, rows)
    artifact(d / "out", "QuoteCreditHostFV", rows, source="QuoteCreditFV.t.sol")
    return {
        "halmos": checks,
        "bytecodes": rows,
        "creditRevenueFuzz": fuzz,
        "quoteCreditFlowBytecodes": flow_artifacts,
        "foundryInventories": inventories,
    }


def quote_credit_inventories():
    return {
        group: {suite: sorted(names) for suite, names in expected.items()}
        for group, expected in (("quoteCreditFlows", QUOTE_CREDIT_FLOWS),
                                ("quoteCreditWitnesses", QUOTE_CREDIT_WITNESSES))
    }


def evm(out, env, only):
    check_reward_transition_witnesses(REWARD_TRANSITIONS | SETTLEMENT_TRANSITIONS,
                                      REWARD_SYMBOLIC | SETTLEMENT_SYMBOLIC)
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
    specialized_suites = (COMPACT_WITNESSES | CREDIT_WITNESSES | REWARD_WITNESSES
                          | SETTLEMENT_WITNESSES | QUOTE_CREDIT_WITNESSES | CREDIT_REVENUE_WITNESSES
                          | PRODUCTION_WITNESSES | CUSTODY_MATRIX | CAPACITY_MATRIX
                          | FUNDING_ARITHMETIC_WITNESSES | FUNDING_ARITHMETIC_MATRIX)
    excluded = "^(?:" + "|".join(sorted(suite.rsplit(":", 1)[1] for suite in specialized_suites)) + ")$"
    witnesses = run(d, "witness", tests + ["--no-match-contract", excluded], concrete)
    check_forge_inventory(witnesses, WALLET_WITNESSES)
    diagnostic_sweeps = check_diagnostic_sweeps(witnesses)
    _, compact_witnesses = forge_named(d, "compact-witnesses", COMPACT_WITNESSES, tests, concrete)
    check_coverage(compact_witnesses[".tooling/proof/PackedFV.t.sol:PackedFV"], PACKED_COVERAGE)
    forge_named(d, "credit-witnesses", CREDIT_WITNESSES, tests, concrete)
    forge_named(d, "reward-witnesses", REWARD_WITNESSES, tests, concrete)
    forge_named(d, "settlement-witnesses", SETTLEMENT_WITNESSES, tests, concrete)
    forge_named(d, "quote-credit-witnesses", QUOTE_CREDIT_WITNESSES, tests, concrete)
    credit_revenue_fuzz = credit_revenue_witnesses(d, tests, concrete)
    forge_named(d, "funding-arithmetic-witnesses", FUNDING_ARITHMETIC_WITNESSES, tests, concrete)
    _, production_witnesses = forge_named(d, "production-witnesses", PRODUCTION_WITNESSES, tests, concrete)
    claim_partition_coverage = check_claim_partition_coverage(production_witnesses)
    denominator_wrapper_coverage = check_denominator_wrapper_coverage(production_witnesses)
    matrix = run(d, "matrix", tests + ["--match-contract", "^MatrixFV$", "--match-test", "^test_pair"], concrete)
    check_forge_inventory(matrix, CUSTODY_MATRIX)
    check_forge_sections(matrix, "MatrixFV")
    run_capacity_matrix(d, tests, concrete)
    _, funding_coverage = run_funding_arithmetic_matrix(d, tests, concrete)
    rows = {}
    for name, source in FUNDING_ARITHMETIC_ARTIFACTS.items():
        artifact(d / "out", name, rows, source=source)
    funding_evidence = funding_arithmetic_evidence(rows, funding_coverage, funding_arithmetic_sources(d / ".tooling"))
    selection = CAPACITY_DIAGNOSTICS if only == "capacity" else DIAGNOSTIC_SYMBOLIC.get(only, SYMBOLIC)
    results = {}
    for contract, expected in selection.items():
        data, log = run_symbolic_contract(d, contract, expected, env, diagnostic=only in DIAGNOSTIC_SYMBOLIC or only == "capacity")
        results[contract] = check_symbolic(contract, data, expected,
                                           diagnostic=only in DIAGNOSTIC_SYMBOLIC or only == "capacity")
        artifact(d / "out", contract, rows)
        if contract == "ActualManagerFV":
            verify_manager(log, pm, rows)
        if contract == "IsolationFV":
            artifact(d / "out", "IsolationFVHost", rows, source="IsolationFV.t.sol")

    if "SettlementFV" in selection:
        for name in ("SettlementManagerFV", "SettlementHostFV", "SettlementHookFV"):
            artifact(d / "out", name, rows, source="SettlementFV.t.sol")
        for name in ("BasketSettlementFacet", "ProtocolPoolMaintenanceFacet", "StaticsBasketToken",
                     "StaticsBasketRewardLedger"):
            artifact(d / "out", name, rows)
    if "ConversionCustodyFV" in selection:
        for name in ("QuoteManagerFV", "ZapHostFV"):
            artifact(d / "out", name, rows, source="ZapFV.t.sol")
        for name in ("BasketConversionFacet", "BasketRedemptionFacet", "StaticsBasketConversionZap"):
            artifact(d / "out", name, rows)
    if "QuoteCreditFV" in selection:
        artifact(d / "out", "QuoteCreditHostFV", rows, source="QuoteCreditFV.t.sol")
    if "RouterSettlementFV" in selection:
        for name in ("RouterSettlementManagerFV", "RouterSettlementHostFV", "RouterSettlementHookFV"):
            artifact(d / "out", name, rows, source="RouterSettlementFV.t.sol")
        for name in ("StaticsBasketConversionHook", "BasketConversionFacet", "BasketSettlementFacet",
                     "BasketRedemptionFacet", "StaticsBasketToken", "StaticsBasketRewardLedger"):
            artifact(d / "out", name, rows)
    for contract in ("IndexCapacityMatrixFV", "IndexedAmountCapacityMatrixFV"):
        artifact(d / "out", contract, rows, source="CapacityMatrixFV.t.sol")
    for name, source in FUNDING_ARITHMETIC_ARTIFACTS.items():
        artifact(d / "out", name, rows, source=source)
    (d / "bytecodes.json").write_text(json.dumps(rows, indent=2))
    inventories = {
        "baseline": BASELINE_REGRESSIONS,
        "wallet": WALLET_FLOWS,
        "witness": WALLET_WITNESSES,
        "matrix": CUSTODY_MATRIX,
        "capacityMatrix": CAPACITY_MATRIX,
        "fundingArithmeticMatrix": FUNDING_ARITHMETIC_MATRIX,
        "fundingArithmeticWitnesses": FUNDING_ARITHMETIC_WITNESSES,
        "compactRegressions": COMPACT_REGRESSIONS,
        "compactFlows": COMPACT_FLOWS,
        "compactWitnesses": COMPACT_WITNESSES,
        "creditFlows": CREDIT_FLOWS,
        "creditWitnesses": CREDIT_WITNESSES,
        "quoteCreditFlows": QUOTE_CREDIT_FLOWS,
        "quoteCreditWitnesses": QUOTE_CREDIT_WITNESSES,
        "creditRevenueWitnesses": CREDIT_REVENUE_WITNESSES,
        "rewardFlows": REWARD_FLOWS,
        "rewardWitnesses": REWARD_WITNESSES,
        "settlementFlows": SETTLEMENT_FLOWS,
        "settlementWitnesses": SETTLEMENT_WITNESSES,
        "routerRegressions": ROUTER_REGRESSIONS,
        "productionFlows": PRODUCTION_FLOWS,
        "productionWitnesses": PRODUCTION_WITNESSES,
    }
    return {
        "halmos": results,
        "claimPartitionCoverage": claim_partition_coverage,
        "denominatorWrapperCoverage": denominator_wrapper_coverage,
        "capacityEvidence": capacity_evidence(),
        "fundingArithmeticEvidence": funding_evidence,
        "bytecodes": rows,
        "quoteCreditFlowBytecodes": json.loads((out / "flows/quote-credit-bytecodes.json").read_text()),
        "creditRevenueFuzz": credit_revenue_fuzz,
        "diagnosticSweeps": diagnostic_sweeps,
        "rewardTransitionWitnesses": {
            contract: {check: sorted(witnesses) for check, witnesses in checks.items()}
            for contract, checks in REWARD_TRANSITIONS.items() if contract in results
        },
        "settlementTransitionWitnesses": {
            contract: {check: sorted(witnesses) for check, witnesses in checks.items()}
            for contract, checks in SETTLEMENT_TRANSITIONS.items() if contract in results
        },
        "productionTransitionWitnesses": {
            contract: {check: sorted(witnesses) for check, witnesses in checks.items()}
            for contract, checks in PRODUCTION_TRANSITIONS.items() if contract in results
        },
        "foundry": {**{label: sum(map(len, suites.values())) for label, suites in inventories.items()},
                    **PACKED_COVERAGE},
        "foundryInventories": {
            label: {suite: sorted(names) for suite, names in suites.items()} for label, suites in inventories.items()
        },
    }


if __name__ == "__main__":
    main()
