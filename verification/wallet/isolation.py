"""Compose two independent basket ledgers over one shared custody currency.

The projection has one included, independently owned wallet and at most one
live loan per basket, a third-party payer/keeper, and the treasury. Each
healthy constituent uses its own constant bundle amount. Share quantities
are multiplied by that amount for the backing calculation, as in credit.py.
Index growth is projected to funded scaled entitlement, using accrual.py's
conservation relation. The residue bound uses bundle-scaled share units and
overapproximates the raw-share bound when the integer bundle amount exceeds
one. The model retains the booked and projected weights, lazy wallet
synchronization, normalized earned credit and outstanding debt.

Transitions assume eligible calls, configured quotes where indicated,
representable arithmetic, exact, non-reentrant transfers, distinct custody
account keys, and transaction atomicity. The tracked leg of a live loan has
positive principal. Treasury withdrawals are already funded. Other constituent
legs, other wallets, reward currencies, impairment, fee-bearing redemptions,
and intra-transaction flash deficits are outside the projection. The witnesses
establish satisfiability of modeled paths under the premises.
"""

from typing import NamedTuple

import z3 as z

from obligations import finish, obligation


SCALE = 10**18
RAY = 10**27
HOUR = 3600
MAX_TIME = 2**40 - 1


class Reward(NamedTuple):
    funded: int
    paid: int
    routed: int
    reserve: int
    unpaid: int
    dust: int
    indexed: int  # indexedAmount minus assignedAmount
    mature_scaled: int  # unsettled mature growth plus current-period wallet fraction
    pending_scaled: int  # growth since a recorded pending activation
    residue: int
    discarded: int


class Loan(NamedTuple):
    lock: int
    debt: int
    penalty: int
    maturity: int


class Basket(NamedTuple):
    balance: int
    locked: int
    mature: int
    pending: int
    eligible_at: int
    rolled_at: int
    booked: int
    outstanding: int
    vault: int
    backing_reserve: int
    cash: int
    loan: Loan
    reward: Reward


class Custody(NamedTuple):
    physical: int
    reserved: int
    other: int
    fees: int
    treasury: int
    stakers: int
    payer_cash: int
    treasury_cash: int


class State(NamedTuple):
    first: Basket
    second: Basket
    custody: Custody
    now: int


NO_LOAN = Loan(0, 0, 0, 0)
NO_REWARD = Reward(*([0] * len(Reward._fields)))


def symbols(record, prefix, **nested):
    return record(*(nested[field] if field in nested else z.Int(f"{prefix}_{field}") for field in record._fields))


def basket_symbols(name):
    return symbols(Basket, name, loan=symbols(Loan, f"{name}_loan"), reward=symbols(Reward, f"{name}_reward"))


def equals(left, right):
    return z.And(*(equals(a, b) if isinstance(a, tuple) else a == b for a, b in zip(left, right)))


def choose(condition, when_true, when_false):
    return type(when_true)(*(
        choose(condition, a, b) if isinstance(a, tuple) else z.If(condition, a, b)
        for a, b in zip(when_true, when_false)
    ))


def nonnegative(*values):
    return z.And(*(value >= 0 for value in values))


def floor(numerator, denominator):
    return numerator // denominator if isinstance(numerator, int) else numerator / denominator


def backing(shares):
    return floor(shares + SCALE - 1, SCALE)


def live(basket):
    return basket.loan.maturity > 0


def due(basket, now):
    return z.And(basket.pending > 0, basket.eligible_at <= now)


def cached(basket):
    return due(basket, basket.rolled_at)


def projected(basket, now):
    return basket.booked + z.If(z.And(due(basket, now), z.Not(cached(basket))), basket.pending, 0)


def unready(basket, now):
    return z.If(due(basket, now), 0, basket.pending)


def spendable(basket):
    return basket.balance - basket.locked


def scaled(reward):
    return reward.mature_scaled + reward.pending_scaled


def earned(basket):
    return basket.reward.unpaid + scaled(basket.reward) / RAY


