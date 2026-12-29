#!/usr/bin/env python3
"""Run the conversion strategy suite against the upgraded Phase 2 Anvil fork."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/phase-one-rehearsal/helpers"))
from phase_two_pin import CHAIN_ID, fork_pin

STRATEGY_EVIDENCE_KIND = "foundry-simulated-strategy"
STRATEGY_SUITE = "test/liquidity/BasketConversionFork.t.sol:BasketConversionForkTest"
STRATEGY_CASES = frozenset({
    "testEvalAtomicTemporaryGaugeLegCannotCaptureHistoryOrManufactureEmission()",
    "testEvalBothArbitrageDirectionsWithOutstandingCredit()",
    "testEvalBoundaryCrossingArbitrageCannotPayNewLiquidityHistory()",
    "testEvalConversionArbitrageRevenueConservationBothDirections(uint256,uint256)",
    "testEvalConversionMintRevenueIsIndexedOnce()",
    "testEvalConversionWithOutstandingCreditAndBackingRollback()",
    "testEvalCreditPlusFlashShortageRevertsConversionAndFlashAtomically()",
    "testEvalDeepConversionWithMaturingHolders()",
    "testEvalExistingArbitrageHelperRejectsConversionPoolAtomically()",
    "testEvalExtensionRecoveryKeepsGaugeActiveAfterTransfer()",
    "testEvalImpairmentExplicitExitAndConversionRollback()",
    "testEvalLateAttachmentCannotCaptureHistoryDuringAtomicConversion()",
    "testEvalLateAttachmentDuringBuyRedeemArbitrage()",
    "testEvalStrategyTransferCollectUnwindRepay()",
    "testEvalTemporaryGaugeDuringBuyRedeemArbitrage()",
    "testEvalThinLiveRouteRevertsAllMintAndSwaps()",
    "testUsdGCommittedPresetWalletRoundTripWithSixteenConstituents()",
    "testUsdGWalletRoundTripWithSixteenConstituents()",
    "testUsdGWalletRoundTripWithZeroHopConstituent()",
})
CHEATCODE = "0x7109709ecfa91a80626ff3989d68f67f5b1dd12d"
CONSOLE = "0x000000000000000000636f6e736f6c652e6c6f67"


def redact(text, environment):
    for name, value in environment.items():
        if ("RPC" in name or name.startswith("ROBINHOOD_")) and len(value) > 15:
            text = text.replace(value, "<private-rpc>")
            hostname = urllib.parse.urlsplit(value).hostname
            if hostname:
                text = text.replace(hostname, "<private-rpc>")
    if candidate := environment.get("STATICS_CONVERSION_CANDIDATE"):
        text = text.replace(candidate, "<private-candidate>")
    return re.sub(r"https?://[^\s\"<>]+", "<rpc-url>", text)


def rpc(endpoint, method, params):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    request = urllib.request.Request(endpoint, payload, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=120) as response:
        result = json.load(response)
    if "error" in result:
        raise ValueError(redact(str(result["error"]), os.environ))
    return result["result"]


def require_loopback(endpoint):
    if not re.fullmatch(r"http://127[.]0[.]0[.]1:[1-9][0-9]{0,4}", endpoint):
        raise ValueError("conversion requires a loopback Anvil")


def verify_pin(endpoint, environment):
    require_loopback(endpoint)
    block, block_hash = fork_pin(environment)
    number = hex(block)
    rpc(endpoint, "anvil_nodeInfo", [])
    chain_id = int(rpc(endpoint, "eth_chainId", []), 16)
    if chain_id != CHAIN_ID:
        raise ValueError("wrong chain")
    header = rpc(endpoint, "eth_getBlockByNumber", [number, False])
    if not header or header["hash"] != block_hash or header["number"] != number:
        raise ValueError("conversion fork header mismatch")
    return {"chainId": chain_id, "number": header["number"], "hash": header["hash"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=".tooling/basket-conversion/fork.log")
    args = parser.parse_args()
    try:
        endpoint = os.environ["STATICS_CONVERSION_POSTCUT_RPC"]
        pin = verify_pin(endpoint, os.environ)
        header = rpc(endpoint, "eth_getBlockByNumber", ["latest", False])
        if (header["hash"] != os.environ["STATICS_CONVERSION_POSTCUT_HASH"]
                or int(header["number"], 16) <= int(pin["number"], 16)):
            raise ValueError("unexpected post-cut Anvil tip")
        candidate = Path(os.environ["STATICS_CONVERSION_CANDIDATE"]).read_bytes()
    except Exception as error:
        raise SystemExit(f"Conversion strategy preflight failed: {type(error).__name__}") from None
    output = ROOT / args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    command = ["forge", "test", "--no-storage-caching", "--match-path", "test/liquidity/BasketConversionFork.t.sol",
               "--fuzz-runs", "32", "--rpc-timeout", "120", "--threads", "1", "-vvvv",
               "--disable-external-identification", "--suppress-successful-traces", "--color", "never"]
    provenance = dict(kind=STRATEGY_EVIDENCE_KIND, fork=pin, postUpgradeBlock={key: header[key] for key in ("number", "hash")},
                      candidateSha256=hashlib.sha256(candidate).hexdigest(),
                      commit=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip())
    # Foundry records setup calldata and return data even when it skips
    # rendering the traces. Keep that raw output in a private temporary directory.
    with tempfile.TemporaryDirectory() as temporary, output.open("w") as log:
        result = Path(temporary) / "results.json"
        log.write(json.dumps({**provenance, "command": [*command, "--json-file", "<temporary-result>"]}) + "\n")
        with subprocess.Popen([*command, "--json-file", str(result)], cwd=ROOT, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True) as process:
            saw_trace = False
            for line in process.stdout:
                # A failed setup can render endpoint and file data inside encoded calls.
                saw_trace = saw_trace or line.strip().lower() in ("traces:", "setup traces:")
                if saw_trace:
                    continue
                safe = redact(line, os.environ)
                log.write(safe)
                log.flush()
                print(safe, end="", flush=True)
            if process.wait():
                raise SystemExit("conversion strategy suite failed")
        strategies = json.loads(result.read_text())
    retain_execution_traces(strategies)
    check_strategies(strategies)
    output.with_suffix(".json").write_text(json.dumps({**provenance, "results": strategies}) + "\n")


def retain_execution_traces(results):
    for suite in results.values():
        for test in suite["test_results"].values():
            test["traces"] = [row for row in test["traces"] if row[0] == "Execution"]
            for _, trace in test["traces"]:
                for node in trace["arena"]:
                    call = node["trace"]
                    if call["address"].lower() == CHEATCODE:
                        call.update(data=call["data"][:10], output="0x", decoded=None)


def check_strategies(results):
    if results.keys() != {STRATEGY_SUITE}:
        raise ValueError("unexpected conversion strategy suite")
    tests = results[STRATEGY_SUITE]["test_results"]
    if tests.keys() != STRATEGY_CASES or any(item["status"] != "Success" for item in tests.values()):
        raise ValueError("conversion strategy suite incomplete or skipped")
    # Foundry keeps one execution arena per test, including the fuzz test.
    for test in tests.values():
        traces = test.get("traces", [])
        if len(traces) != 1 or traces[0][0] != "Execution" or not traces[0][1]["arena"]:
            raise ValueError("conversion strategy execution trace missing")
        arena = traces[0][1]["arena"]
        root = arena[0]
        if root["parent"] is not None or root["trace"]["kind"] != "CALL" or root["trace"]["success"] is not True:
            raise ValueError("conversion strategy execution trace has an invalid root")
        if not any(type(child) is int and 0 < child < len(arena) and arena[child]["parent"] == 0
                   and arena[child]["trace"]["address"].lower() not in (CHEATCODE, CONSOLE)
                   for child in root["children"]):
            raise ValueError("conversion strategy execution trace has no contract calls")


if __name__ == "__main__":
    main()
