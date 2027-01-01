"""Selective credit accounting with exact constituent and quote settlement.

The model assumes exact ERC-20 delivery, complete v4 fills and transaction
rollback on a failed leg. It tracks one asset across the selected and sibling
loan, and independently tracks fee, reward and unrelated reservations.
"""

import z3 as z

from obligations import finish, obligation


def positive(value):
    return z.If(value > 0, value, 0)


def healthy_books():
    backing, sibling, principal, entitlement, reward, fee, other, surplus = z.Ints(
        "backing sibling principal entitlement reward reserved_fee other_reservation surplus"
    )
    required, origination_fee, holder_part, staker_part = z.Ints(
        "required_backing origination_fee holder_part staker_part")
    reserved = positive(entitlement - sibling - principal)
    receivable = positive(sibling + principal - entitlement)
    opening = backing + reserved + reward + fee + other
    physical = opening + surplus
    good = z.And(backing >= 0, sibling > 0, principal >= 0, entitlement >= 0, reward >= 0,
                 fee >= 0, other >= 0, surplus >= 0, backing + receivable == required)
    funded = z.And(reward == 5, fee == 3, other == 29, surplus == 7, backing == 59,
                   sibling == 17, principal == 11, entitlement == 36)

    draw = z.Int("gross_draw")
    borrow_reserve = positive(entitlement - sibling - principal - draw)
    borrow_receivable = positive(sibling + principal + draw - entitlement)
    borrow_backing = backing + receivable - borrow_receivable
    orig_books = z.And(draw > 0, origination_fee >= 0, origination_fee < draw,
                      holder_part >= 0, staker_part >= 0, holder_part + staker_part <= origination_fee)
    borrow_total = borrow_backing + borrow_reserve + reward + fee + origination_fee + other
    obligation("quoteCreditBorrowBooks",
               z.And(good, orig_books, backing + receivable >= borrow_receivable),
               z.And(borrow_backing >= 0, borrow_backing + borrow_receivable == required,
                     physical - (draw - origination_fee) - borrow_total == surplus,
                     borrow_total == opening - (draw - origination_fee)),
               z.And(funded, draw == 20, origination_fee == 3, holder_part == 1, staker_part == 1))

    payment = z.Int("repay_actual_receipt")
    repay_reserve = positive(entitlement - sibling - principal + payment)
    repay_receivable = positive(sibling + principal - payment - entitlement)
    repay_backing = backing + receivable - repay_receivable
    repay_total = repay_backing + repay_reserve + reward + fee + other
    obligation("quoteCreditRepayBooks", z.And(good, payment > 0, payment <= principal),
               z.And(repay_backing + repay_receivable == required, repay_total == opening + payment,
                     physical + payment - repay_total == surplus),
               z.And(funded, payment == 7))
    obligation("quoteCreditBorrowRepayMixed",
               z.And(good, orig_books, payment == draw, backing + receivable >= borrow_receivable),
               z.And(borrow_backing + borrow_receivable - receivable == backing,
                     borrow_total + payment == opening + origination_fee,
                     physical - (draw - origination_fee) + payment == physical + origination_fee),
               z.And(funded, draw == 20, origination_fee == 3, holder_part == 1, staker_part == 1))

    extension, direct_receipt = z.Ints("extension_fee direct_fee_receipt")
    holders, stakers = z.Bools("extension_holders extension_stakers")
    quote_holder = z.If(holders, extension * 4500 / 10_000, 0)
    quote_staker = z.If(stakers, extension * 4500 / 10_000, 0)
    direct_holder = z.If(holders, direct_receipt * 4500 / 10_000, 0)
    direct_staker = z.If(stakers, direct_receipt * 4500 / 10_000, 0)
    quote_treasury = extension - quote_holder - quote_staker
    direct_treasury = direct_receipt - direct_holder - direct_staker
    obligation("quoteCreditExtendBooks", z.And(good, extension >= 0, direct_receipt == extension),
               z.And(quote_holder == direct_holder, quote_staker == direct_staker,
                     quote_treasury == direct_treasury,
                     physical + extension == opening + quote_holder + quote_staker + quote_treasury + surplus),
               z.And(funded, extension == 11, holders, stakers))

    outstanding, route_cost, prefix = z.Ints("impaired_outstanding route_cost prefix")
    frozen = positive(entitlement - outstanding)
    obligation("quoteCreditRepayImpairedWriteOff",
               z.And(good, outstanding == principal + sibling, payment == 0, route_cost > 0, prefix > 0),
               z.And(outstanding - principal == sibling, physical + payment == physical,
                     positive(entitlement - sibling - principal) == frozen),
               z.And(funded, route_cost == 13, prefix == 21))

    fee_rate, fee_basis = z.Ints("extension_rate extension_basis")
    for operation, amount, guard in (
        ("Repay", payment, z.And(payment == 0, principal > 0)),
        ("Extend", (fee_basis * fee_rate + 9_999) / 10_000, z.And(fee_rate == 0, fee_basis == principal)),
    ):
        route_debit = z.If(amount == 0, 0, route_cost)
        obligation(f"quoteCreditZero{operation}Payment",
                   z.And(good, guard, route_cost > 0, prefix > 0),
                   z.And(amount == 0, prefix + route_debit == prefix, physical + amount == physical),
                   z.And(funded, route_cost == 13, prefix == 21))


