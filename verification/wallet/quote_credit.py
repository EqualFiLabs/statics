"""Composition of credit accounting with exact constituent settlement.

One healthy constituent tracks backing, aggregate principal, the selected loan's
principal and protocol reservations. A distinct loan and unrelated reservations
may already exist. Exact ERC-20 receipts, complete v4 fills, the origination
backing reduction and EVM atomicity are premises. The conversion fold models
actual quote paid or received, including the quote-constituent identity route.
"""

import z3 as z

from obligations import finish, obligation


def healthy_books():
    backing, sibling, principal, reward, fee, other, surplus = z.Ints(
        "backing sibling principal reward reserved_fee other_reservation surplus"
    )
    required, origination_fee = z.Ints("required_backing origination_fee")
    opening = backing + reward + fee + other
    held = opening + surplus
    good = z.And(backing >= 0, sibling > 0, principal >= 0, reward >= 0,
                 fee >= 0, other >= 0, surplus >= 0)
    funded = z.And(reward == 5, fee == 3, other == 29, surplus == 7,
                   sibling == 17, principal == 11)

    # Origination spends the full principal, but reclassifies the fee
    # underneath the share burn without transferring it out of custody.
    borrow_backing = backing - principal - origination_fee
    orig_holder, orig_staker = z.Ints("origination_holder origination_staker")
    orig_treasury = origination_fee - orig_holder - orig_staker
    orig_books = z.And(orig_holder >= 0, orig_staker >= 0, orig_treasury >= 0)
    borrow_reward = reward + orig_holder
    borrow_fees = fee + orig_staker + orig_treasury
    borrow_reserved = borrow_backing + borrow_reward + borrow_fees + other
    obligation(
        "quoteCreditBorrowBooks",
        z.And(good, orig_books, backing >= principal + origination_fee,
              backing + sibling == required),
        z.And(borrow_backing >= 0, borrow_backing + sibling + principal == required - origination_fee,
              held - principal - borrow_reserved == surplus, borrow_reserved == opening - principal),
        z.And(funded, backing == 59, origination_fee == 11, orig_holder == 4, orig_staker == 4),
    )

    # Both routes draw the same constituent amount from different payers.
    # The exact-receipt variant maps to direct repayment with an exact token.
    actual = z.Int("repay_actual_receipt")
    after_repay = backing + actual
    repay_reserved = after_repay + reward + fee + other
    obligation(
        "quoteCreditRepayBooks",
        z.And(good, backing + sibling + principal == required, actual == principal),
        z.And(after_repay + sibling == required, repay_reserved == opening + principal,
              held + actual - repay_reserved == surplus),
        z.And(funded, backing == 46),
    )

    obligation(
        "quoteCreditBorrowRepayMixed",
        z.And(good, orig_books, backing >= principal + origination_fee,
              backing + sibling == required, actual == principal),
        z.And(borrow_backing + actual == backing - origination_fee,
              borrow_backing + actual + sibling == required - origination_fee,
              held - principal + actual == held,
              borrow_reserved + actual == opening),
        z.And(funded, backing == 59, origination_fee == 11, orig_holder == 4, orig_staker == 4),
    )

    # Extension splits the entire measured fee receipt. For exact equal
    # receipts and the same eligible shares the two routes have the same books.
    extension, direct_receipt = z.Ints("extension_fee direct_fee_receipt")
    holder_bps, staker_bps = 4500, 4500
    holder_available, staker_available = z.Bools("extension_holders extension_stakers")
    quote_holder = z.If(holder_available, extension * holder_bps / 10_000, 0)
    quote_staker = z.If(staker_available, extension * staker_bps / 10_000, 0)
    direct_holder = z.If(holder_available, direct_receipt * holder_bps / 10_000, 0)
    direct_staker = z.If(staker_available, direct_receipt * staker_bps / 10_000, 0)
    quote_treasury = extension - quote_holder - quote_staker
    direct_treasury = direct_receipt - direct_holder - direct_staker
    quote_fee_book = fee + quote_treasury + quote_staker
    direct_fee_book = fee + direct_treasury + direct_staker
    obligation(
        "quoteCreditExtendBooks",
        z.And(good, backing + sibling + principal == required, extension >= 0, direct_receipt == extension),
        z.And(quote_fee_book == direct_fee_book, quote_holder == direct_holder,
              quote_staker == direct_staker, quote_treasury == direct_treasury,
              backing + sibling + principal == required,
              held + extension - (backing + reward + quote_holder + quote_fee_book + other) == surplus,
              quote_fee_book + quote_holder - fee == extension),
        z.And(funded, backing == 46, extension == 11, holder_available, staker_available),
    )

    # For an impaired constituent no receipt, transfer or reservation change
    # occurs. Closing removes only the selected loan's recorded principal.
    outstanding, quote_cost, route_cost, prefix = z.Ints("impaired_outstanding quote_cost route_cost prefix")
    impaired = z.Bool("impaired")
    required_receipt = z.If(impaired, 0, principal)
    cost = z.If(required_receipt == 0, 0, route_cost)
    after = backing + actual
    obligation(
        "quoteCreditRepayImpairedWriteOff",
        z.And(good, outstanding == principal + sibling, actual == required_receipt,
              quote_cost == prefix + cost, route_cost > 0, prefix > 0, impaired),
        z.And(outstanding - principal == sibling, after == backing, quote_cost == prefix,
              held + actual == held, after + reward + fee + other == opening),
        z.And(funded, backing == 46, route_cost == 13, prefix == 21),
    )

    # For zero principal or a zero extension rate the relevant payment has
    # a zero ceiling, no delivery and no debit even with a positive prefix.
    numerator, extension_rate = z.Ints("extension_numerator extension_rate")
    is_extension = z.Bool("extension_operation")
    required_fee = (numerator + 9_999) / 10_000
    zero_payment = z.If(is_extension, required_fee, principal)
    zero_cost = z.If(zero_payment == 0, 0, route_cost)
    for operation, guard in (
        ("Repay", z.And(z.Not(is_extension), principal == 0)),
        ("Extend", z.And(is_extension, extension_rate == 0, numerator == principal * extension_rate)),
    ):
        obligation(
            f"quoteCreditZero{operation}Payment",
            z.And(good, guard, route_cost > 0, prefix > 0, actual == zero_payment),
            z.And(actual == 0, prefix + zero_cost == prefix, held + actual == held),
            z.And(sibling == 17, backing == 46, route_cost == 13, prefix == 21,
                  principal == (11 if operation == "Extend" else 0)),
        )