def basket_valid(basket, now):
    loan, reward = basket.loan, basket.reward
    return z.And(
        nonnegative(*basket[:-2], *loan, *reward), basket.rolled_at <= now,
        z.If(live(basket), z.And(loan.debt >= SCALE, loan.maturity <= MAX_TIME), equals(loan, NO_LOAN)),
        loan.debt + loan.penalty <= loan.lock, basket.locked == loan.lock, basket.locked <= basket.balance,
        basket.balance == basket.mature + basket.pending, (basket.pending == 0) == (basket.eligible_at == 0),
        basket.booked == basket.mature + z.If(cached(basket), basket.pending, 0),
        z.Implies(z.Not(cached(basket)), reward.pending_scaled == 0),
        z.Implies(basket.mature == 0, reward.mature_scaled < RAY),
        z.If(basket.booked == 0, z.And(reward.residue == 0, reward.indexed == 0), reward.residue < basket.booked),
        basket.outstanding == floor(loan.debt, SCALE),
        basket.vault == basket.backing_reserve, basket.vault + basket.outstanding == backing(basket.balance),
        reward.funded == reward.paid + reward.routed + reward.reserve,
        reward.reserve == reward.unpaid + reward.dust + reward.indexed,
        reward.indexed * RAY == scaled(reward) + reward.residue + reward.discarded,
    )


def valid(state):
    first, second, custody, now = state
    return z.And(
        now >= 0, now <= MAX_TIME, basket_valid(first, now), basket_valid(second, now),
        nonnegative(*custody), custody.physical >= custody.reserved, custody.fees == custody.treasury + custody.stakers,
        custody.reserved == first.backing_reserve + first.reward.reserve + second.backing_reserve
        + second.reward.reserve + custody.fees + custody.other,
    )


def surplus(state):
    return state.custody.physical - state.custody.reserved


def basket_frame(before, after, target):
    other_name = "second" if target == "first" else "first"
    other, unchanged = getattr(before, other_name), getattr(after, other_name)
    return z.And(
        equals(other, unchanged),
        projected(unchanged, after.now) == projected(other, before.now),
        unready(unchanged, after.now) == unready(other, before.now),
        earned(unchanged) == earned(other), spendable(unchanged) == spendable(other),
    )


def external(custody, amount):
    return custody._replace(physical=custody.physical + amount, reserved=custody.reserved + amount)


def fee_move(custody, amount, stakers):
    return custody._replace(
        fees=custody.fees + amount, treasury=custody.treasury + amount - stakers, stakers=custody.stakers + stakers,
    )


def debit_allowed(reservation, amount):
    # LibCustody.pushReserved checks the maximum debit against the selected
    # account. moveReservation checks its source at the same granularity.
    return z.And(amount >= 0, amount <= reservation)


def try_exact_debit(custody, reservation, amount):
    allowed = debit_allowed(reservation, amount)
    return allowed, choose(allowed, external(custody, -amount), custody), z.If(allowed, reservation - amount, reservation)


def flush(reward):
    whole = reward.residue / RAY
    return reward._replace(
        indexed=reward.indexed - whole, dust=reward.dust + whole, residue=0,
        discarded=reward.discarded + reward.residue % RAY,
    )


def roll(basket, now):
    activate = z.And(due(basket, now), z.Not(cached(basket)))
    return basket._replace(
        rolled_at=now, booked=basket.booked + z.If(activate, basket.pending, 0),
        reward=choose(activate, flush(basket.reward), basket.reward),
    )


def checkpoint(reward):
    whole = scaled(reward) / RAY
    return reward._replace(
        unpaid=reward.unpaid + whole, indexed=reward.indexed - whole,
        mature_scaled=scaled(reward) % RAY, pending_scaled=0,
    )


def synchronize(basket, now):
    settled = basket._replace(
        mature=basket.mature + basket.pending, pending=0, eligible_at=0, reward=checkpoint(basket.reward),
    )
    return choose(due(basket, now), settled, basket)


def burn(basket, now, shares):
    wallet = synchronize(roll(basket, now), now)
    from_pending = z.If(shares <= wallet.pending, shares, wallet.pending)
    from_mature = shares - from_pending
    settled = flush(checkpoint(wallet.reward))
    booked = wallet.booked - from_mature
    closed = settled._replace(dust=settled.dust + settled.indexed, indexed=0, mature_scaled=0, discarded=0)
    return wallet._replace(
        balance=wallet.balance - shares, booked=booked, pending=wallet.pending - from_pending,
        eligible_at=z.If(wallet.pending == from_pending, 0, wallet.eligible_at), mature=wallet.mature - from_mature,
        reward=choose(from_mature > 0, choose(booked == 0, closed, settled), wallet.reward),
    )