def loan_frames():
    balance, payer_balance, quote, payer_quote, borrower_quote = z.Ints(
        "borrower_balance payer_balance quote_out payer_quote borrower_quote"
    )
    first_lock, second_lock, next_first = z.Ints("first_lock second_lock next_first")
    before = z.If(first_lock >= second_lock, first_lock, second_lock)
    after = z.If(next_first >= second_lock, next_first, second_lock)
    maturity, now, duration, sibling_maturity = z.Ints("maturity now duration sibling_maturity")
    solvent = z.And(balance >= before, first_lock >= 0, second_lock >= 0, next_first >= 0,
                    payer_balance >= 0, quote > 0, payer_quote >= quote, borrower_quote >= 0)
    witness = z.And(balance == 80, first_lock == 23, second_lock == 41,
                    payer_balance == 18, payer_quote == 89, borrower_quote == 37, quote == 13)
    obligation("quoteCreditBorrowerReceivesAndLocks",
               z.And(solvent, next_first >= first_lock, after <= balance),
               z.And(after >= before, balance - after >= 0, after >= second_lock,
                     borrower_quote + quote - borrower_quote == quote),
               z.And(witness, next_first == 50))
    obligation("quoteCreditThirdPartyRepayFrame",
               z.And(solvent, next_first <= first_lock),
               z.And(after <= before, after >= second_lock, balance - after >= balance - before,
                     payer_quote - quote >= 0),
               z.And(witness, next_first == 11))
    obligation("quoteCreditExtendMaturity",
               z.And(solvent, now >= 0, now <= maturity, duration > 0, maturity + duration < 2**40,
                     sibling_maturity >= 0),
               z.And(maturity + duration > maturity, now < maturity + duration,
                     maturity + duration <= 2**40 - 1),
               z.And(witness, now == maturity, duration == 30, maturity == 90, sibling_maturity == 160))

    required, entitlement, delta, cap, limit = z.Ints("required entitlement delta cap limit")
    usage = positive(entitlement - required) - positive(entitlement - required - delta)
    consent = z.And(required >= 0, entitlement >= 0, delta >= 0, cap >= 0, limit >= 0)
    obligation("quoteCreditReleasedBackingUsage", consent,
               z.And(usage >= 0, usage <= delta, usage <= positive(entitlement - required)),
               z.And(required == 50_000, entitlement == 80_000, delta == 10_000))
    obligation("quoteCreditUnchangedLockStillNeedsConsent",
               z.And(solvent, consent, after == before, after <= limit, entitlement >= required + delta,
                     delta > 0, cap == delta - 1),
               usage > cap,
               z.And(witness, next_first == 31, limit == 41, required == 50_000,
                     entitlement == 80_000, delta == 10_000))
    obligation("quoteCreditOmittedConsent", z.And(consent, cap == 0, usage <= cap),
               positive(entitlement - required - delta) == positive(entitlement - required),
               z.And(entitlement == 4, required == 8, delta == 3))


