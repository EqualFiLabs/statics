"""Rehearse wallet rewards with freshly exported fixtures on pinned local forks."""

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import traceback
from pathlib import Path

import execution
import requests
from wallet_cases import accounting, assets, payouts
from wallet_cases.scenarios import Scenarios

WALKS = {"walk-11480": 11480, "walk-27738": 27738}
TOKENS = {"assets": "SimulatedConstituent", "payouts": "BlockedPayoutToken"}
CASES = (*WALKS, "edges", "rounding", *TOKENS)


def test_token(name, directory):
    """Build an isolated test fixture and verify its embedded metadata."""
    source = f"test/liquidity/fixtures/{name}.sol"
    out = directory / "build"
    subprocess.run(
        [
            "forge",
            "build",
            source,
            "--threads",
            "1",
            "--out",
            str(out),
            "--cache-path",
            str(directory / "cache"),
        ],
        cwd=execution.ROOT,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    artifact = json.loads((out / f"{name}.sol" / f"{name}.json").read_text())
    meta = artifact["metadata"]["settings"]["metadata"]
    assert meta["bytecodeHash"] == "ipfs" and meta.get("appendCBOR", True)
    code = artifact["bytecode"]["object"]
    raw = bytes.fromhex(code[2:])
    length = int.from_bytes(raw[-2:], "big")
    assert 0 < length <= len(raw) - 2 and bytes.fromhex("646970667358221220") in raw[-length - 2 : -2]
    return code


def opening_state(model):
    return {
        "core": model.core,
        "ledger": model.ledger,
        "share": model.share,
        "balances": {
            asset: {
                "openingReserve": model.state["reward_reserve", asset],
                "openingDust": model.state["dust", asset],
                "openingEntitled": sum(model.state["earn", wallet, asset] for wallet in model.wallets),
            }
            for asset in model.reward_assets
        },
    }


def run_wallet(case, fixtures, output, endpoint, pin):
    with (
        execution.prepared_fixture(fixtures, "16-premium", endpoint, pin) as (url, fixture),
        requests.Session() as http,
    ):
        http.trust_env = False
        model = Scenarios(url, fixture, fixtures, output, http)
        report = {}
        if case in WALKS:
            opening = opening_state(model)
            (output / "opening.json").write_text(json.dumps(opening, indent=2))
            report["systemShares"] = model.exercise(WALKS[case], 512)
            report.update(seed=WALKS[case], steps=512)
        elif case == "edges":
            model.edges()
        elif case == "rounding":
            model.rounding()
        else:
            raise ValueError(case)
        report.update(
            receipts=model.seq,
            reverted=sum(model.errors.values()),
            checks=model.checks,
            actions=model.counts,
            expectedErrors=model.errors,
            events=model.amounts,
            unpaid=sum(model.reserve.values()),
            settled=model.settle,
            maxGas=model.peaks,
        )
        assert model.seq == sum(model.counts.values()) - model.counts["idle-block"] + report["reverted"]
        if case in WALKS:
            report["reconciliation"] = accounting.reconcile(output, opening, report)
        return report


def checkout():
    """Identify the base revision without labeling local edits as committed code."""
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=execution.ROOT, text=True).strip()
    changes = subprocess.check_output(
        ["git", "status", "--porcelain", "--ignore-submodules=none"], cwd=execution.ROOT
    )
    return head, bool(changes)


def run(cases):
    if not __debug__:
        raise RuntimeError("Wallet rehearsal requires Python assertions")
    endpoint = os.environ.get("ROBINHOOD_MAINNET")
    if not endpoint:
        raise ValueError("Configure ROBINHOOD_MAINNET before running the wallet rehearsal")
    pin = execution.fork.verify_pin(endpoint)
    root = execution.ROOT / ".tooling/basket-conversion"
    root.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="wallet-", dir=root))
    print(f"Local rehearsal output: {directory.relative_to(execution.ROOT)}", flush=True)
    commit, dirty = checkout()
    fixtures = directory / "fixtures"
    fixtures.mkdir()
    exports = set()
    if set(cases) - TOKENS.keys():
        exports.update((16, mode) for mode in ("buy", "sell", "premium"))
    if "payouts" in cases:
        exports.add((16, "buy"))
    if "assets" in cases:
        exports.add((2, "buy"))
    for count, mode in sorted(exports):
        execution.export_fixture(fixtures, commit + ("-dirty" if dirty else ""), count, mode, 1)
    results = {}
    for case in cases:
        print(f"Running {case}", flush=True)
        output = directory / case
        output.mkdir()
        if case in TOKENS:
            code = test_token(TOKENS[case], directory)
            scenario = assets if case == "assets" else payouts
            result = scenario.run(fixtures, output, endpoint, pin, code)
        else:
            result = run_wallet(case, fixtures, output, endpoint, pin)
        assert result["receipts"] > result["reverted"] > 0
        (output / "summary.json").write_text(json.dumps(result, indent=2))
        results[case] = {key: result[key] for key in ("receipts", "reverted")}
        print(f"PASS {case} {results[case]}", flush=True)
    if checkout() != (commit, dirty):
        raise RuntimeError("Checkout changed during rehearsal. Rerun before using these results.")
    manifest = {
        "commit": commit,
        "dirty": dirty,
        "fork": pin,
        "cases": results,
        "fixtureSha256": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in fixtures.glob("*.json")
        },
    }
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=CASES)
    args = parser.parse_args()
    try:
        run(list(dict.fromkeys(args.cases)))
    except Exception:  # noqa: BLE001 - redact RPC details at the command boundary
        raise SystemExit(execution.fork.redact(traceback.format_exc(), os.environ)) from None
