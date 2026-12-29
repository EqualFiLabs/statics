"""Basket-hook and primary redemption settlement at successful call boundaries.

Pricing uses the signed v4 delta convention. LP fills, checked additions,
authenticated claim issuance/burning and exact token transfers are external
assumptions. Algebra over reals covers integer products. Integer rounding and
accounting use separate Euclidean and transition rules. A holder capacity is the
maximum currently admissible amount, or zero if the asset is unavailable or
there is no eligible supply. The ledger arithmetic is covered in accrual.py.
"""

import z3 as z

from obligations import finish, obligation


PIPS = 1_000_000
BPS = 10_000
CREATOR_BPS = 500
MAX_COMBINED_PIPS = 20_000
MAX_TIP_BPS = 2_000
SCALE = 10**18


def pricing_rules():
    amount, rate, other_rate, product = z.Reals("amount rate other_rate product")
    configured = z.And(rate >= 0, other_rate >= 0, rate + other_rate <= MAX_COMBINED_PIPS)
    obligation(
        "swapFeeRateProductBounds",
        z.And(configured, amount >= 0, product == amount * rate),
        z.And(product >= 0, product <= amount * MAX_COMBINED_PIPS, rate < PIPS),
        z.And(amount == 217, rate == 12_713, other_rate == 7_287),
    )

    # _chargeSpecifiedLeg charges the gross request for exact input. With a
    # complete fill the raw PoolManager delta excludes the hook's input fee.
    gross, numerator = z.Ints("gross gross_fee_numerator")
    charge = (numerator + PIPS - 1) / PIPS
    pool_input = gross - charge
    obligation(
        "swapExactInputFeeAndFill",
        z.And(gross > 0, numerator >= 0, numerator <= gross * MAX_COMBINED_PIPS),
        z.And(
            charge >= 0, pool_input >= 0,
            -pool_input - charge == -gross,
            (charge - 1) * PIPS < numerator, numerator <= charge * PIPS,
            z.Implies(numerator > 0, charge > 0),
        ),
        z.And(gross == 217, numerator == 217 * 251, pool_input > 0, numerator % PIPS != 0),
    )

    # For exact output, gross up by the complement of the configured rate.
    # Multiplying the gross by that complement gives the unreduced net target
    # plus precisely the fee's excess rounding numerator.
    net, fee, denominator = z.Reals("net fee denominator")
    obligation(
        "swapExactOutputFeeProduct",
        z.And(configured, net > 0, denominator == PIPS - rate, product == net * rate, fee >= 0),
        z.And(
            denominator > 0,
            (net + fee) * denominator - net * PIPS == fee * denominator - product,
            (net + fee - 1) * denominator - net * PIPS == (fee - 1) * denominator - product,
        ),
        z.And(net == 217, rate == 713, other_rate == 251, fee == 1),
    )

    # An integer ceiling is characterized by these consecutive multiples.
    # Prove the gross amount's minimality over the real relaxation of the
    # integer operands and quotient, using the actual fee rate and product.
    charge_product = fee * denominator
    excess = charge_product - product
    gross_net_numerator = (net + fee) * denominator
    obligation(
        "swapExactOutputMinimumGross",
        z.And(
            configured, net > 0, fee >= 0, denominator == PIPS - rate, product == net * rate,
            charge_product - denominator < product, product <= charge_product,
        ),
        z.And(
            excess >= 0, excess < denominator,
            gross_net_numerator >= net * PIPS,
            gross_net_numerator - denominator < net * PIPS,
            z.Implies(rate > 0, fee > 0),
        ),
        z.And(net == 217, rate == 713, other_rate == 251, fee == 1, excess > 0),
    )

    # The hook subtracts the unspecified fee from the raw v4 delta after
    # pricing. Exact input thus yields net output, while exact output pays
    # gross input. Their complete-fill specified deltas use the opposite leg.
    requested, raw_other, specified_fee, other_fee = z.Ints("request raw_other specified_fee other_fee")
    exact_input = z.Bool("exact_input")
    raw_specified = z.If(exact_input, -requested, requested) + specified_fee
    signed_other = z.If(exact_input, raw_other, -raw_other)
    trader_specified = raw_specified - specified_fee
    trader_other = signed_other - other_fee
    guard = z.And(requested > 0, raw_other > 0, specified_fee >= 0, other_fee >= 0,
                  z.If(exact_input, z.And(specified_fee <= requested, other_fee <= raw_other), True))
    post = z.If(
        exact_input,
        z.And(trader_specified == -requested, trader_other >= 0, trader_other + other_fee == raw_other),
        z.And(trader_specified == requested, raw_specified == requested + specified_fee,
              -trader_other == raw_other + other_fee),
    )
    for name, direction in (("swapExactInputSignedSettlement", exact_input),
                            ("swapExactOutputSignedSettlement", z.Not(exact_input))):
        obligation(name, z.And(guard, direction), post,
                   z.And(requested > specified_fee, raw_other > other_fee, specified_fee > 0, other_fee > 0))