def loan_frames():
    shares, selected, sibling, payer_lock, pending, spendable, fee = z.Ints(
        "borrower_shares selected_lock sibling_lock payer_lock pending spendable fee_shares"
    )
    quote, paid, payer_quote, borrower_quote = z.Ints("quote_out quote_in payer_quote borrower_quote")
    maturity, now, duration = z.Ints("maturity now duration")
    locked = selected + sibling
    funding = z.And(selected > 0, sibling > 0, payer_lock > 0, spendable >= 0,
                    shares == locked + spendable, pending >= 0, pending <= shares,
                    payer_quote >= paid, borrower_quote >= 0, quote > 0, paid > 0)
    example = z.And(shares == 80, selected == 23, sibling == 11, payer_lock == 3, pending == 7,
                    payer_quote == 89, borrower_quote == 37, quote == 13, paid == 15)
    new_collateral, requested, received = z.Ints("new_collateral requested_shares received_quote")
    post_shares = shares - fee
    post_lock = locked + new_collateral
    obligation(
        "quoteCreditBorrowerReceivesAndLocks",
        z.And(funding, fee > 0, requested > fee, new_collateral == requested - fee,
              requested <= spendable, received == borrower_quote + quote),
        z.And(post_shares >= post_lock, post_shares - post_lock == spendable - requested,
              post_lock - locked == new_collateral, received - borrower_quote == quote),
        z.And(example, fee == 4, requested == 17),
    )
    # Model a distinct payer. The selected borrower's spendability increases by
    # exactly this loan's lock and no existing recipient or payer lock moves.
    clear_borrower_lock = locked - selected
    obligation(
        "quoteCreditThirdPartyRepayFrame",
        funding,
        z.And(clear_borrower_lock == sibling, shares - clear_borrower_lock == spendable + selected,
              payer_quote - paid >= 0, payer_quote - (payer_quote - paid) == paid,
              clear_borrower_lock + payer_lock == sibling + payer_lock),
        example,
    )
    obligation(
        "quoteCreditExtendMaturity",
        z.And(funding, now >= 0, now <= maturity, duration > 0, maturity + duration < 2**40),
        z.And(maturity + duration > maturity, now < maturity + duration,
              shares - locked == spendable, maturity + duration <= 2**40 - 1),
        z.And(example, now == maturity, duration == 30, maturity == 90),
    )


def conversion_folds():
    index, count, aggregate, prefix, amount, routed, route_limit, request_limit = z.Ints(
        "index count aggregate previous_total constituent route_quote route_limit request_limit"
    )
    identity = z.Bool("quote_constituent")
    transfer = z.If(identity, amount, routed)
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