def conversion_folds():
    index, count, aggregate, prefix, amount, routed, route_limit, request_limit = z.Ints(
        "index count aggregate previous_total constituent route_quote route_limit request_limit"
    )
    identity = z.Bool("quote_constituent")
    transfer = z.If(amount == 0, 0, z.If(identity, amount, routed))
    fold = z.And(count >= 1, count <= 16, index >= 0, index < count, prefix >= 0,
                 amount >= 0, routed >= 0, route_limit >= 0, request_limit >= 0,
                 aggregate == prefix + transfer)
    witness = z.And(index == 1, count == 2, prefix == 13, amount == 7, routed == 9)
    obligation(
        "quoteCreditZeroHopIdentity",
        z.And(fold, identity),
        z.And(aggregate - prefix == amount, aggregate >= prefix),
        z.And(witness, amount > 0, routed != amount),
    )
    obligation(
        "quoteCreditSkippedLeg",
        z.And(fold, amount == 0, route_limit == 0),
        z.And(transfer == 0, aggregate == prefix),
        z.And(index == 1, count == 2, prefix == 13, routed == 9, z.Not(identity)),
    )
    prefix_limits = z.Int("prefix_leg_limits")
    obligation(
        "quoteCreditBoundFoldBase",
        z.And(fold, index == 0, prefix == 0, prefix_limits == 0),
        z.And(aggregate <= prefix_limits + route_limit, aggregate >= prefix_limits + route_limit)
        == (transfer == route_limit),
        z.And(count == 1, identity, amount == 7, route_limit == 7),
    )
    obligation(
        "quoteCreditBuyBound",
        z.And(fold, prefix_limits >= prefix, transfer <= route_limit, aggregate <= request_limit),
        z.And(aggregate <= prefix_limits + route_limit, prefix <= request_limit,
              aggregate - prefix <= route_limit, aggregate >= transfer),
        z.And(witness, z.Not(identity), request_limit == 22, route_limit == 9, prefix_limits == 14),
    )
    obligation(
        "quoteCreditSellBound",
        z.And(fold, prefix >= prefix_limits, prefix_limits >= 0,
              transfer >= route_limit, aggregate >= request_limit),
        z.And(aggregate >= prefix_limits + route_limit, aggregate - prefix >= route_limit,
              aggregate >= transfer, aggregate >= route_limit),
        z.And(witness, identity, request_limit == 20, route_limit == 7, prefix_limits == 12),
    )

    # Constituent delivery and zap inventory frame. Required physical transfers
    # are separate from quote pricing. Zero residual is relative to opening
    # inventory, so the same relation covers unsolicited token donations.
    inventory, holder, received, sent = z.Ints("zap_inventory diamond_holdings received sent")
    settlement = z.And(fold, inventory > 0, holder >= 0, received == amount, sent == amount)
    for direction, sign in (("Buy", 1), ("Sell", -1)):
        market = z.Int("market_holdings")
        inventory_after = inventory + received - sent
        holder_after = holder + sign * sent
        market_after = market - sign * received
        obligation(
            f"quoteCredit{direction}InventoryFrame",
            z.And(settlement, market >= amount, holder >= amount),
            z.And(inventory_after == inventory, holder_after + market_after == holder + market,
                  holder_after - holder == sign * amount),
            z.And(witness, inventory == 4, holder == 21, market == 32,
                  identity if direction == "Buy" else z.Not(identity)),
        )


if __name__ == "__main__":
    healthy_books()
    loan_frames()
    conversion_folds()
    finish()