def allocation_rules():
    charged, pol, treasury, holder, staker, override = z.Reals("charged pol treasury holder staker override")
    activated, overridden = z.Bools("activated overridden")
    available = pol + treasury
    effective_pol = z.If(activated, z.If(overridden, z.If(override < available, override, available), pol), 0)
    total_products = charged * CREATOR_BPS + charged * effective_pol + charged * holder + charged * staker
    guard = z.And(
        charged >= 0, pol >= 0, treasury >= 0, holder >= 0, staker >= 0, override >= 0,
        available + holder + staker == BPS - CREATOR_BPS,
    )
    post = z.And(effective_pol >= 0, effective_pol <= available, total_products <= charged * BPS)
    for name, branch, expected_pol, sample_override in (
        ("swapAllocationPolDisabled", z.Not(activated), 0, 2_000),
        ("swapAllocationPolProfile", z.And(activated, z.Not(overridden)), pol, 2_000),
        ("swapAllocationPolOverride", z.And(activated, overridden, override <= available), override, 2_000),
        ("swapAllocationPolOverrideCapped", z.And(activated, overridden, override > available), available, 8_000),
    ):
        obligation(name, z.And(guard, branch), z.And(post, effective_pol == expected_pol),
                   z.And(charged == 10_037, pol == 1_701, treasury == 3_179, holder == 2_849,
                         staker == 1_771, override == sample_override))

    # Products are justified by the profile bound above. Each floor assigns
    # only its integral share, and the residual belongs to base treasury.
    charged, pol_product, holder_product, staker_product = z.Ints(
        "charged pol_product holder_product staker_product"
    )
    creator = charged * CREATOR_BPS / BPS
    products = (pol_product, holder_product, staker_product)
    slices = tuple(product / BPS for product in products)
    treasury = charged - creator - sum(slices)
    obligation(
        "swapAllocationRoundsToTreasury",
        z.And(charged >= 0, *(product >= 0 for product in products),
              charged * CREATOR_BPS + sum(products) <= charged * BPS),
        z.And(treasury >= 0, creator >= 0, *(value >= 0 for value in slices),
              BPS * treasury == charged * (BPS - CREATOR_BPS) - sum(products)
              + charged * CREATOR_BPS % BPS + sum(product % BPS for product in products)),
        z.And(charged == 10037, pol_product == 10037 * 1701,
              holder_product == 10037 * 2849, staker_product == 10037 * 1771),
    )


