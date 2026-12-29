"""Integer refinement of wallet conversion with exact ERC-20 transfers.

Routes use the real PoolManager convention: positive credit, negative debt.
External market fills and available liquidity are assumptions. The model
checks their signed, exact endpoint amounts and does not constrain prices.
It tracks one arbitrary currency at a time, including quote/constituent
aliasing and currencies shared across routes. The proof uses induction for
up to four hops and up to sixteen unique constituent legs. The adapter
receiver is an external wallet; deliberately selected system recipients,
malicious tokens/hooks, and routed arbitrage are outside this refinement.
"""

import z3 as z

from obligations import finish, obligation


MAX_UINT = 2**256 - 1
MAX_INT128 = 2**127 - 1


def uint(*values):
    return z.And(*(z.And(value >= 0, value <= MAX_UINT) for value in values))


def lane(tracked, currency, value):
    return z.If(tracked == currency, value, 0)


def routes(buying):
    name, side = ("Buy", 1) if buying else ("Sell", -1)
    asset, quote, tracked, cursor, next_currency = z.Ints("asset quote tracked cursor nextCurrency")
    amount, current, following = z.Ints("constituentAmount currentAmount nextAmount")
    prefix, market, hops = z.Ints("prefixDelta marketPosition hops")

    # A prefix starts at the constituent in both directions. Exact output buys
    # work backwards through successive debts. Exact input sells consume the
    # previous credit. The opposite signed position is owed to the old markets.
    constituent = lane(tracked, asset, amount)
    at_cursor = lane(tracked, cursor, current)
    at_next = lane(tracked, next_currency, following)
    old_prefix = side * (constituent - at_cursor)
    obligation(
        f"conversion{name}HopStart",
        z.And(cursor == asset, current == amount, amount >= 0),
        old_prefix == 0,
        z.And(tracked == asset, amount > 0),
    )
    debit, credit = z.Ints("marketDebit marketCredit")
    fill = z.And(credit == current, following == debit) if buying else z.And(debit == current, following == credit)
    input_currency, output_currency = (next_currency, cursor) if buying else (cursor, next_currency)
    hop_delta = lane(tracked, output_currency, credit) - lane(tracked, input_currency, debit)
    obligation(
        f"conversion{name}HopStep",
        z.And(
            prefix == old_prefix,
            market + prefix == 0,
            hops >= 0,
            hops < 4,
            cursor != next_currency,
            fill,
            debit > 0,
            credit > 0,
            debit <= MAX_INT128 + (1 if buying else 0),  # returned buy debt may be int128.min
            credit <= MAX_INT128,
        ),
        z.And(
            prefix + hop_delta == side * (constituent - at_next),
            (market - hop_delta) + (prefix + hop_delta) == 0,
            z.Implies(z.And(tracked == cursor, cursor != asset), prefix + hop_delta == 0),
        ),
        z.And(hops == 3, tracked == cursor, asset != cursor, following != current, prefix != 0),
    )
    # With no hops, the quote constituent carries the input to the endpoint
    # unchanged. A zero amount bypasses each market regardless of route.
    obligation(
        f"conversion{name}HopIdentity",
        z.And(uint(amount), hops == 0, asset == quote, following == amount),
        constituent == lane(tracked, quote, following),
        z.And(tracked == quote, amount > 0),
    )
    obligation(
        f"conversion{name}HopZero",
        z.And(hops > 0, hops <= 4, amount == 0, following == amount),
        constituent == lane(tracked, quote, following),
        z.And(tracked == quote, asset != quote, hops == 4),
    )


