"""Capture one Robinhood block for the entire Phase 2 release."""
import json
from pathlib import Path
import re
from urllib.request import Request, urlopen

from rehearsal_rpc import upstream_url

ROOT = Path(__file__).resolve().parents[3]
CHAIN_ID = 4663
USDG_ALLOWANCE_ERROR = "InsufficientAllowance()"
BLOCK_ENV = "STATICS_REHEARSAL_FORK_BLOCK"
HASH_ENV = "STATICS_REHEARSAL_FORK_HASH"
FACET_COUNT = 54
SELECTOR_COUNT = 371
READ_SELECTOR_COUNT = 186
MINT_REDEEM_CONVERSION_ROLES = {
    "conversionHook": "StaticsBasketConversionHook",
    "conversionZap": "StaticsBasketConversionZap",
    "conversionRouter": "StaticsBasketConversionRouter",
    "conversionFacet": "BasketConversionFacet",
}
CONVERSION_ROLES = {
    **MINT_REDEEM_CONVERSION_ROLES,
    "basketCreditConversionFacet": "BasketCreditConversionFacet",
    "basketCreditPaymentFacet": "BasketCreditPaymentFacet",
}
CANDIDATE_ROLES = {
    "generalHookV2": "StaticsSwapFeeHookV2",
    "basketHook": "StaticsBasketHook",
    "basketTokenFactory": "StaticsBasketTokenFactory",
    "manager": "StaticsLiquidityManager",
    "initializer": "StaticsPublicHookReleaseInit",
    **CONVERSION_ROLES,
}
CONVERSION_ROUTE = "(address[],(address,address,uint24,int24,address)[],bytes[])"
CONVERSION_REQUEST = "(uint256,uint256,bytes,bytes32," + CONVERSION_ROUTE + "[])"
DRAW_TYPE = "(uint256,bool,uint256,bytes,uint256,bytes)"
BORROW_SIGNATURE = "borrow(" + DRAW_TYPE + ",address)"
REPAY_SIGNATURE = "repay(uint256,bytes)"
BORROW_LP_SIGNATURE = (
    "borrowAndProvideLiquidity(" + DRAW_TYPE + ",(address,int24,int24,uint256,uint256,uint256,uint256)[],address)"
)
QUOTE_BORROW_TYPE = "(address[],uint256[],uint256[],uint256[],uint256[],uint40,uint256,uint256,uint256,uint256[],uint256,uint256)"
QUOTE_RECOVERY_TYPE = "(uint256,uint256,uint256,uint256,uint256,address[],uint256[],uint256[],uint256[])"
LOAN_TYPE = "(uint256,address,uint256,uint40,address[],uint256[],uint256[],uint256)"
WALLET_CREDIT_TYPE = "(uint256,uint256,uint256,uint256,address[],uint256[],uint256[],uint256[],uint256[],uint256[],uint256[])"
DRAW_EVENT = "LoanDrawn(uint256,address,uint256,address,bool,uint40)"
CREDIT_ARGUMENTS = (
    ("bytes32", DRAW_TYPE, CONVERSION_REQUEST),
    ("bytes32", "uint256", "bytes", CONVERSION_REQUEST),
    ("bytes32", "uint256", CONVERSION_REQUEST),
)
CREDIT_FEE_VIEW = "basketCreditFeeAllocation()"
CREDIT_FEE_SETTER = "setBasketCreditFeeAllocation(uint16,uint16)"
LENDING_FACET_SIGNATURES = (
    BORROW_SIGNATURE, REPAY_SIGNATURE, "offset(uint256,bytes)", "extend(uint256,bytes)",
    "claimReleased(uint256,address,uint256)", CREDIT_FEE_VIEW, CREDIT_FEE_SETTER,
)
LENDING_RECOVERY_FACET_SIGNATURES = (
    "recover(uint256)", "closeImpaired(uint256)", "syncCreditLock(uint256,address)",
    "quoteBorrow(address," + DRAW_TYPE + ")", "quoteRecovery(uint256)", "quoteExtension(uint256)", "loan(uint256)",
    "walletCredit(uint256,address)", "requiredCreditLock(uint256,address)", "outstandingPrincipal(uint256,address)",
    "recoveryGracePeriod()",
)
DEFAULT_CREDIT_FEE_SPLIT = (4500, 4500)
CREDIT_SIGNATURES = tuple(
    name + "(" + ",".join(arguments) + ")"
    for name, arguments in zip(("borrowToQuote", "repayWithQuote", "extendWithQuote"), CREDIT_ARGUMENTS)
)
CREDIT_FACET_SIGNATURES = {
    "basketCreditConversionFacet": CREDIT_SIGNATURES[:1],
    "basketCreditPaymentFacet": CREDIT_SIGNATURES[1:],
}
CONVERSION_ZAP_ARGS = "(bytes32,uint256,address," + CONVERSION_REQUEST + ")"
CONVERSION_SIGNATURES = (
    "basketConversionConfiguration()",
    "basketConversionMarket(bytes32)",
    "createBasketConversionMarket(uint256,address,uint256,uint256)",
    "decommissionBasketConversionMarket(bytes32)",
    "mintBasketConversion(bytes32,uint256,address,uint256[])",
    "prefundBasketConversion(bytes32,address,uint256)",
)