def reserve_step(state, target, basket, inbound, payout, fee, stakers):
    custody = fee_move(external(state.custody, inbound - payout), fee, stakers)
    basket = basket._replace(backing_reserve=basket.backing_reserve + inbound - payout - fee)
    return state._replace(custody=custody, **{target: basket})


def mint(state, target, shares):
    basket = synchronize(roll(getattr(state, target), state.now), state.now)
    amount = backing(basket.balance + shares) - backing(basket.balance)
    # A zero-fee mint starts a new pending cohort. Top-ups of a still-pending
    # cohort use the weighted pending-time rule in the separate ledger model.
    guard = z.And(shares > 0, basket.pending == 0, state.now + 25 * HOUR <= MAX_TIME,
                  amount >= 0, amount <= state.custody.payer_cash)
    maturity = (state.now + 25 * HOUR - 1) / HOUR * HOUR
    minted = basket._replace(
        balance=basket.balance + shares, pending=shares, eligible_at=maturity, vault=basket.vault + amount,
    )
    after = reserve_step(state, target, minted, amount, 0, 0, 0)
    after = after._replace(custody=after.custody._replace(payer_cash=after.custody.payer_cash - amount))
    return guard, after, amount


def redeem(state, target, shares):
    basket = getattr(state, target)
    payout = backing(basket.balance) - backing(basket.balance - shares)
    after = burn(basket, state.now, shares)._replace(vault=basket.vault - payout, cash=basket.cash + payout)
    guard = z.And(shares > 0, shares <= spendable(basket), payout <= basket.vault,
                  debit_allowed(basket.backing_reserve, payout))
    return guard, reserve_step(state, target, after, 0, payout, 0, 0), payout


def borrow(state, target, loan, fee_shares, stakers):
    basket = getattr(state, target)
    principal = floor(loan.debt, SCALE)
    origin_fee = backing(basket.balance) - backing(basket.balance - fee_shares)
    guard = z.And(
        z.Not(live(basket)), loan.maturity > state.now, loan.maturity <= MAX_TIME, loan.debt >= SCALE,
        loan.penalty >= 0, loan.debt + loan.penalty <= loan.lock, fee_shares >= 0,
        fee_shares + loan.lock <= spendable(basket), stakers >= 0, stakers <= origin_fee,
        principal + origin_fee <= basket.vault, debit_allowed(basket.backing_reserve, origin_fee + principal),
    )
    debited = choose(fee_shares > 0, burn(basket, state.now, fee_shares), basket)
    after = debited._replace(
        loan=loan, locked=basket.locked + loan.lock, outstanding=basket.outstanding + principal,
        vault=basket.vault - origin_fee - principal, cash=basket.cash + principal,
    )
    return guard, reserve_step(state, target, after, 0, principal, origin_fee, stakers), principal


def extend(state, target, duration, fee, minimum, stakers):
    basket = getattr(state, target)
    guard = z.And(
        live(basket), state.now <= basket.loan.maturity, duration > 0, basket.loan.maturity + duration <= MAX_TIME,
        minimum >= 0, minimum <= basket.outstanding, fee >= minimum, fee <= basket.cash, stakers >= 0, stakers <= fee,
    )
    after = basket._replace(loan=basket.loan._replace(maturity=basket.loan.maturity + duration), cash=basket.cash - fee)
    return guard, reserve_step(state, target, after, fee, 0, fee, stakers), fee


def repay(state, target):
    basket = getattr(state, target)
    principal = floor(basket.loan.debt, SCALE)
    guard = z.And(live(basket), principal <= state.custody.payer_cash)
    after = basket._replace(
        locked=basket.locked - basket.loan.lock, loan=NO_LOAN, outstanding=basket.outstanding - principal,
        vault=basket.vault + principal,
    )
    paid = reserve_step(state, target, after, principal, 0, 0, 0)
    paid = paid._replace(custody=paid.custody._replace(payer_cash=paid.custody.payer_cash - principal))
    return guard, paid, principal


