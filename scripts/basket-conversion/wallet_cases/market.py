"""Build the wallet reward market on the release rehearsal's upgraded Diamond."""

import json
import time
from math import isqrt
from pathlib import Path

from chain_gas_policy import transaction_limit
from execution_evidence import require, save
from phase_two_runtime import BASKET, KEY, LAUNCH, Q96, ZERO, abi, command, data, event_words, pack_amounts_hex

from .local import mined_evidence

USDG = "0x5fc5360d0400a0fd4f2af552add042d716f1d168"
# An externally owned USDG holder at both release pins and the original wallet pin.
USDG_HOLDER = "0xf70da97812cb96acdf810712aa562db8dfa3dbef"
BUYER = "0x000000000000000000000000000000000000e001"
HISTORICAL_PIN = 88_780_151
QQQ = "0xd5f3879160bc7c32ebb4dc785f8a4f505888de68"
QQQ_HOLDER = "0x9f736f87e6293ac1bd9142e257dbfac8b7acf1ae"
SHARE = 10**18
BUNDLE = 10**15
QUOTE = 10**6
TARGET_QUOTE = 100 * QUOTE
SECONDARY_LIQUIDITY = 10**15
MINT_REDEEM_FEE = 10**15
FEE_SHARE_BPS = 7_500
PRICE_MIN = 4295128740
PRICE_MAX = 1461446703485210103287273052203988822378723970341

PREPARE = "prepareBasketToken(" + BASKET + "," + LAUNCH + ",uint256[],uint256,uint256)"
FINALIZE = "createBasketPrepared(" + BASKET + "," + LAUNCH + ",uint256[],uint256,bytes32)"
RUN = "run(" + KEY + ",uint256,int256,bool,uint160)"
MARKET = "(address,address,uint24,int24,uint160,uint256,uint256,bool)"
REQUEST = "(uint256,uint256,bytes,bytes32,(address[]," + KEY + "[],bytes[])[])"
STEP = "(" + KEY + ",(bool,int256,uint160),bytes)"
EXECUTE = "execute(bytes32," + STEP + "[],uint256,(uint256,uint256,uint256,uint256))"


def balance(run, token, account):
    request = dict(to=token, data=data("balanceOf(address)", account))
    return int(run.rpc("eth_call", [request, "latest"]), 16)


def fund_quote(run, wallet, amount, *, capture_evidence=False):
    """Fund a test wallet with a real USDG transfer on the guarded loopback fork."""
    return transfer_from_holder(run, USDG, USDG_HOLDER, wallet, amount, capture_evidence=capture_evidence)


def transfer_from_holder(run, token, holder, wallet, amount, *, capture_evidence=False):
    require(amount > 0 and wallet.lower() != holder, "invalid fork funding request")
    require(run.rpc("eth_getCode", [holder, "latest"]) == "0x", "fork funding source has code")
    before = balance(run, token, wallet)
    available = balance(run, token, holder)
    require(available >= amount, "fork funding source balance is too small")
    run.rpc("anvil_setBalance", [holder, hex(SHARE)])
    run.rpc("anvil_impersonateAccount", [holder])
    try:
        transfer = data("transfer(address,uint256)", wallet, amount)
        request = {"from": holder, "to": token, "data": transfer, "gas": hex(transaction_limit(run.root, run.rpc))}
        tx_hash = run.rpc("eth_sendTransaction", [request])
        for _ in range(120):
            receipt = run.rpc("eth_getTransactionReceipt", [tx_hash])
            if receipt is not None:
                break
            time.sleep(0.05)
        require(receipt is not None, f"fork funding receipt missing: {tx_hash}")
        require(receipt["status"] == "0x1", f"fork funding transaction reverted: {tx_hash}")
        require(balance(run, token, wallet) == before + amount
                and balance(run, token, holder) == available - amount, "fork funding balances did not reconcile")
        if capture_evidence:
            return mined_evidence(run.rpc, tx_hash, request, receipt)
        return receipt
    finally:
        run.rpc("anvil_stopImpersonatingAccount", [holder])


def pool_key(token_a, token_b, fee, spacing, hook):
    return (*sorted((token_a, token_b), key=lambda token: int(token, 16)), fee, spacing, hook)


