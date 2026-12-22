"""Run the mandatory wallet cases inside the upgraded Phase Two fork."""

import json
import subprocess
from contextlib import contextmanager
from copy import copy
from pathlib import Path
from shutil import copyfile
from urllib.parse import urlsplit

import execution
import requests

from . import accounting, assets, payouts
from .local import impersonated
from .scenarios import Scenarios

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


def run_wallet(case, run, fixture, output):
    with requests.Session() as http:
        http.trust_env = False
        model = Scenarios(run.url, fixture, output, http)
        report = {
            "core": model.core,
            "basketId": fixture["basketId"],
            "share": model.share,
            "ledger": model.ledger,
        }
        actors = {
            "edges": (model.holder, model.buyer),
            "rounding": (model.buyer,),
        }.get(case, model.wallets)
        with impersonated(run, actors):
            if case in WALKS:
                opening = opening_state(model)
                save(output / "opening.json", opening)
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


def save(path, result):
    path.write_text(json.dumps(result, indent=2) + "\n")


def block(run):
    header = run.rpc("eth_getBlockByNumber", ["latest", False])
    return {key: header[key] for key in ("number", "hash")}


@contextmanager
def isolated(run):
    baseline = block(run)
    snapshot = run.rpc("evm_snapshot", [])
    try:
        yield baseline
    finally:
        if run.rpc("evm_revert", [snapshot]) is not True or block(run) != baseline:
            raise RuntimeError("Wallet case failed to restore the Phase Two fork snapshot")


def capture_case(run, output, case, scenario):
    directory = output / case
    directory.mkdir()
    print(f"[phase-two] wallet case {case}", flush=True)
    with isolated(run) as start:
        result = scenario(directory)
        end = block(run)
    assert result["core"] == run.diamond.lower()
    assert result["receipts"] > result["reverted"] > 0
    result.update(startBlock=start, endBlock=end, stateRestored=True)
    save(directory / "summary.json", result)
    return result


def run_cases(run, output: Path):
    """Run all scenarios and restore the rehearsal to its post-upgrade starting state."""
    if not __debug__:
        raise RuntimeError("Wallet rehearsal requires Python assertions")
    url = urlsplit(run.url)
    if (
        url.scheme != "http"
        or url.hostname != "127.0.0.1"
        or not url.port
        or url.username is not None
        or url.password is not None
    ):
        raise ValueError("Wallet cases require a loopback Anvil fork")
    assert int(run.rpc("eth_chainId", []), 16) == 4663
    assert "upgrade-cut" in run.required and execution.read(run.url, run.diamond, "basketCount()") == 0
    output.mkdir()

    results = {}
    with isolated(run) as post_upgrade:
        # Both cases create a distinct basket at the same pre-market post-cut state.
        for case, scenario in (("assets", assets), ("payouts", payouts)):
            bytecode = test_token(TOKENS[case], output / "fixture-build" / case)
            results[case] = capture_case(run, output, case, lambda directory: scenario.run(run, directory, bytecode))
        market_run = copy(run)
        market_run.root = output
        market_run.baskets, market_run.preparations, market_run.positions = [], [], []
        market_run.pools, market_run.required, market_run.done = {}, {}, set()
        market_run.identities, market_run.assets = list(run.identities), list(run.assets)
        copyfile(run.root / "chain-gas-policy.json", output / "chain-gas-policy.json")
        from .market import prepare

        fixture = prepare(market_run, output)
        assert fixture["core"].lower() == run.diamond.lower()
        save(output / "market.json", fixture)
        for case in (*WALKS, "edges", "rounding"):
            results[case] = capture_case(run, output, case, lambda directory: run_wallet(case, run, fixture, directory))

    count = execution.read(run.url, run.diamond, "basketCount()")
    assert count == 0
    save(
        output / "isolation.json",
        {"core": run.diamond.lower(), "postUpgradeBlock": post_upgrade, "restoredBlock": block(run), "basketCount": count},
    )
    return {case: results[case] for case in CASES}