def recover(state, target, stakers):
    basket = getattr(state, target)
    loan = basket.loan
    principal = floor(loan.debt, SCALE)
    burned = loan.debt + loan.penalty
    reclassified = backing(basket.balance) - backing(basket.balance - burned) - principal
    payout = reclassified / 5
    protocol = reclassified - payout
    guard = z.And(
        live(basket), state.now > loan.maturity + HOUR, reclassified <= basket.vault,
        debit_allowed(basket.backing_reserve, reclassified), stakers >= 0, stakers <= protocol,
    )
    after = burn(basket, state.now, burned)._replace(
        locked=basket.locked - loan.lock, loan=NO_LOAN, outstanding=basket.outstanding - principal,
        vault=basket.vault - reclassified,
    )
    paid = reserve_step(state, target, after, 0, payout, protocol, stakers)
    paid = paid._replace(custody=paid.custody._replace(payer_cash=paid.custody.payer_cash + payout))
    return guard, paid, payout


def route(state, target):
    wallet = roll(getattr(state, target), state.now)
    dust = wallet.reward.dust
    reward = wallet.reward._replace(dust=0, routed=wallet.reward.routed + dust, reserve=wallet.reward.reserve - dust)
    return debit_allowed(wallet.reward.reserve, dust), state._replace(
        custody=fee_move(state.custody, dust, 0), **{target: wallet._replace(reward=reward)},
    ), dust


def claim(state, target, caller, allows_third_party):
    # Self selects the common constituent in the mask. A distinct submitter
    # uses claimBasketHolderRewardFor and needs the named wallet's permission.
    owner = 1 if target == "first" else 2
    wallet = synchronize(roll(getattr(state, target), state.now), state.now)
    reward = checkpoint(wallet.reward)
    amount = reward.unpaid
    paid = reward._replace(unpaid=0, paid=reward.paid + amount, reserve=reward.reserve - amount)
    after = state._replace(custody=external(state.custody, -amount),
                           **{target: wallet._replace(reward=paid, cash=wallet.cash + amount)})
    can_route, routed, _ = route(after, target)
    guard = z.And(caller >= 1, caller <= 3, z.Or(caller == owner, allows_third_party),
                  debit_allowed(wallet.reward.reserve, amount), can_route)
    return guard, routed, amount


def fund(state, target, amount, mature_growth, pending_growth, residue):
    wallet = roll(getattr(state, target), state.now)
    reward = wallet.reward
    # Weighted products and checked index capacities are proved by accrual.py.
    # At a just-rolled cohort, its activation index precedes this funding.
    guard = z.And(
        wallet.booked > 0, amount > 0, amount <= state.custody.payer_cash,
        nonnegative(mature_growth, pending_growth, residue), residue < wallet.booked,
        mature_growth + pending_growth + residue == amount * RAY + reward.residue,
        z.Implies(wallet.mature == 0, mature_growth == 0), z.Implies(z.Not(cached(wallet)), pending_growth == 0),
    )
    funded = reward._replace(
        funded=reward.funded + amount, reserve=reward.reserve + amount, indexed=reward.indexed + amount,
        mature_scaled=reward.mature_scaled + mature_growth, pending_scaled=reward.pending_scaled + pending_growth,
        residue=residue,
    )
    custody = external(state.custody, amount)._replace(payer_cash=state.custody.payer_cash - amount)
    can_route, after, _ = route(state._replace(custody=custody, **{target: wallet._replace(reward=funded)}), target)
    return z.And(guard, can_route), after, amount


def withdraw(state):
    custody = state.custody
    amount = custody.treasury
    return debit_allowed(custody.fees, amount), state._replace(custody=external(custody, -amount)._replace(
        fees=custody.fees - amount, treasury=0, treasury_cash=custody.treasury_cash + amount,
    )), amount