def constituent_settlement(buying):
    name, side = ("Buy", 1) if buying else ("Sell", -1)
    asset, quote, tracked = z.Ints("asset quote tracked")
    amount, quote_amount = z.Ints("constituentAmount quoteAmount")
    manager, diamond, zap = z.Ints("managerBalance diamondBalance zapBalance")
    backing, reserved, fees, fee = z.Ints("backing reserved feeBooks primaryFee")
    route_delta = z.Int("routeDelta")

    arrival = lane(tracked, asset, amount)
    endpoint = lane(tracked, quote, quote_amount)
    principal = lane(tracked, asset, amount - side * fee)
    fee_delta = lane(tracked, asset, fee)
    # Take sends buy proceeds from the manager directly to Diamond custody.
    # Sell burns zap shares, redeems to the zap, then sync/transfer/settle uses
    # only the fresh receipt. Both transitions leave its opening floor intact.
    retained = zap if buying else (zap + arrival) - arrival
    diamond_after = diamond + side * arrival
    manager_after = manager - side * arrival
    backing_after = backing + side * principal
    fees_after = fees + fee_delta
    reserve_after = reserved + side * arrival
    obligation(
        f"conversion{name}ConstituentSettlement",
        z.And(
            uint(diamond, manager, zap, amount, quote_amount, fee, backing, reserved, fees),
            route_delta == side * (arrival - endpoint),
            amount - side * fee >= 0,
            backing + fees <= reserved,
            reserved <= diamond,
            uint(diamond_after, manager_after, backing_after, retained),
            uint(zap if buying else zap + arrival),
        ),
        z.And(
            route_delta - side * arrival == -side * endpoint,
            retained == zap,
            manager_after + diamond_after + retained == manager + diamond + zap,
            diamond_after - reserve_after == diamond - reserved,
            reserve_after - backing_after - fees_after == reserved - backing - fees,
            0 <= reserve_after,
            reserve_after <= diamond_after,
        ),
        z.And(asset == quote, tracked == asset, zap > 0, diamond > reserved, fee > 0, amount > fee),
    )


def fold_legs(buying):
    name, side = ("Buy", 1) if buying else ("Sell", -1)
    quote, tracked, count = z.Ints("quote tracked completedLegs")
    total, leg_quote, limit, settled = z.Ints("totalQuote legQuote compactLegLimit settledPrefixDelta")
    leg_delta = -side * lane(tracked, quote, leg_quote)
    limit_passed = leg_quote <= limit if buying else leg_quote >= limit
    obligation(
        f"conversion{name}LegFoldStart",
        z.And(count == 0, total == 0, settled == 0),
        z.And(settled == -side * lane(tracked, quote, total), uint(total)),
        quote == tracked,
    )
    obligation(
        f"conversion{name}LegFold",
        z.And(
            uint(total, leg_quote, limit, total + leg_quote),
            settled == -side * lane(tracked, quote, total),
            0 <= count,
            count < 16,
            limit_passed,
        ),
        z.And(
            settled + leg_delta == -side * lane(tracked, quote, total + leg_quote),
            total + leg_quote >= total,
            z.Implies(tracked != quote, settled + leg_delta == 0),
        ),
        z.And(count == 15, tracked == quote, total > 0, leg_quote > 0, leg_quote == limit),
    )


def currency_settlement(buying):
    name, side = ("Buy", 1) if buying else ("Sell", -1)
    tracked, quote = z.Ints("tracked quote")
    constituent = z.Bool("trackedIsConstituent")
    transfer, total_quote, delta = z.Ints("constituentTransfer totalQuote settledDelta")
    manager, diamond, wallet = z.Ints("managerBalance diamondBalance walletBalance")
    constituent_units = z.If(constituent, transfer, 0)
    quote_units = lane(tracked, quote, total_quote)

    # Use one opening manager balance, even if both terminal movements use
    # this currency. Transfers precede the final settle/take in production.
    manager_mid = manager - side * constituent_units
    manager_after = manager_mid + side * quote_units
    diamond_after = diamond + side * constituent_units
    wallet_after = wallet - side * quote_units
    obligation(
        f"conversion{name}CurrencySettlement",
        z.And(
            uint(transfer, total_quote, manager, diamond, wallet),
            uint(manager_mid, manager_after, diamond_after, wallet_after),
            total_quote <= MAX_INT128,
            delta == -side * quote_units,
        ),
        z.And(
            delta + side * quote_units == 0,
            manager_after + diamond_after + wallet_after == manager + diamond + wallet,
            z.Implies(z.And(tracked != quote, z.Not(constituent)), manager_after == manager),
            z.Implies(
                z.And(tracked == quote, constituent, total_quote > transfer),
                side * (manager_after - manager) > 0,
            ),
        ),
        z.And(tracked == quote, constituent, transfer > 0, total_quote > transfer),
    )