def fee_share_product_rule(name, max_rate, sample_rate):
    # Floor division by BPS gives q*BPS <= base*rate < (q+1)*BPS. The
    # product bound connects this exact configured fee to the integer
    # conservation rules, which need only the resulting one-sided bound.
    base, rate, product, quotient = z.Reals("fee_base fee_rate fee_product floor_quotient")
    obligation(
        name,
        z.And(base >= 0, rate >= 0, rate <= max_rate, product == base * rate,
              quotient * BPS <= product, product < (quotient + 1) * BPS),
        z.And(product >= 0, product <= base * BPS, quotient <= base,
              z.Implies(rate > 0, base - quotient >= base * (BPS - rate) / BPS)),
        z.And(base == 3_197, rate == sample_rate, quotient == 3_197 * sample_rate // BPS,
              quotient > 0, product > quotient * BPS),
    )


def distribution_rules():
    # One accrued swap leg in one currency is composed with earlier holder
    # claims for the same pool. Other POL/global/pool claims are framed by
    # the pre-existing claim inventory. The allocation rule above establishes
    # the nonnegative base treasury as a residual of the gross pricing fee.
    charged, pol, raw_holder, raw_staker, creator = z.Ints("charged pol raw_holder raw_staker creator")
    previous, prior_creator, prior_treasury, prior_fallback, unrelated = z.Ints(
        "prior_holder prior_creator prior_treasury prior_fallback unrelated_claims"
    )
    at_swap, at_collect, at_receipt = z.Ints("at_swap at_collect at_receipt")
    raw_treasury = charged - pol - raw_holder - raw_staker - creator
    accepts_staker = z.Bool("accepts_staker")

    swap_keep = z.If(previous + raw_holder <= at_swap, raw_holder, 0)
    pending_holder = previous + swap_keep
    swap_fallback = raw_holder - swap_keep
    staker = z.If(accepts_staker, raw_staker, 0)
    tip_base = raw_treasury + raw_staker - staker + prior_treasury - prior_fallback
    treasury_pending = tip_base + swap_fallback + prior_fallback
    # The public swap materializes a manager claim for the charge. Collection
    # burns the distribution's claim, leaving the independently drawn buckets.
    materialized = previous + prior_creator + prior_treasury + unrelated + charged
    collection_holder = z.If(pending_holder <= at_collect, pending_holder, 0)
    collection_fallback = pending_holder - collection_holder
    excluded_from_tip = prior_fallback + swap_fallback + collection_fallback
    treasury_draw = treasury_pending + collection_fallback
    credited_creator = creator + prior_creator
    burned = credited_creator + collection_holder + treasury_draw
    remaining_claim = materialized - burned

    tip_product = z.Int("tip_product")
    tip = tip_product / BPS
    credited_holder = z.If(collection_holder <= at_receipt, collection_holder, 0)
    treasury_credit = treasury_draw - tip + collection_holder - credited_holder
    shared_fee_reserve = burned - tip - credited_holder
    guard = z.And(
        charged > 0, pol >= 0, raw_holder >= 0, raw_staker >= 0, creator >= 0, raw_treasury >= 0,
        previous >= 0, prior_creator >= 0, prior_treasury >= prior_fallback, prior_fallback >= 0, unrelated >= 0,
        at_swap >= 0, at_collect >= 0, at_receipt >= 0,
        tip_product >= 0, tip_product <= (treasury_draw - excluded_from_tip) * BPS,
    )
    post = z.And(
        remaining_claim == unrelated + pol + staker,
        treasury_credit >= prior_fallback + raw_holder + previous - credited_holder,
        tip >= 0, tip <= tip_base, shared_fee_reserve == credited_creator + treasury_credit,
        credited_holder >= 0, credited_holder <= pending_holder,
        materialized == remaining_claim + credited_holder + shared_fee_reserve + tip,
        # No portion of the holder fallback is in the maintenance tip base.
        treasury_draw - excluded_from_tip == tip_base,
    )
    fee_share_product_rule("swapMaintenanceTipProductBound", MAX_TIP_BPS, 1_937)
    receipt = z.And(
        charged == 10_037, pol == 10_037 * 1_701 // BPS, raw_holder == 10_037 * 2_849 // BPS,
        raw_staker == 10_037 * 1_771 // BPS, creator == 10_037 * CREATOR_BPS // BPS,
        prior_creator == 7, prior_treasury == 40, prior_fallback == 9, unrelated == 13,
        tip_product == z.If(accepts_staker, 3_224, 5_001) * 1_937,
    )
    obligation(
        "swapCollectionConservesAllTimingCombinations",
        guard,
        post,
        z.And(receipt, previous == 41, at_swap == previous, at_collect < previous, at_receipt > previous,
              swap_fallback > 0, collection_fallback > 0, tip > 0),
    )

    # Compose a real rate and configured split with all capacity transitions.
    # The two fixed policy examples permit exact integer division by constants
    # across the successful raw amount range. The preceding rules quantify
    # over arbitrary configured rates and profile products independently.
    order_amount = z.Int("order_amount")
    exact_input = z.Bool("exact_input")
    priced = z.If(exact_input, (order_amount * 251 + PIPS - 1) / PIPS,
                 (order_amount * 713 + PIPS - 713 - 1) / (PIPS - 713))
    joined = (
        (charged, priced),
        (pol, priced * 1_701 / BPS),
        (raw_holder, priced * 2_849 / BPS),
        (raw_staker, priced * 1_771 / BPS),
        (creator, priced * CREATOR_BPS / BPS),
    )
    joined_tip_base = z.substitute(tip_base, *joined)
    joined_guard = z.substitute(guard, *joined, (tip_product, joined_tip_base * 1_937))
    joined_post = z.substitute(post, *joined, (tip_product, joined_tip_base * 1_937))
    obligation(
        "swapPricingThroughCollection",
        z.And(order_amount > 0, order_amount <= 2**126, joined_guard),
        z.And(joined_post, z.substitute(
            materialized - (previous + prior_creator + prior_treasury + unrelated) == charged, *joined
        )),
        z.And(
            exact_input, order_amount == 39_987_123, previous == 0,
            prior_creator == 0, prior_treasury == 0, prior_fallback == 0, unrelated == 0,
            accepts_staker, at_swap == 2_859, at_collect == 1, at_receipt == 2_859,
            priced == 10_037, (order_amount * 251) % PIPS != 0,
            z.substitute(collection_fallback, *joined) == 2_859, joined_tip_base == 3_193,
        ),
    )

    for name, branch, outcome, witness in (
        ("swapCollectionKeepsHolderAndGlobal",
         z.And(accepts_staker, previous + raw_holder <= at_swap, previous + raw_holder <= at_collect,
               previous + raw_holder <= at_receipt),
         z.And(credited_holder == previous + raw_holder, remaining_claim == unrelated + pol + raw_staker),
         previous == 41),
        ("swapCollectionZeroEligibility",
         z.And(at_swap == 0, raw_holder > 0, previous == 0, at_collect > raw_holder, z.Not(accepts_staker)),
         z.And(credited_holder == 0, excluded_from_tip == prior_fallback + raw_holder,
               remaining_claim == unrelated + pol),
         previous == 0),
        ("swapCollectionChecksAggregateCapacity",
         z.And(previous > 0, raw_holder <= at_swap, at_swap < previous + raw_holder,
               at_collect >= previous, at_receipt >= previous),
         z.And(credited_holder == previous, excluded_from_tip == prior_fallback + raw_holder),
         previous == 41),
        ("swapCollectionLosesEligibility",
         z.And(previous + raw_holder <= at_swap, at_collect == 0, at_receipt > previous + raw_holder),
         z.And(credited_holder == 0, excluded_from_tip == prior_fallback + previous + raw_holder),
         previous == 41),
        ("swapCollectionLosesCapacity",
         z.And(previous + raw_holder <= at_swap, at_collect > 0, at_collect < previous + raw_holder),
         z.And(credited_holder == 0, excluded_from_tip == prior_fallback + previous + raw_holder),
         previous == 41),
        ("swapCollectionReceiptRecheck",
         z.And(previous + raw_holder <= at_swap, at_collect >= previous + raw_holder,
               at_receipt < previous + raw_holder),
         z.And(credited_holder == 0, excluded_from_tip == prior_fallback,
               treasury_credit == treasury_draw - tip + previous + raw_holder),
         previous == 41),
    ):
        obligation(name, z.And(guard, branch), z.And(post, outcome), z.And(receipt, witness, tip > 0))

    # BasketToken cash receipt and subsequent actual debits. A positive
    # payout credits a wallet's pending shares, leaving its mature reward
    # weight unchanged at payout. Custody/PoolManager remain excluded.
    gross, tip, held, creator, treasury, paid = z.Ints("gross tip holder creator treasury paid")
    manager, diamond, user, mature, pending = z.Ints("manager diamond user mature pending")
    before = manager + diamond + user
    after = (manager - gross) + (diamond + gross - tip - creator - treasury - paid) + (user + tip + creator + treasury + paid)
    obligation(
        "swapBasketTokenPayment",
        z.And(
            tip >= 0, held >= 0, creator >= 0, treasury >= 0, paid >= 0, paid <= held,
            gross == tip + held + creator + treasury, manager >= gross, diamond >= 0,
            mature >= 0, pending >= 0, user == mature + pending,
        ),
        z.And(after == before, diamond + gross - tip - creator - treasury - paid == diamond + held - paid,
              user + tip + creator + treasury + paid == mature + (pending + tip + creator + treasury + paid)),
        z.And(tip > 0, paid > 0, paid < held, creator > 0, treasury > 0, mature > 0, pending > 0),
    )