def routes_from_fork(run):
    config = json.loads((run.repo / "test/fixtures/basket-conversion/routes-16.json").read_text())
    require(config["quote"] == USDG and len(config["routes"]) == 16, "wallet route manifest drift")
    require(run.pool_manager.lower() == "0x8366a39cc670b4001a1121b8f6a443a643e40951",
            "wallet routes use a different PoolManager")
    routes, pools, liquidity = [], [], []
    for row in config["routes"]:
        asset = row["token"]
        key = pool_key(USDG, asset, row["fee"], row["tickSpacing"], ZERO)
        pool = run.pool_id(key)
        require(pool == row["poolId"] and run.code(asset) != "0x", f"wallet route changed for {row['symbol']}")
        active = int(run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", pool))
        require(active > 0, f"no active fork liquidity for {row['symbol']}")
        routes.append(([USDG, asset], [key], ["0x"]))
        pools.append(pool)
        liquidity.append(active)
    return routes, pools, liquidity


def provision_historical_qqq(run, route):
    # Active liquidity alone does not establish exact-output depth. This pin's
    # existing range fills only part of the 40-share walk buy after the opening buys.
    _, (key,), _ = route
    require(key[:2] == (USDG, QQQ) and key[3:] == (60, ZERO), "historical QQQ route key drift")
    pool = run.pool_id(key)
    before = int(run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", pool))
    price = int(run.call(run.state_view, "getSlot0(bytes32)(uint160,int24,uint24,uint24)", pool)[0])
    budget = 2 * SHARE
    added = budget * Q96 // price
    owner = run.bob.lower()
    router = run.candidate["router"]
    funds = {
        "quoteFunding": fund_quote(run, owner, 2_500 * QUOTE),
        "qqqFunding": transfer_from_holder(run, QQQ, QQQ_HOLDER, owner, budget),
    }
    try:
        for asset in (USDG, QQQ):
            run.approve(asset, router, sender=owner)
        receipt = run.send("wallet-qqq-depth", router, data(RUN, key, 1, added, True, 0), sender=owner)
    finally:
        run.rpc("anvil_stopImpersonatingAccount", [owner])
    after = int(run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", pool))
    require(after - before == added > 0, "historical QQQ liquidity addition did not reconcile")
    return dict(poolId=pool, startingLiquidity=before, addedLiquidity=added, activeLiquidityAfterTopUp=after,
                transactionHash=receipt["transactionHash"], **funds)


def create_basket(run, assets):
    before = int(run.scalar(run.diamond, "basketCount()(uint256)"))
    require(before == 0, "wallet market must be prepared before any release baskets")
    params = ("Wallet Rehearsal Basket", "rWALLET", assets, [BUNDLE] * len(assets),
              [(0, MINT_REDEEM_FEE)], [(0, MINT_REDEEM_FEE)], 5, 100, 25, 9500, 500, 30 * 86400)
    launch = [(3000, 10, Q96, 0, False)] * len(assets)
    maximums = [0] * len(assets)
    deadline = run.deadline()
    prepare = data(PREPARE, params, launch, maximums, deadline, 0)
    receipt = run.safe("wallet-basket-prepare", [run.diamond], [prepare], case_target=run.diamond, case_data=prepare)
    topic = command("cast", "keccak", "PreparedBasketTokenDeployed(bytes32,uint256,address)")
    events = [row for row in receipt["logs"] if row["address"].lower() == run.diamond.lower()
              and row["topics"] and row["topics"][0] == topic]
    require(len(events) == 1, "missing wallet basket preparation event")
    preparation = events[0]["topics"][1]
    basket_id, token, finalized = run.call(
        run.diamond, "preparedBasketContracts(bytes32)(uint256,address,bool)", preparation)
    require(int(basket_id) == before and not finalized, "wallet basket preparation mismatch")
    finalize = data(FINALIZE, params, launch, maximums, deadline, preparation)
    run.safe("wallet-basket-finalize", [run.diamond], [finalize], case_target=run.diamond, case_data=finalize)
    require(run.call(run.diamond, "preparedBasketContracts(bytes32)(uint256,address,bool)", preparation)[2]
            and int(run.scalar(token, "totalSupply()(uint256)")) == 0, "wallet basket failed to finalize unseeded")
    return int(basket_id), token.lower()


def conversion(run, basket_id, token):
    zap = run.candidate["conversionZap"]
    key = pool_key(token, USDG, 0, 1, run.candidate["conversionHook"])
    pool = run.pool_id(key)
    create = data("createBasketConversionMarket(uint256,address,uint256,uint256)", basket_id, USDG, 0, run.deadline())
    receipt = run.safe("wallet-conversion-market", [run.diamond], [create], case_target=run.diamond, case_data=create)
    require(list(event_words(receipt, run.diamond, "BasketConversionMarketCreated(bytes32,uint256,address)",
                             [pool, hex(basket_id), USDG], 0)) == [[]], "wallet conversion market event drift")
    actual_key, actual_id, actual_basket, quote, active = run.scalar(
        run.diamond, "basketConversionMarket(bytes32)((" + KEY + ",uint256,address,address,bool))", pool)
    require([str(v).lower() for v in actual_key] == [str(v).lower() for v in key]
            and int(actual_id) == basket_id and actual_basket.lower() == token and quote.lower() == USDG and active,
            "wallet conversion binding mismatch")
    run.govern("wallet-zap-opt-in", "setBasketDistributor(uint256,address,bool)", basket_id, zap, True)
    run.govern("wallet-basket-fee-share", "setBasketMintRedemptionStakerShareBps(uint256,uint16)",
               basket_id, FEE_SHARE_BPS)
    return key, pool


def request(routes, deadline, buy):
    limit = 1_000_000 * QUOTE if buy else 0
    return (deadline, limit, pack_amounts_hex([limit] * len(routes)), "0x" + "00" * 32, routes)


def zap_data(pool, shares, receiver, params, buy):
    action = "buy" if buy else "sell"
    return data(action + "(bytes32,uint256,address," + REQUEST + ")", pool, shares, receiver, params)


def swap_step(key, input_asset, amount, hook_data):
    zero = key[0].lower() == input_asset.lower()
    return key, (zero, amount, PRICE_MIN if zero else PRICE_MAX), hook_data


def payloads(fixture, conversion_key, market_key, routes, shares, deadline):
    pool, token = fixture["conversionPool"], fixture["basket"]
    variants = {}
    for mode in ("buy", "sell", "premium"):
        buy = mode != "sell"
        req = request(routes, deadline, buy)
        encoded = command("cast", "abi-encode", "f(" + REQUEST + ")", abi(req))
        step = swap_step(conversion_key, USDG if buy else token, shares if buy else -shares, encoded)
        steps = [step, swap_step(market_key, token, -shares, "0x")] if mode == "premium" else [step]
        maximum = 0 if mode == "premium" else 1_000_000 * QUOTE
        bounds = (maximum, 0 if mode == "buy" else 1, shares if mode == "buy" else 0, deadline)
        variants[mode] = dict(mode=mode, zapData=zap_data(pool, shares, BUYER, req, buy),
                              hookData=data(EXECUTE, pool, steps, 0 if buy else shares, bounds))
    return variants


def secondary_market(run, holder, token, conversion_pool, routes):
    zap = run.candidate["conversionZap"]
    router = run.candidate["router"]
    quote_before = balance(run, USDG, holder)
    run.send("wallet-secondary-price-buy", zap,
             zap_data(conversion_pool, 10 * SHARE, holder, request(routes, run.deadline(), True), True),
             sender=holder)
    cost = quote_before - balance(run, USDG, holder)
    require(cost > 0, "cannot price wallet secondary market")
    # The interface accepts B-per-A and inverts the price when currency ordering differs.
    price = 2 * cost // 10
    sqrt_price = isqrt((price << 192) // SHARE)
    create = data("createBasketMarket(" + MARKET + ")",
                  (token, USDG, 500, 10, sqrt_price, 0, run.deadline(), False))
    receipt = run.safe("wallet-secondary-market", [run.diamond], [create], case_target=run.diamond, case_data=create)
    key = pool_key(token, USDG, 500, 10, run.candidate["basketHook"])
    market = run.pool_id(key)
    require(list(event_words(receipt, run.diamond, "BasketMarketCreated(bytes32,address,address,uint256)",
                             [market, run.owner, key[4]], 1)) == [[0]], "wallet secondary market event drift")
    pool_price = int(run.call(run.state_view, "getSlot0(bytes32)(uint160,int24,uint24,uint24)", market)[0])
    # Bound the full-range token requirement conservatively.
    liquidity = SECONDARY_LIQUIDITY
    required = (
        liquidity * Q96 // pool_price if key[0].lower() == token else liquidity * pool_price // Q96
    ) + 1
    shares = max(required + 100 * SHARE - balance(run, token, holder), 0)
    if shares:
        run.send("wallet-secondary-inventory-buy", zap,
                 zap_data(conversion_pool, shares, holder, request(routes, run.deadline(), True), True),
                 sender=holder)
    for asset in (USDG, token):
        run.approve(asset, router, sender=holder)
    run.send("wallet-secondary-liquidity", router, data(RUN, key, 1, liquidity, True, 0), sender=holder)
    require(int(run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", market)) == liquidity,
            "wallet secondary liquidity mismatch")
    return key, market, cost


def prepare(run, output: Path) -> dict:
    """Return the live premium fixture and single-leg buy/sell calldata variants."""
    output.mkdir(parents=True, exist_ok=True)
    routes, pools, fork_liquidity = routes_from_fork(run)
    assets = [path[0][1] for path in routes]
    liquidity = list(fork_liquidity)
    supplemental_liquidity = []
    if run.fork_block == HISTORICAL_PIN:
        index = assets.index(QQQ)
        depth = provision_historical_qqq(run, routes[index])
        liquidity[index] = depth["activeLiquidityAfterTopUp"]
        filename = "historical-qqq-depth.json"
        save(output / filename, depth)
        supplemental_liquidity.append(dict(
            poolId=depth["poolId"], addedLiquidity=depth["addedLiquidity"],
            transactionHash=depth["transactionHash"], fundingEvidenceFile=filename))
    basket_id, token = create_basket(run, assets)
    conversion_key, conversion_pool = conversion(run, basket_id, token)
    holder = run.alice.lower()
    zap, router = run.candidate["conversionZap"], run.candidate["conversionRouter"]
    funding = {}
    for wallet, amount in ((holder, 100_000 * QUOTE), (BUYER, 10_000 * QUOTE)):
        run.rpc("anvil_setBalance", [wallet, hex(100 * SHARE)])
        funding[wallet] = fund_quote(run, wallet, amount)
        try:
            for asset, spender in ((USDG, zap), (USDG, router), (token, zap), (token, run.diamond)):
                run.approve(asset, spender, sender=wallet)
        finally:
            if wallet == BUYER:
                run.rpc("anvil_stopImpersonatingAccount", [wallet])
    market_key, market, price_sample = secondary_market(run, holder, token, conversion_pool, routes)
    ledger = run.reward_ledger(token)
    supply = int(run.scalar(token, "totalSupply()(uint256)"))
    require(int(run.scalar(ledger, "effectiveEligibleShares()(uint256)")) == 0,
            "wallet fixture must begin before holder eligibility")
    require(int(run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", conversion_pool)) == 0,
            "conversion market was seeded with liquidity")
    require(balance(run, token, holder) + balance(run, token, run.pool_manager) == supply,
            "wallet fixture supply escaped the model")
    fixture = dict(core=run.diamond, basket=token, basketId=basket_id, rewardLedger=ledger,
                   holder=holder, buyer=BUYER, quote=USDG, poolManager=run.pool_manager,
                   zap=zap, hook=run.candidate["conversionHook"], router=router,
                   marketRouter=run.candidate["router"], gaugePool=market, conversionPool=conversion_pool,
                   assets=assets, bundleAmounts=[BUNDLE] * len(assets), seedSupply=supply,
                   underlyingPools=pools, underlyingActiveLiquidity=liquidity,
                   underlyingActiveLiquidityAtFork=fork_liquidity, supplementalLiquidity=supplemental_liquidity,
                   routeLengths=[1] * len(assets),
                   basketFeeStakerShareBps=FEE_SHARE_BPS, secondaryActiveLiquidity=SECONDARY_LIQUIDITY,
                   blockTimestamp=int(run.rpc("eth_getBlockByNumber", ["latest", False])["timestamp"], 16),
                   targetQuoteNotional=TARGET_QUOTE)
    shares = 10 * SHARE * TARGET_QUOTE // price_sample
    variants = payloads(fixture, conversion_key, market_key, routes, shares, run.deadline())
    fixture.update(variants.pop("premium"), shares=shares, variants=variants)
    save(output / "quote-funding.json", funding)
    return fixture