def wallet(buying):
    name, side = ("Buy", 1) if buying else ("Sell", -1)
    shares, supply, wallet_shares, zap_shares, locked = z.Ints("shares supply walletShares zapShares locked")
    wallet_quote, pm_quote, quote_total, limit = z.Ints("walletQuote managerQuote totalQuote compactAggregateLimit")
    wallet_allowance = z.Int("walletAllowance")
    delta, weight, inbound, outbound = z.Ints("managerDelta excludedWeight inbound outbound")
    excluded = z.Bool("zapExcluded")
    num_legs, first_leg_quote = z.Ints("numLegs firstLegQuote")
    asset_payment, vault, fees, fee_amount, manager_asset = z.Ints("assetPayment vault feeReserve fee managerAsset")
    transfer = quote_total if buying else shares
    allowance_after = z.If(wallet_allowance == MAX_UINT, MAX_UINT, wallet_allowance - transfer)
    quote_after = wallet_quote - side * quote_total
    pm_after = pm_quote + side * quote_total
    shares_after = wallet_shares + side * shares
    supply_after = supply + side * shares
    zap_after = zap_shares if buying else (zap_shares + shares) - shares

    weight_after_pull = weight if buying else weight + z.If(excluded, 0, shares)
    weight_after_burn = weight_after_pull if buying else weight_after_pull - z.If(excluded, 0, shares)
    satisfied = quote_total <= limit if buying else quote_total >= limit
    funds = z.And(wallet_allowance >= transfer, wallet_quote >= quote_total) if buying else (
        z.And(wallet_allowance >= transfer, wallet_shares - locked >= shares)
    )
    before = z.And(
        uint(
            supply, wallet_shares, zap_shares, locked, wallet_quote, pm_quote, quote_total, limit,
            wallet_allowance, inbound, outbound, asset_payment, vault, fees, fee_amount,
            manager_asset,
        ),
        0 < shares,
        shares <= MAX_INT128,
        quote_total <= MAX_INT128,  # PoolManager settle/take narrows to signed int128
        locked <= wallet_shares,
        wallet_shares + zap_shares <= supply,
        delta == -side * quote_total,
        weight == 0,
        excluded,
        1 <= num_legs,
        num_legs <= 16,
        0 <= first_leg_quote,
        first_leg_quote <= quote_total,
        uint(vault + side * asset_payment - fee_amount, fees + fee_amount, manager_asset - side * asset_payment),
        uint(shares_after, supply_after, zap_shares if buying else zap_shares + shares),
        funds,
    )
    terminal = z.And(
        delta + side * quote_total == 0,
        quote_after + pm_after == wallet_quote + pm_quote,
        shares_after - wallet_shares == supply_after - supply,
        shares_after + zap_after <= supply_after,
        zap_after == zap_shares,
        weight_after_pull == 0,
        weight_after_burn == 0,
        allowance_after <= wallet_allowance,
        z.Implies(z.And(wallet_allowance != MAX_UINT, wallet_allowance == transfer), allowance_after == 0),
    )
    witness = z.And(num_legs == 2, first_leg_quote > 0, quote_total > first_leg_quote, zap_shares > 0, fee_amount > 0)
    obligation(
        f"conversion{name}WalletSettlement",
        z.And(before, satisfied, uint(quote_after, pm_after)),
        terminal,
        z.And(witness, wallet_allowance == transfer, limit == quote_total, inbound == 0, outbound == 0),
    )
    obligation(
        f"conversion{name}ExistingAllowance",
        z.And(before, satisfied, uint(quote_after, pm_after)),
        z.And(
            z.Implies(wallet_allowance == MAX_UINT, allowance_after == wallet_allowance),
            z.Implies(wallet_allowance != MAX_UINT, allowance_after + transfer == wallet_allowance),
        ),
        z.And(witness, wallet_allowance == MAX_UINT),
    )

    # The aggregate bound runs after the Diamond has minted or redeemed.
    # Track the tentative mutation with a journal. Its inverse represents EVM
    # rollback of the call frame, including the sell transferFrom and the
    # market deltas. The buy quote pull and sell quote take have not run yet.
    tentative_allowance = wallet_allowance if buying else allowance_after
    journal_allowance = 0 if buying else z.If(wallet_allowance == MAX_UINT, 0, -transfer)
    pool_position = z.Int("poolPosition")
    price_before, price_after = z.Ints("marketPriceBefore marketPriceAfter")
    tentative = (
        wallet_quote, shares_after, supply_after, tentative_allowance,
        vault + side * asset_payment - fee_amount, fees + fee_amount, manager_asset - side * asset_payment,
        pool_position - delta, price_after, delta,
    )
    journal = (
        0, side * shares, side * shares, journal_allowance,
        side * asset_payment - fee_amount, fee_amount, -side * asset_payment,
        -delta, price_after - price_before, -side * quote_total,
    )
    opening = (
        wallet_quote, wallet_shares, supply, wallet_allowance, vault, fees, manager_asset,
        pool_position, price_before, 0,
    )
    obligation(
        f"conversion{name}LateLimitRollback",
        z.And(before, z.Not(satisfied), price_before > 0, price_after > 0),
        z.And(
            *(observed - change == original for observed, change, original in zip(tentative, journal, opening)),
            tentative[1] != opening[1],
        ),
        z.And(witness, wallet_allowance == transfer, price_after != price_before, asset_payment > 0),
    )