def close_orders(state, base, both_live, stakers):
    for repaid_name, recovered_name in (("first", "second"), ("second", "first")):
        repaid = getattr(state, repaid_name)
        recovered = getattr(state, recovered_name)
        for repay_first in (True, False):
            if repay_first:
                guard1, middle, principal = repay(state, repaid_name)
                guard2, after, bounty = recover(middle, recovered_name, stakers)
                name = f"Repay{repaid_name.title()}ThenRecover{recovered_name.title()}"
                framed, kept_name = repaid_name, recovered_name
            else:
                guard1, middle, bounty = recover(state, recovered_name, stakers)
                guard2, after, principal = repay(middle, repaid_name)
                name = f"Recover{recovered_name.title()}ThenRepay{repaid_name.title()}"
                framed, kept_name = recovered_name, repaid_name
            repaid_after = getattr(after, repaid_name)
            recovered_after = getattr(after, recovered_name)
            can_repay_again, _, _ = repay(after, repaid_name)
            can_recover_again, _, _ = recover(after, recovered_name, stakers)
            obligation(f"isolation{name}", z.And(base, guard1, guard2), z.And(
                valid(middle), valid(after), basket_frame(state, middle, framed),
                live(getattr(middle, kept_name)), repaid_after.locked == 0, recovered_after.locked == 0,
                z.Not(can_repay_again), z.Not(can_recover_again),
                repaid_after.vault == repaid.vault + principal, repaid_after.balance == repaid.balance,
                repaid_after.booked == repaid.booked, repaid_after.pending == repaid.pending,
                equals(repaid_after.reward, repaid.reward), earned(recovered_after) == earned(recovered),
                recovered_after.balance == recovered.balance - recovered.loan.debt - recovered.loan.penalty,
                surplus(after) == surplus(state), after.custody.other == state.custody.other,
                after.custody.physical == state.custody.physical + principal - bounty,
                after.custody.payer_cash == state.custody.payer_cash - principal + bounty,
            ), z.And(
                both_live, principal > 0, bounty > 0, stakers > 0,
                due(repaid, state.now), z.Not(cached(repaid)),
                z.Not(due(recovered, state.now)), recovered.loan.debt + recovered.loan.penalty > recovered.pending,
            ))


def terminal_redemption(state, base):
    first, second, custody, now = state
    guard1, exited, returned = redeem(state, "first", first.balance)
    guard2, routed, dust = route(exited, "first")
    guard3, withdrawn, treasury_payout = withdraw(routed)
    guard4, after, payout = claim(withdrawn, "first", 2, True)

    # At bundle amount one, a completed mint and warm-up give the first
    # basket RAY+1 units of mature weight. Funding six units gives index
    # growth five and carry RAY-5. Exit leaves five units of credit and one
    # of dust.
    live_earned = z.And(live(second), second.pending > 0, due(second, now), z.Not(cached(second)), earned(second) > 0)
    funded_history = z.And(
        first.balance == RAY + 1, first.mature == first.balance, equals(first.reward, Reward(
            6, 0, 0, 6, 0, 0, 6, 5 * (RAY + 1), 0, RAY - 5, 0,
        )),
        custody.treasury > 0, custody.other > 0, surplus(state) > 0,
    )
    obligation("isolationTerminalRedemptionDustAndWithdrawal", z.And(base, guard1, guard2, guard3, guard4), z.And(
        valid(exited), valid(routed), valid(withdrawn), valid(after),
        basket_frame(state, after, "first"),
        exited.first.booked == 0, exited.first.backing_reserve == 0, exited.first.outstanding == 0,
        exited.first.reward.indexed == 0, earned(exited.first) == earned(first),
        earned(withdrawn.first) == earned(first), exited.first.reward.dust == dust,
        routed.first.reward.reserve == exited.first.reward.reserve - dust,
        routed.custody.physical == exited.custody.physical, treasury_payout == dust + custody.treasury,
        withdrawn.custody.fees == custody.stakers, payout == earned(first),
        after.first.cash == first.cash + returned + payout, after.first.reward.reserve == 0,
        after.custody.physical == custody.physical - returned - treasury_payout - payout,
        after.custody.other == custody.other, surplus(after) == surplus(state),
    ), z.And(live_earned, funded_history, returned > 0, dust == 1, payout == 5))


