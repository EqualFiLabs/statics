#!/usr/bin/env python3
"""Run the conversion strategy suite against the upgraded Phase 2 Anvil fork."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
CHAIN_ID = 4663


def redact(text, environment):
    for name, value in environment.items():
        if ("RPC" in name or name.startswith("ROBINHOOD_")) and len(value) > 15:
            text = text.replace(value, "<private-rpc>")
            hostname = urllib.parse.urlsplit(value).hostname
            if hostname:
                text = text.replace(hostname, "<private-rpc>")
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
    number = environment.get("STATICS_REHEARSAL_FORK_BLOCK", "")
    block_hash = environment.get("STATICS_REHEARSAL_FORK_HASH", "")
    if not re.fullmatch(r"[1-9][0-9]*", number) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", block_hash):
        raise ValueError("conversion requires a decimal fork block and its 32-byte hash")
    number = hex(int(number))
    rpc(endpoint, "anvil_nodeInfo", [])
    chain_id = int(rpc(endpoint, "eth_chainId", []), 16)
    if chain_id != CHAIN_ID:
        raise ValueError("wrong chain")
    header = rpc(endpoint, "eth_getBlockByNumber", [number, False])
    if not header or header["hash"] != block_hash.lower() or header["number"] != number:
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
    result = output.with_suffix(".json")
    command = ["forge", "test", "--no-storage-caching", "--json-file", str(result), "--match-path", "test/liquidity/BasketConversionFork.t.sol", "--fuzz-runs", "32",
               "--rpc-timeout", "120", "--threads", "1", "-vv"]
    provenance = dict(fork=pin, postUpgradeBlock={key: header[key] for key in ("number", "hash")},
                      candidateSha256=hashlib.sha256(candidate).hexdigest(),
                      commit=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip())
    process = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    with output.open("w") as log:
        log.write(json.dumps({**provenance, "command": command}) + "\n")
        for line in process.stdout:
            safe = redact(line, os.environ)
            log.write(safe)
            log.flush()
            print(safe, end="", flush=True)
    if process.wait():
        raise SystemExit("conversion strategy suite failed")
    strategies = json.loads(result.read_text())
    check_strategies(strategies)
    result.write_text(json.dumps({**provenance, "results": strategies}, indent=2) + "\n")


def check_strategies(results):
    [suite] = results.values()
    tests = suite["test_results"]
    if len(tests) != 18 or any(item["status"] != "Success" for item in tests.values()):
        raise ValueError("conversion strategy suite incomplete or skipped")


if __name__ == "__main__":
    main()