def conversion_grants(shares, buying, routed):
    # The v4 callback sender and active market have already been authenticated.
    inbound = z.If(z.Or(buying, routed), 0, shares)
    outbound = z.If(buying, shares, 0)
    return inbound, outbound


def routed_sell():
    shares, prefund, allowance, wallet, manager, hook, budget, outbound = z.Ints(
        "shares prefund diamondAllowance walletShares managerShares hookShares inbound outbound"
    )
    proceeds, quote, pm_quote, minimum = z.Ints("proceeds walletQuote managerQuote routerMinimum")
    system_weight, supply, locked = z.Ints("excludedWeight supply walletLocked")
    manager_excluded, hook_excluded = z.Bools("managerExcluded hookExcluded")
    weight_after_prefund = system_weight + z.If(manager_excluded, 0, prefund)
    weight_after_claim = weight_after_prefund - z.If(manager_excluded, 0, shares) + z.If(hook_excluded, 0, shares)
    weight_after_burn = weight_after_claim - z.If(hook_excluded, 0, shares)
    # The prefund grants and consumes the same inbound amount. The hook
    # authorizes a receiver-specific claim, takes and burns shares, and
    # adds no inbound budget for a sell by the configured router.
    allowance_after = z.If(allowance == MAX_UINT, allowance, allowance - prefund)
    sale_grant, sale_outbound_grant = conversion_grants(shares, buying=False, routed=True)
    inbound_after = budget + prefund - prefund + sale_grant
    outbound_after = outbound + sale_outbound_grant
    basket_delta = prefund - shares
    accepted = z.And(proceeds >= minimum, basket_delta >= 0)
    final_basket_pull = z.If(z.And(accepted, basket_delta < 0), -basket_delta, 0)
    manager_after = manager + prefund - shares
    quote_after, pm_quote_after = quote + proceeds, pm_quote - proceeds
    quote_delta_after = proceeds - (pm_quote - pm_quote_after)
    hook_after = hook + shares - shares
    claim = shares
    claim_after = claim - shares
    before = z.And(
        uint(shares, prefund, allowance, wallet, manager, hook, budget, outbound, proceeds, quote, pm_quote, minimum, locked, supply),
        shares > 0,
        shares <= MAX_INT128,
        prefund > 0,
        prefund <= MAX_INT128,
        wallet - locked >= prefund,
        allowance >= prefund,
        proceeds <= MAX_INT128,
        proceeds > 0,
        manager_excluded,
        hook_excluded,
        system_weight == 0,
        wallet + manager + hook <= supply,
        pm_quote >= proceeds,
        uint(manager + prefund, manager_after, hook + shares, budget + prefund, quote_after, pm_quote_after),
    )
    obligation(
        "conversionRoutedSellExactPrefund",
        z.And(before, prefund == shares, proceeds >= minimum),
        z.And(
            accepted,
            basket_delta == 0,
            final_basket_pull == 0,
            quote_delta_after == 0,
            quote_after - quote == pm_quote - pm_quote_after,
            manager_after == manager,
            hook_after == hook,
            claim_after == 0,
            wallet - prefund + manager_after + hook_after <= supply - shares,
            weight_after_prefund == 0,
            weight_after_claim == 0,
            weight_after_burn == 0,
            z.Implies(z.And(allowance != MAX_UINT, allowance == prefund), allowance_after == 0),
            inbound_after == budget,
            outbound_after == outbound,
        ),
        z.And(minimum == proceeds, allowance == prefund, budget == 0, outbound == 0, hook > 0, manager > 0),
    )
    # An over-prefund can be refunded only under independent outbound
    # authority. The routed sell grants neither directional permission.
    refund = prefund - shares
    obligation(
        "conversionRoutedSellPrefundRefund",
        z.And(before, prefund > shares, proceeds >= minimum),
        z.And(
            z.Implies(outbound_after >= refund, z.And(
                manager_after - refund == manager,
                wallet - prefund + refund == wallet - shares,
                basket_delta - refund == 0,
                outbound_after - refund < outbound,
                inbound_after == budget,
            )),
            z.Implies(outbound == 0, refund > outbound_after),
        ),
        z.And(allowance == prefund, outbound == refund, refund > 0),
    )
    obligation(
        "conversionRoutedSellPrefundRefundUnavailable",
        z.And(before, proceeds >= minimum, prefund > shares, outbound == 0),
        z.And(
            basket_delta > outbound_after,
            # Settlement aborts before the basket refund. Revert the staged
            # exact wallet pull and the preceding quote settlement.
            wallet - prefund + prefund == wallet,
            allowance_after + z.If(allowance == MAX_UINT, 0, prefund) == allowance,
            manager_after - (prefund - shares) == manager,
            quote_after - proceeds == quote,
            pm_quote_after + proceeds == pm_quote,
        ),
        z.And(allowance == prefund, budget == 0, proceeds == minimum, hook > 0),
    )
    obligation(
        "conversionRoutedSellQuoteLimitRollback",
        z.And(before, prefund == shares, proceeds < minimum),
        z.And(
            wallet - prefund + prefund == wallet,
            allowance_after + z.If(allowance == MAX_UINT, 0, prefund) == allowance,
            hook_after == hook,
            manager_after == manager,
            inbound_after == budget,
            outbound_after == outbound,
            proceeds + (0 - proceeds) == 0,
            claim_after == 0,
        ),
        z.And(allowance == prefund, budget == 0, outbound == 0, hook > 0, manager > 0),
    )
    # The exact claim can be funded by manager inventory before the router
    # checks the final delta. The bound still rejects the remaining basket debt.
    obligation(
        "conversionRoutedSellUnderprefundRollback",
        z.And(before, prefund < shares, proceeds >= minimum),
        z.And(
            basket_delta < 0,
            z.Not(accepted),
            final_basket_pull == 0,
            manager_after - basket_delta == manager,
            wallet - prefund + prefund == wallet,
            allowance_after + z.If(allowance == MAX_UINT, 0, prefund) == allowance,
            hook_after == hook,
            supply - shares + shares == supply,
            inbound_after == budget,
            outbound_after == outbound,
            claim_after == 0,
        ),
        z.And(
            prefund + 1 == shares, manager >= shares, wallet - locked >= shares,
            allowance >= shares, budget > 0, proceeds == minimum,
        ),
    )