def run():
    state = State(basket_symbols("a"), basket_symbols("b"), symbols(Custody, "custody"), z.Int("now"))
    base = valid(state)
    first, second, custody, now = state
    when, duration, fees, stakers, minimum = z.Ints("when duration fees stakers minimum")
    amount, shares, caller = z.Ints("amount shares caller")
    mature_growth, pending_growth, residue = z.Ints("mature_growth pending_growth residue")
    allows_third_party = z.Bool("allows_third_party")
    quote = symbols(Loan, "quote")
    both_live = z.And(
        live(first), live(second), first.loan.lock != second.loan.lock,
        first.outstanding != second.outstanding, first.loan.maturity != second.loan.maturity,
        first.pending > 0, second.pending > 0, earned(first) > 0, earned(second) > 0,
        spendable(first) > 0, spendable(second) > 0,
        custody.other > 0, custody.stakers > 0, surplus(state) > 0,
    )

    def step(name, target, transition, cash_delta, post, witness):
        guard, after, _ = transition
        obligation(name, z.And(base, guard), z.And(
            valid(after), basket_frame(state, after, target), custody.other == after.custody.other,
            surplus(after) == surplus(state), after.custody.physical == custody.physical + cash_delta, post,
        ), witness)

    def empty(cash):
        return Basket(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, cash, NO_LOAN, NO_REWARD)

    initial = State(empty(first.cash), empty(second.cash), Custody(
        custody.physical, custody.other, custody.other, 0, 0, 0, custody.payer_cash, custody.treasury_cash,
    ), now)
    obligation("isolationInitialize", z.And(nonnegative(now, first.cash, second.cash, custody.other,
                custody.payer_cash, custody.treasury_cash), now <= MAX_TIME, custody.physical >= custody.other),
               valid(initial), z.And(custody.physical > custody.other, custody.other > 0, now > 0))

    later = state._replace(now=when)
    obligation("isolationAdvanceTime", z.And(base, now <= when, when <= MAX_TIME), z.And(
        valid(later), equals(later.first, first), equals(later.second, second), equals(later.custody, custody),
        projected(first, when) + unready(first, when) == first.balance,
        projected(second, when) + unready(second, when) == second.balance,
        projected(first, when) >= projected(first, now), projected(second, when) >= projected(second, now),
    ), z.And(both_live, now < first.eligible_at, first.eligible_at <= when, when < second.eligible_at))

    donated = state._replace(custody=custody._replace(physical=custody.physical + amount))
    obligation("isolationDonate", z.And(base, amount > 0), z.And(
        valid(donated), basket_frame(state, donated, "first"), basket_frame(state, donated, "second"),
        donated.custody.reserved == custody.reserved, surplus(donated) == surplus(state) + amount,
    ), both_live)

    for target, suffix in (("first", "First"), ("second", "Second")):
        basket = getattr(state, target)
        other = second if target == "first" else first
        roll_needed = z.And(due(basket, now), z.Not(cached(basket)))
        maturity_pending = z.And(roll_needed, basket.booked < projected(basket, now))
        fresh = z.And(z.Not(live(basket)), live(other), other.pending > 0, earned(other) > 0,
                      custody.other > 0, surplus(state) > 0)

        transition = mint(state, target, shares)
        _, after, moved = transition
        wallet = getattr(after, target)
        step(f"isolationMint{suffix}", target, transition, moved, z.And(
            wallet.balance == basket.balance + shares, wallet.pending == shares,
            wallet.booked == projected(basket, now), earned(wallet) == earned(basket),
            wallet.outstanding == basket.outstanding, wallet.locked == basket.locked,
        ), z.And(both_live, maturity_pending, moved > 0))

        transition = borrow(state, target, quote, shares, stakers)
        _, after, moved = transition
        wallet = getattr(after, target)
        step(f"isolationBorrow{suffix}", target, transition, -moved, z.And(
            live(wallet), wallet.locked == quote.lock, wallet.outstanding == moved,
            wallet.balance == basket.balance - shares, earned(wallet) == earned(basket),
            wallet.cash == basket.cash + moved,
        ), z.And(fresh, basket.pending > 0, earned(basket) > 0, shares > 0, stakers > 0,
                 quote.lock != other.loan.lock, moved != other.outstanding))

        transition = extend(state, target, duration, fees, minimum, stakers)
        _, after, moved = transition
        wallet = getattr(after, target)
        step(f"isolationExtend{suffix}", target, transition, moved, z.And(
            equals(wallet, basket._replace(loan=basket.loan._replace(maturity=basket.loan.maturity + duration),
                                           cash=basket.cash - fees)),
            after.custody.fees == custody.fees + fees, after.custody.treasury == custody.treasury + fees - stakers,
        ), z.And(both_live, maturity_pending, minimum > 0, moved > minimum, stakers > 0))

        transition = repay(state, target)
        _, after, moved = transition
        wallet = getattr(after, target)
        step(f"isolationRepay{suffix}", target, transition, moved, z.And(
            z.Not(live(wallet)), wallet.locked == 0, wallet.outstanding == 0,
            wallet.vault == basket.vault + moved, equals(wallet.reward, basket.reward),
            wallet.booked == basket.booked, wallet.pending == basket.pending, wallet.cash == basket.cash,
            after.custody.payer_cash == custody.payer_cash - moved,
        ), z.And(both_live, maturity_pending, now > basket.loan.maturity + HOUR))

        transition = recover(state, target, stakers)
        _, after, moved = transition
        wallet = getattr(after, target)
        step(f"isolationRecover{suffix}", target, transition, -moved, z.And(
            z.Not(live(wallet)), wallet.locked == 0, wallet.outstanding == 0,
            wallet.balance == basket.balance - basket.loan.debt - basket.loan.penalty,
            earned(wallet) == earned(basket), wallet.cash == basket.cash,
            after.custody.payer_cash == custody.payer_cash + moved,
        ), z.And(both_live, moved > 0, stakers > 0, now < basket.eligible_at,
                 basket.loan.debt + basket.loan.penalty > basket.pending))

        transition = redeem(state, target, shares)
        _, after, moved = transition
        wallet = getattr(after, target)
        step(f"isolationRedeem{suffix}", target, transition, -moved, z.And(
            wallet.balance == basket.balance - shares, wallet.vault == basket.vault - moved,
            wallet.cash == basket.cash + moved, wallet.locked == basket.locked,
            equals(wallet.loan, basket.loan), earned(wallet) == earned(basket),
        ), z.And(both_live, shares > basket.pending, now < basket.eligible_at, moved > 0))

        transition = fund(state, target, amount, mature_growth, pending_growth, residue)
        _, after, moved = transition
        wallet = getattr(after, target)
        step(f"isolationFund{suffix}", target, transition, moved, z.And(
            wallet.reward.funded == basket.reward.funded + amount, wallet.booked == projected(basket, now),
            scaled(wallet.reward) == scaled(basket.reward) + mature_growth + pending_growth,
            wallet.locked == basket.locked, wallet.outstanding == basket.outstanding,
        ), z.And(both_live, maturity_pending, mature_growth > 0, pending_growth > 0, residue > 0))

        transition = claim(state, target, caller, allows_third_party)
        _, after, moved = transition
        wallet = getattr(after, target)
        step(f"isolationClaim{suffix}", target, transition, -moved, z.And(
            moved == earned(basket), earned(wallet) == 0, wallet.cash == basket.cash + moved,
            wallet.booked == projected(basket, now), wallet.pending == unready(basket, now),
            wallet.reward.paid == basket.reward.paid + moved, wallet.reward.dust == 0,
            after.custody.payer_cash == custody.payer_cash, wallet.locked == basket.locked,
        ), z.And(both_live, maturity_pending, allows_third_party, moved > 0,
                 caller == (2 if target == "first" else 1)))

        transition = route(state, target)
        _, after, moved = transition
        wallet = getattr(after, target)
        step(f"isolationRouteDust{suffix}", target, transition, 0, z.And(
            wallet.reward.reserve == basket.reward.reserve - moved, wallet.reward.dust == 0,
            earned(wallet) == earned(basket), after.custody.treasury == custody.treasury + moved,
            wallet.booked == projected(basket, now), wallet.pending == basket.pending,
        ), z.And(both_live, maturity_pending, moved > 0, wallet.pending > 0))

    guard, after, withdrawn = withdraw(state)
    obligation("isolationFundedTreasuryWithdrawal", z.And(base, guard), z.And(
        valid(after), basket_frame(state, after, "first"), basket_frame(state, after, "second"),
        surplus(after) == surplus(state), after.custody.physical == custody.physical - withdrawn,
        after.custody.treasury == 0, after.custody.treasury_cash == custody.treasury_cash + withdrawn,
        after.custody.fees == custody.stakers, after.custody.other == custody.other,
    ), z.And(both_live, withdrawn > 0))

    # A check based solely on physical or global custody would admit this
    # request. Query the same local guard used for movements above.
    for label, source, remaining in (
        ("Backing", first.backing_reserve, second.backing_reserve),
        ("Rewards", first.reward.reserve, second.reward.reserve),
        ("Fees", custody.fees, first.reward.reserve + second.reward.reserve),
    ):
        accepted, attempted_custody, attempted_source = try_exact_debit(custody, source, amount)
        obligation(f"isolationReject{label}Overspend", z.And(
            base, amount > source, amount <= custody.reserved, amount <= custody.physical,
        ), z.And(z.Not(accepted), equals(attempted_custody, custody), attempted_source == source),
            z.And(both_live, source > 0, amount <= source + remaining))

    close_orders(state, base, both_live, stakers)
    terminal_redemption(state, base)
    finish()


if __name__ == "__main__":
    run()