CONVERSION_EXECUTION_STATE = "basketExecutionState(uint256)"
CONVERSION_FACET_SIGNATURES = (*CONVERSION_SIGNATURES, CONVERSION_EXECUTION_STATE)


def conversion_route_bytes(routes):
    """Convert the JSON and Cast route representation into decoded ABI tuples."""
    return tuple(
        (tuple(currencies), tuple(tuple(key) for key in pools), tuple(bytes.fromhex(data[2:]) for data in hooks))
        for currencies, pools, hooks in routes
    )


def historical_pin():
    fixture = json.loads((ROOT / "test/fixtures/immutable-hooks-phase-one.json").read_text())
    return fixture["block"], fixture["blockHash"]


def fork_pin(environment):
    block = environment.get(BLOCK_ENV)
    block_hash = environment.get(HASH_ENV)
    historical_block, historical_hash = historical_pin()
    if (not isinstance(block, str) or not re.fullmatch(r"[1-9][0-9]*", block)
            or not isinstance(block_hash, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", block_hash)):
        raise ValueError("supply both a decimal fork block and its 32-byte hash")
    number, block_hash = int(block), block_hash.lower()
    if number < historical_block or (number == historical_block and block_hash != historical_hash):
        raise ValueError("original Phase 2 fork pin changed")
    return number, block_hash


def capture_pin(environment):
    """Resolve latest once. A replay must supply both a block number and its hash."""
    endpoint = upstream_url(environment)

    def rpc(method, params):
        try:
            request = Request(endpoint, json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=params)).encode(),
                              {"Content-Type": "application/json"})
            with urlopen(request, timeout=60) as stream:
                result = json.load(stream)
        except Exception:
            raise ValueError("private Phase 2 pin RPC transport failed") from None
        if not isinstance(result, dict) or "error" in result or "result" not in result:
            raise ValueError("private Phase 2 pin RPC request failed: " + method)
        return result["result"]

    replay = fork_pin(environment) if BLOCK_ENV in environment or HASH_ENV in environment else None
    if rpc("eth_chainId", []) != hex(CHAIN_ID):
        raise ValueError("wrong Phase 2 fork chain")
    tag = hex(replay[0]) if replay else "latest"
    header = rpc("eth_getBlockByNumber", [tag, False])
    if not isinstance(header, dict) or not re.fullmatch(r"0x[0-9a-fA-F]+", str(header.get("number"))):
        raise ValueError("missing Robinhood fork header")
    result = fork_pin({BLOCK_ENV: str(int(header["number"], 16)), HASH_ENV: header.get("hash")})
    if replay and result != replay:
        raise ValueError("Phase 2 fork block/hash mismatch")
    return result