def routed_sell_hook_budget():
    shares, prefund, other_delta, minimum = z.Ints("shares prefund otherBasketDelta minimumBasketOut")
    inbound, outbound, manager_shares = z.Ints("openingInbound openingOutbound managerSharesAtClaim")
    quote_bound_met = z.Bool("quoteBoundMet")
    # Opening budgets include permissions from steps preceding this sale.
    # The signed sum of other steps feeds the router's final basket bound.
    # Grants, transfers and refunds attributable to those steps are separate.
    inbound_grant, outbound_grant = conversion_grants(shares, buying=False, routed=True)
    final_delta = prefund + other_delta - shares
    accepted = z.And(quote_bound_met, final_delta >= 0, final_delta >= minimum)
    final_pull = z.If(z.And(accepted, final_delta < 0), -final_delta, 0)
    obligation(
        "conversionRoutedSellPreservesOpeningBudget",
        z.And(
            uint(shares, prefund, minimum, inbound, outbound, manager_shares),
            shares > 0,
            shares <= MAX_INT128,
            prefund <= MAX_INT128,
            other_delta >= -3 * (MAX_INT128 + 1),
            other_delta <= 3 * MAX_INT128,
            manager_shares >= shares,
        ),
        z.And(
            inbound + inbound_grant == inbound,
            outbound + outbound_grant == outbound,
            accepted == z.And(quote_bound_met, final_delta >= minimum),
            final_pull == 0,
        ),
        z.And(
            inbound > 0, outbound > 0, prefund > 0, prefund < shares,
            other_delta == shares - prefund, outbound >= other_delta,
            minimum == 0, accepted,
        ),
    )