def redemption_rules():
    # Underlying amount products for backingAtSupply and convertFeeShares.
    bundle, supply, redeem, fee_shares = z.Reals("bundle supply redeem fee_shares")
    obligation(
        "redemptionBackingProductBound",
        z.And(bundle > 0, redeem > 0, redeem <= supply, fee_shares >= 0),
        z.And(
            bundle * (supply - redeem) >= 0, bundle * (supply - redeem) <= bundle * supply,
            bundle * supply - bundle * (supply - redeem) == bundle * redeem,
            z.Implies(fee_shares > redeem, bundle * fee_shares > bundle * redeem),
        ),
        z.And(bundle == 2 * SCALE, supply == 10, redeem == 1, fee_shares == 2),
    )

    fee_share_product_rule("redemptionHolderProductBound", BPS, 5_000)
    pre, after, fee_product, holder_product = z.Ints(
        "backing_product post_backing_product fee_shares_product holder_product"
    )
    old_backing = (pre + SCALE - 1) / SCALE
    new_backing = (after + SCALE - 1) / SCALE
    released = old_backing - new_backing
    fee = (fee_product + SCALE - 1) / SCALE
    payout = z.If(fee < released, released - fee, 0)
    gross_fee = released - payout
    funded = z.Bool("holder_funding_available")
    holder = z.If(funded, holder_product / BPS, 0)
    treasury = gross_fee - holder
    guard = z.And(
        pre >= after, after >= 0, fee_product >= 0, holder_product >= 0, holder_product <= gross_fee * BPS,
    )
    post = z.And(
        released >= 0, payout >= 0, holder >= 0, treasury >= 0,
        gross_fee == z.If(fee < released, fee, released),
        old_backing == new_backing + payout + holder + treasury,
        z.Implies(z.Not(funded), treasury == gross_fee),
    )
    for name, branch in (
        ("redemptionFeeCappedAtProceeds", z.And(fee > released, released == 2, z.Not(funded))),
        ("redemptionFeeEqualToProceeds", z.And(fee == released, released == 2, funded)),
        ("redemptionFeeLeavesPositivePayout", z.And(fee < released, fee == 2, funded)),
    ):
        obligation(name, guard, post, z.And(branch, pre == 20 * SCALE, holder_product == gross_fee * 5000))


if __name__ == "__main__":
    pricing_rules()
    allocation_rules()
    distribution_rules()
    redemption_rules()
    finish()
