"""Reviewed Phase 2 pins shared by the persistent and Foundry rehearsal gates."""
import json
import os
from pathlib import Path
import re
import sys
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[3]
CHAIN_ID = 4663
BLOCK_ENV = "STATICS_REHEARSAL_FORK_BLOCK"
HASH_ENV = "STATICS_REHEARSAL_FORK_HASH"
RECENT_PIN = (142_633_219, "0x90da852b7c754c9acdb4cb82a615ead5c1026361659aee5469b16f652898eeca")
FACET_COUNT = 51
SELECTOR_COUNT = 359
CONVERSION_ROLES = {
    "conversionHook": "StaticsBasketConversionHook",
    "conversionZap": "StaticsBasketConversionZap",
    "conversionRouter": "StaticsBasketConversionRouter",
    "conversionFacet": "BasketConversionFacet",
}
CANDIDATE_ROLES = {
    "generalHookV2": "StaticsSwapFeeHookV2",
    "basketHook": "StaticsBasketHook",
    "basketTokenFactory": "StaticsBasketTokenFactory",
    "manager": "StaticsLiquidityManager",
    "initializer": "StaticsPublicHookReleaseInit",
    **CONVERSION_ROLES,
}
CONVERSION_SIGNATURES = (
    "basketConversionConfiguration()",
    "basketConversionMarket(bytes32)",
    "createBasketConversionMarket(uint256,address,uint256,uint256)",
    "decommissionBasketConversionMarket(bytes32)",
    "mintBasketConversion(bytes32,uint256,address,uint256[])",
    "prefundBasketConversion(bytes32,address,uint256)",
)


def historical_pin():
    fixture = json.loads((ROOT / "test/fixtures/immutable-hooks-phase-one.json").read_text())
    return fixture["block"], fixture["blockHash"]


def conversion_pin():
    fixture = json.loads((ROOT / "test/fixtures/basket-conversion/fork-pin.json").read_text())
    if fixture["chainId"] != CHAIN_ID:
        raise ValueError("conversion fork chain mismatch")
    return int(fixture["number"], 16), fixture["hash"]


def release_pins():
    return {"historical": historical_pin(), "recent": RECENT_PIN, "conversion": conversion_pin()}


def fork_pin(environment):
    block = environment.get(BLOCK_ENV)
    block_hash = environment.get(HASH_ENV)
    historical_block, historical_hash = historical_pin()
    if block is None and block_hash is None:
        return historical_block, historical_hash
    if (not isinstance(block, str) or not re.fullmatch(r"[1-9][0-9]*", block)
            or not isinstance(block_hash, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", block_hash)):
        raise ValueError("supply both a decimal fork block and its 32-byte hash")
    number, block_hash = int(block), block_hash.lower()
    if number < historical_block or (number == historical_block and block_hash != historical_hash):
        raise ValueError("original Phase 2 fork pin changed")
    return number, block_hash


def verify_private_pin(pin, endpoint):
    if not endpoint:
        raise ValueError("load the canonical private RPC environment before running Phase 2")

    def rpc(method, params):
        request = Request(endpoint, json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=params)).encode(),
                          {"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=60) as stream:
                result = json.load(stream)
        except Exception:
            raise ValueError("private Phase 2 pin RPC transport failed") from None
        if not isinstance(result, dict) or "error" in result or "result" not in result:
            raise ValueError("private Phase 2 pin RPC request failed: " + method)
        return result["result"]

    number, block_hash = pin
    if rpc("eth_chainId", []) != hex(CHAIN_ID):
        raise ValueError("wrong Phase 2 fork chain")
    header = rpc("eth_getBlockByNumber", [hex(number), False])
    if not header or header.get("number") != hex(number) or header.get("hash", "").lower() != block_hash:
        raise ValueError("Phase 2 fork block/hash mismatch")
    return pin


if __name__ == "__main__":
    try:
        pin = fork_pin(os.environ)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    print(*pin)