def direct_settlement_permissions():
    shares, inbound, outbound = z.Ints("shares openingInbound openingOutbound")
    sender, router = z.Ints("v4Sender configuredRouter")
    is_router = sender == router
    guard = z.And(
        uint(shares, inbound, outbound, sender, router),
        shares > 0,
        shares <= MAX_INT128,
        sender > 0,
        sender < 2**160,
        router > 0,
        router < 2**160,
    )

    inbound_grant, outbound_grant = conversion_grants(shares, buying=False, routed=is_router)
    after_inbound = inbound + inbound_grant
    after_outbound = outbound + outbound_grant
    obligation(
        "conversionExternalSellSettlementPermission",
        z.And(guard, z.Not(is_router), uint(after_inbound, after_outbound)),
        z.And(
            inbound_grant == shares,
            outbound_grant == 0,
            after_inbound >= shares,
            after_inbound - shares == inbound,
            after_outbound == outbound,
        ),
        z.And(inbound == 0, outbound == 0, shares > 1),
    )

    inbound_grant, outbound_grant = conversion_grants(shares, buying=True, routed=is_router)
    after_inbound = inbound + inbound_grant
    after_outbound = outbound + outbound_grant
    obligation(
        "conversionBuySettlementPermission",
        z.And(guard, uint(after_inbound, after_outbound)),
        z.And(
            inbound_grant == 0,
            outbound_grant == shares,
            after_outbound >= shares,
            after_inbound == inbound,
            after_outbound - shares == outbound,
        ),
        z.And(is_router, inbound > 0, outbound == 0, shares > 1),
    )


for buy in (True, False):
    routes(buy)
    constituent_settlement(buy)
    fold_legs(buy)
    currency_settlement(buy)
    wallet(buy)
routed_sell()
routed_sell_hook_budget()
direct_settlement_permissions()
finish()
