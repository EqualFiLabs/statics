"""Induction for basket credit locks and constituent custody at transaction boundaries.

The wallet projection uses synchronized, included holders. Rollover and index
capacity belong to the reward history model. The asset projection fixes an
arbitrary positive bundle amount and expresses every share quantity multiplied
by that amount. Addition, subtraction, order and the sum of locks commute
with this projection. Floors and ceilings convert these numerators to asset
units at SHARE_SCALE. This keeps the obligations in linear integer arithmetic.

Successful, representable arithmetic and accurate measured token balances are
assumed. Outbound debits and modeled payer/caller cash deltas are exact.
Production composition supplies multi-constituent linkage. The close-order
witnesses also join the wallet and custody projections for a fractional leg.
Donations may leave unreserved custody. Physical loss outside transfers and
transient flash deficits are outside these transaction-boundary obligations.
"""

import json
import os
from pathlib import Path
from typing import NamedTuple

import z3 as z


SCALE = 10**18
RAY = 10**27
BPS = 10_000
GRACE = 3_600
MAX_MATURITY = 2**40 - 1
FRESH, LIVE, REPAID, RECOVERED = range(4)
OUT = Path(os.environ["RESULT_DIR"])
OUT.mkdir(mode=0o700, parents=True, exist_ok=False)
RESULTS = []


def obligation(name, guard, post, witness):
    solver = z.Solver()
    solver.set(timeout=15_000)
    solver.add(guard)
    solver.push()
    solver.add(witness)
    reach = solver.check()
    if reach == z.sat:
        (OUT / (name + ".witness")).write_text(str(solver.model()))
    solver.pop()
    solver.add(z.Not(post))
    (OUT / (name + ".smt2")).write_text("(set-logic ALL)\n" + solver.to_smt2())
    result = solver.check()
    if result == z.sat:
        (OUT / (name + ".failure")).write_text(str(solver.model()))
    RESULTS.append(dict(rule=name, reach=str(reach), negated=str(result)))
    print(name, reach, result, flush=True)
    (OUT / "rules.json").write_text(json.dumps(RESULTS, indent=2))


def symbols(record, prefix, **fields):
    return record(*(fields[field] if field in fields else z.Int(prefix + "_" + field)
                    for field in record._fields))


def nonnegative(*values):
    return z.And(*(value >= 0 for value in values))


def floor(numerator, divisor):
    return numerator // divisor if isinstance(numerator, int) else numerator / divisor


def ceil(numerator, divisor):
    return floor(numerator + divisor - 1, divisor)


class Wallet(NamedTuple):
    balance: int
    locked: int
    mature: int
    pending: int
    unpaid: int
    fraction: int
    unsettled: int  # accrued numerator at the current index, before checkpoint


class Loan(NamedTuple):
    status: int
    lock: int
    debt: int
    penalty: int
    maturity: int


class Credit(NamedTuple):
    supply: int
    time: int
    borrower: Wallet
    payer: Wallet
    other_balance: int
    other_locked: int
    other_mature: int
    borrower_other_locks: int
    selected: Loan
    sibling: Loan


EMPTY_WALLET = Wallet(*([0] * len(Wallet._fields)))
FRESH_LOAN = Loan(FRESH, 0, 0, 0, 0)


def wallet_invariant(wallet):
    return z.And(nonnegative(*wallet), wallet.locked <= wallet.balance,
                 wallet.balance == wallet.mature + wallet.pending, wallet.fraction < RAY,
                 z.Implies(wallet.mature == 0, wallet.unsettled == 0))


def loan_invariant(loan):
    return z.Or(
        z.And(loan.status == LIVE, loan.debt > 0, loan.penalty >= 0,
              loan.debt + loan.penalty <= loan.lock, loan.maturity > 0,
              loan.maturity <= MAX_MATURITY),
        z.And(z.Or(loan.status == FRESH, loan.status == REPAID, loan.status == RECOVERED),
              loan.lock == 0, loan.debt == 0, loan.penalty == 0, loan.maturity == 0),
    )


def credit_invariant(state):
    return z.And(
        wallet_invariant(state.borrower), wallet_invariant(state.payer),
        loan_invariant(state.selected), loan_invariant(state.sibling),
        nonnegative(state.time, state.other_locked, state.other_mature, state.borrower_other_locks),
        state.other_balance >= state.other_locked, state.other_balance >= state.other_mature,
        state.supply == state.borrower.balance + state.payer.balance + state.other_balance,
        state.borrower.locked == state.selected.lock + state.sibling.lock + state.borrower_other_locks,
    )


def spendable(wallet):
    return wallet.balance - wallet.locked


def reward_numerator(wallet):
    return wallet.unsettled + wallet.fraction


def earned(wallet):
    return wallet.unpaid + floor(reward_numerator(wallet), RAY)


def mature_supply(state):
    return state.borrower.mature + state.payer.mature + state.other_mature


def debit(wallet, amount):
    pending_debit = z.If(wallet.pending < amount, wallet.pending, amount)
    mature_debit = amount - pending_debit
    checkpoint = mature_debit > 0
    return wallet._replace(
        balance=wallet.balance - amount,
        pending=wallet.pending - pending_debit,
        mature=wallet.mature - mature_debit,
        unpaid=z.If(checkpoint, earned(wallet), wallet.unpaid),
        fraction=z.If(checkpoint, reward_numerator(wallet) % RAY, wallet.fraction),
        unsettled=z.If(checkpoint, 0, wallet.unsettled),
    )


def debit_borrower(state, amount):
    borrower = debit(state.borrower, amount)
    # A last eligible exit discards current-period fractions, but all whole
    # credit remains payable. Fold the period flag into the effective fraction.
    reset = z.And(borrower.mature < state.borrower.mature,
                  borrower.mature + state.payer.mature + state.other_mature == 0)
    return state._replace(
        supply=state.supply - amount,
        borrower=borrower._replace(fraction=z.If(reset, 0, borrower.fraction)),
        payer=state.payer._replace(fraction=z.If(reset, 0, state.payer.fraction)),
    )


# Origination receives a valid production quote. The inequalities below are an
# overapproximation of the configured BPS calculation. For the accounting
# invariant, a quote additionally requires a nonzero principal on some leg.
def borrow_shares(state, which, fee, lock, debt, penalty, at, duration):
    loan = getattr(state, which)
    ready = z.And(loan.status == FRESH, at >= state.time, duration > 0,
                  at + duration <= MAX_MATURITY, fee >= 0, debt > 0,
                  penalty >= 0, debt + penalty <= lock,
                  lock + fee <= spendable(state.borrower))
    locked = state.borrower._replace(locked=state.borrower.locked + lock)
    after = debit_borrower(state._replace(borrower=locked), fee)
    after = after._replace(time=at, **{which: Loan(LIVE, lock, debt, penalty, at + duration)})
    return ready, after


def extend_shares(state, which, at, duration, caller_is_borrower):
    loan = getattr(state, which)
    ready = z.And(loan.status == LIVE, caller_is_borrower, at >= state.time, at <= loan.maturity,
                  duration > 0, loan.maturity + duration <= MAX_MATURITY)
    extended = loan._replace(maturity=loan.maturity + duration)
    return ready, state._replace(time=at, **{which: extended})


def close_shares(state, which, at, terminal):
    loan = getattr(state, which)
    ready = z.And(loan.status == LIVE, at >= state.time,
                  at > loan.maturity + GRACE if terminal == RECOVERED else True)
    unlocked = state.borrower._replace(locked=state.borrower.locked - loan.lock)
    after = state._replace(time=at, borrower=unlocked, **{which: FRESH_LOAN._replace(status=terminal)})
    if terminal == RECOVERED:
        after = debit_borrower(after, loan.debt + loan.penalty)
    return ready, after


def credit_step(name, guard, before, after, post, witness):
    obligation(name, z.And(credit_invariant(before), guard),
               z.And(
                   credit_invariant(after), after.borrower.locked + spendable(after.borrower) == after.borrower.balance,
                   earned(after.borrower) == earned(before.borrower), earned(after.payer) == earned(before.payer),
                   after.borrower_other_locks == before.borrower_other_locks,
                   after.other_balance == before.other_balance, after.other_locked == before.other_locked,
                   after.other_mature == before.other_mature, after.payer.locked == before.payer.locked,
                   post,
               ), witness)


def wallet_frame(before, after):
    return z.And(after.payer.balance == before.payer.balance,
                 after.payer.mature == before.payer.mature, after.payer.pending == before.payer.pending,
                 after.payer.unpaid == before.payer.unpaid, after.payer.unsettled == before.payer.unsettled)


def same_loan(before, after):
    return z.And(*(x == y for x, y in zip(before, after)))


credit = symbols(Credit, "credit", borrower=symbols(Wallet, "borrower"), payer=symbols(Wallet, "payer"),
                 selected=symbols(Loan, "selected"), sibling=symbols(Loan, "sibling"))
at, later, retry_at, duration = z.Ints("at later retry_at duration")
fee, lock, debt, penalty, sent = z.Ints("fee lock debt penalty sent")
caller_is_borrower, authorized = z.Bools("caller_is_borrower authorized")
empty_credit = Credit(0, 0, EMPTY_WALLET, EMPTY_WALLET, 0, 0, 0, 0, FRESH_LOAN, FRESH_LOAN)
obligation("creditEmpty", True, credit_invariant(empty_credit), True)

active_rewards = z.And(credit.borrower.unpaid > 0, credit.borrower.unsettled >= RAY,
                       credit.payer.unpaid > 0, credit.payer.locked > 0, credit.other_locked > 0)
sibling_open = z.And(credit.sibling.status == LIVE, spendable(credit.borrower) > 0,
                     credit.borrower_other_locks > 0, active_rewards)
selected_live = credit.selected.status == LIVE

ready, borrowed = borrow_shares(credit, "selected", fee, lock, debt, penalty, at, duration)
credit_step("creditBorrow", ready, credit, borrowed,
            z.And(same_loan(borrowed.sibling, credit.sibling), wallet_frame(credit, borrowed),
                  borrowed.selected.status == LIVE, borrowed.supply == credit.supply - fee,
                  spendable(borrowed.borrower) == spendable(credit.borrower) - lock - fee,
                  mature_supply(borrowed) <= mature_supply(credit)),
            z.And(sibling_open, fee > credit.borrower.pending, credit.borrower.pending > 0,
                  fee == 10, lock == 990, debt == 693, penalty == 70,
                  spendable(borrowed.borrower) == 0))

ready, extended = extend_shares(credit, "selected", at, duration, caller_is_borrower)
credit_step("creditExtend", ready, credit, extended,
            z.And(same_loan(extended.sibling, credit.sibling), wallet_frame(credit, extended),
                  extended.selected.status == LIVE, extended.selected.lock == credit.selected.lock,
                  extended.selected.debt == credit.selected.debt, extended.selected.penalty == credit.selected.penalty,
                  extended.selected.maturity > credit.selected.maturity,
                  extended.supply == credit.supply, spendable(extended.borrower) == spendable(credit.borrower),
                  mature_supply(extended) == mature_supply(credit)),
            z.And(sibling_open, at == credit.selected.maturity))

repay_ready, repaid = close_shares(credit, "selected", at, REPAID)
recover_ready, recovered = close_shares(credit, "selected", at, RECOVERED)
burn = credit.selected.debt + credit.selected.penalty
credit_step("creditRepay", repay_ready, credit, repaid,
            z.And(same_loan(repaid.sibling, credit.sibling), wallet_frame(credit, repaid),
                  repaid.selected.status == REPAID, repaid.supply == credit.supply,
                  mature_supply(repaid) == mature_supply(credit),
                  spendable(repaid.borrower) == spendable(credit.borrower) + credit.selected.lock),
            z.And(sibling_open, at > credit.selected.maturity + GRACE))
credit_step("creditRecover", recover_ready, credit, recovered,
            z.And(same_loan(recovered.sibling, credit.sibling), wallet_frame(credit, recovered),
                  recovered.selected.status == RECOVERED, recovered.supply == credit.supply - burn,
                  burn <= credit.borrower.balance - recovered.borrower.locked,
                  mature_supply(recovered) <= mature_supply(credit),
                  spendable(recovered.borrower) == spendable(credit.borrower) + credit.selected.lock - burn),
            z.And(sibling_open, credit.selected.lock > burn, credit.selected.penalty > 0,
                  burn > credit.borrower.pending, credit.borrower.pending > 0,
                  recovered.borrower.balance > recovered.borrower.locked))

sent_out = debit_borrower(credit, sent)
sent_in = sent_out.payer._replace(balance=sent_out.payer.balance + sent,
                                  pending=sent_out.payer.pending + sent)
transferred = sent_out._replace(supply=credit.supply, payer=sent_in)
credit_step("creditTransfer", z.And(authorized, sent > 0, sent <= spendable(credit.borrower)),
            credit, transferred,
            z.And(same_loan(transferred.selected, credit.selected), same_loan(transferred.sibling, credit.sibling),
                  spendable(transferred.borrower) == spendable(credit.borrower) - sent,
                  spendable(transferred.payer) == spendable(credit.payer) + sent,
                  transferred.payer.mature == credit.payer.mature,
                  transferred.payer.pending == credit.payer.pending + sent,
                  mature_supply(transferred) <= mature_supply(credit)),
            z.And(sibling_open, selected_live, sent == spendable(credit.borrower), sent > credit.borrower.pending))

# Repay and recovery may both be available before the first close after the
# grace period. Either successful close excludes both future terminal calls
# on that ID, and also excludes extension or reuse of that ID.
def closed_forever(state, which):
    retry_repay, _ = close_shares(state, which, retry_at, REPAID)
    retry_recover, _ = close_shares(state, which, retry_at, RECOVERED)
    retry_extend, _ = extend_shares(state, which, retry_at, duration, True)
    retry_origin, _ = borrow_shares(state, which, fee, lock, debt, penalty, retry_at, duration)
    return z.Not(z.Or(retry_repay, retry_recover, retry_extend, retry_origin))


obligation("creditSingleClose", z.And(credit_invariant(credit), z.Or(repay_ready, recover_ready)),
           z.And(z.Implies(repay_ready, closed_forever(repaid, "selected")),
                 z.Implies(recover_ready, closed_forever(recovered, "selected"))),
           z.And(repay_ready, recover_ready, sibling_open, retry_at > at))


def credit_equal(left, right):
    return z.And(left.supply == right.supply, left.time == right.time,
                 *(x == y for x, y in zip(left.borrower, right.borrower)),
                 *(x == y for x, y in zip(left.payer, right.payer)),
                 left.other_balance == right.other_balance, left.other_locked == right.other_locked,
                 left.other_mature == right.other_mature, left.borrower_other_locks == right.borrower_other_locks,
                 same_loan(left.selected, right.selected), same_loan(left.sibling, right.sibling))


# A concrete quote for the order witnesses: 1% fee, 70% LTV and 10%
# recovery penalty. Single-step rules cover a residual book.
def sample_quote(shares):
    fee_shares = ceil(shares * 100, BPS)
    collateral = shares - fee_shares
    debt = ceil(collateral * 7_000, BPS)
    return fee_shares, collateral, debt, ceil(debt * 1_000, BPS)


selected_quote = sample_quote(1_000)
sibling_quote = sample_quote(1_200)
seed = Credit(5_000, 100, Wallet(3_000, 0, 2_997, 3, 3, 15, 2_997 * RAY),
              Wallet(1_000, 0, 1_000, 0, 5, 7, 1_000 * RAY), 1_000, 0, 1_000, 0, FRESH_LOAN, FRESH_LOAN)
seed_ready, first_seed = borrow_shares(seed, "selected", *selected_quote, 100, 100)
sibling_ready, two_open = borrow_shares(first_seed, "sibling", *sibling_quote, 102, 100)
two_origins = z.And(credit_invariant(seed), seed_ready, sibling_ready, credit_equal(credit, two_open))


def close_order(name, first_status, second_status):
    first_ready, first = close_shares(credit, "selected", at, first_status)
    second_ready, second = close_shares(first, "sibling", later, second_status)
    recovered_loan = credit.selected if first_status == RECOVERED else credit.sibling
    total_burn = recovered_loan.debt + recovered_loan.penalty
    guard = z.And(credit_invariant(credit), first_ready, second_ready)
    post = z.And(
        credit_invariant(first), credit_invariant(second), same_loan(first.sibling, credit.sibling),
        wallet_frame(credit, first), wallet_frame(credit, second),
        first.selected.status == first_status, second.selected.status == first_status,
        second.sibling.status == second_status, second.borrower.locked == credit.borrower_other_locks,
        second.borrower.balance == credit.borrower.balance - total_burn,
        spendable(second.borrower) == spendable(credit.borrower) + credit.selected.lock + credit.sibling.lock - total_burn,
        second.supply == credit.supply - total_burn, earned(second.borrower) == earned(credit.borrower),
        earned(second.payer) == earned(credit.payer), first.payer.locked == credit.payer.locked,
        second.payer.locked == credit.payer.locked, closed_forever(first, "selected"),
        closed_forever(second, "selected"), closed_forever(second, "sibling"),
    )
    witness = z.And(
        two_origins,
        spendable(credit.borrower) > 0, earned(credit.borrower) > 0, earned(credit.payer) > 0,
        first.borrower.locked == credit.sibling.lock, first.borrower.locked > 0,
        recovered_loan.lock > total_burn, spendable(first.borrower) > spendable(credit.borrower),
        later > at,
    )
    obligation(name, guard, post, witness)


close_order("creditRepayThenRecover", REPAID, RECOVERED)
close_order("creditRecoverThenRepay", RECOVERED, REPAID)


class LegLoan(NamedTuple):
    lock: int
    debt: int
    penalty: int
    principal: int


class Leg(NamedTuple):
    supply: int
    selected: LegLoan
    sibling: LegLoan
    other_locked: int
    other_principal: int
    outstanding: int
    vault: int
    backing_reserve: int
    active: bool
    any_impaired: bool
    impaired: bool
    written_off: int
    forgone: int
    physical: int
    globally_reserved: int
    other_reserve: int
    fee_reserve: int
    treasury: int
    staker: int
    reward_reserve: int
    claims: int
    dust: int
    unassigned: int
    borrower_cash: int
    payer_cash: int


EMPTY_LEG_LOAN = LegLoan(0, 0, 0, 0)


def backing(supply):
    return ceil(supply, SCALE)


def leg_loan_invariant(loan):
    return z.And(nonnegative(*loan), loan.debt + loan.penalty <= loan.lock,
                 z.Implies(loan.lock > 0, loan.debt > 0),
                 loan.principal == floor(loan.debt, SCALE))


def total_locks(leg):
    return leg.selected.lock + leg.sibling.lock + leg.other_locked


def leg_invariant(leg):
    return z.And(
        nonnegative(leg.supply, leg.other_locked, leg.other_principal, leg.outstanding, leg.vault,
                    leg.backing_reserve, leg.written_off, leg.forgone, leg.physical, leg.globally_reserved,
                    leg.other_reserve, leg.fee_reserve, leg.treasury, leg.staker, leg.reward_reserve,
                    leg.claims, leg.dust, leg.unassigned, leg.borrower_cash, leg.payer_cash),
        leg_loan_invariant(leg.selected), leg_loan_invariant(leg.sibling),
        leg.other_principal * SCALE <= leg.other_locked, total_locks(leg) <= leg.supply,
        leg.outstanding == leg.selected.principal + leg.sibling.principal + leg.other_principal,
        leg.vault == leg.backing_reserve,
        z.Implies(leg.impaired, leg.any_impaired), z.Implies(leg.any_impaired, z.Not(leg.active)),
        z.Implies(z.Not(leg.impaired), z.And(leg.written_off == 0, leg.forgone == 0)),
        leg.vault + leg.outstanding + leg.written_off == backing(leg.supply) + leg.forgone,
        leg.globally_reserved == leg.backing_reserve + leg.reward_reserve + leg.fee_reserve + leg.other_reserve,
        leg.physical >= leg.globally_reserved,
        leg.reward_reserve == leg.claims + leg.dust + leg.unassigned,
        leg.fee_reserve == leg.treasury + leg.staker,
    )


def leg_step(name, guard, after, post, witness):
    obligation(name, z.And(leg_invariant(leg), guard), z.And(leg_invariant(after), post), witness)


def leg_loan_equal(before, after):
    return z.And(*(x == y for x, y in zip(before, after)))


def loan_frame(before, after):
    return z.And(leg_loan_equal(before.selected, after.selected), leg_loan_equal(before.sibling, after.sibling),
                 after.other_locked == before.other_locked, after.other_principal == before.other_principal,
                 after.outstanding == before.outstanding)


def shared_frame(before, after):
    return z.And(after.other_reserve == before.other_reserve,
                 after.physical - after.globally_reserved == before.physical - before.globally_reserved)


def reward_frame(before, after):
    return z.And(after.reward_reserve == before.reward_reserve, after.claims == before.claims,
                 after.dust == before.dust, after.unassigned == before.unassigned)


def credit_reward_frame(before, after, holder):
    return z.And(after.reward_reserve == before.reward_reserve + holder,
                 after.claims == before.claims, after.dust == before.dust,
                 after.unassigned == before.unassigned + holder)


def custody_frame(before, after):
    return z.And(shared_frame(before, after), reward_frame(before, after),
                 after.physical == before.physical, after.fee_reserve == before.fee_reserve,
                 after.globally_reserved == before.globally_reserved, after.backing_reserve == before.backing_reserve,
                 after.treasury == before.treasury, after.staker == before.staker)


def settle_backing(leg, vault_delta=0, inbound=0, outbound=0, protocol=0, staker=0, holder=0):
    # The measured pull/push modifies the source reservation and physical
    # balance. Fee splits only move reservation between accounts.
    return leg._replace(
        vault=leg.vault + vault_delta,
        backing_reserve=leg.backing_reserve + inbound - outbound - protocol - holder,
        physical=leg.physical + inbound - outbound,
        globally_reserved=leg.globally_reserved + inbound - outbound,
        fee_reserve=leg.fee_reserve + protocol,
        treasury=leg.treasury + protocol - staker,
        staker=leg.staker + staker,
        reward_reserve=leg.reward_reserve + holder,
        unassigned=leg.unassigned + holder,
    )


def borrow_asset(leg, which, fee_shares, lock, debt, penalty, staker_fee, holder_fee):
    origin_fee = backing(leg.supply) - backing(leg.supply - fee_shares)
    principal = floor(debt, SCALE)
    ready = z.And(leg.active, getattr(leg, which).lock == 0, fee_shares >= 0, debt > 0,
                  penalty >= 0, debt + penalty <= lock,
                  fee_shares + lock <= leg.supply - total_locks(leg),
                  holder_fee >= 0, staker_fee >= 0, holder_fee + staker_fee <= origin_fee)
    advanced = settle_backing(leg, vault_delta=-origin_fee - principal, outbound=principal,
                              protocol=origin_fee - holder_fee, staker=staker_fee, holder=holder_fee)
    # This projection chooses the borrower as the principal receiver.
    advanced = advanced._replace(supply=leg.supply - fee_shares, outstanding=leg.outstanding + principal,
                                 borrower_cash=leg.borrower_cash + principal,
                                 **{which: LegLoan(lock, debt, penalty, principal)})
    return ready, advanced, origin_fee, principal


leg = symbols(Leg, "leg", selected=symbols(LegLoan, "leg_selected"), sibling=symbols(LegLoan, "leg_sibling"),
              active=z.Bool("active"), any_impaired=z.Bool("any_impaired"), impaired=z.Bool("impaired"))
empty_leg = Leg(*(0 for _ in Leg._fields))._replace(
    selected=EMPTY_LEG_LOAN, sibling=EMPTY_LEG_LOAN, active=True, any_impaired=False, impaired=False,
)
obligation("backingEmpty", True, leg_invariant(empty_leg), True)

issued, fee_shares, amount, minimum, maximum = z.Ints("issued fee_shares amount minimum maximum")
holder_fee, staker_fee, extension_numerator = z.Ints("holder_fee staker_fee extension_numerator")
share_lock, debt_shares, penalty_shares = z.Ints("share_lock debt_shares penalty_shares")
funded, acquired_credit, new_dust, reserved_delta = z.Ints("funded acquired_credit new_dust reserved_delta")
exit_mode, can_fund, claimant_able = z.Bools("exit_mode can_fund claimant_able")
payer_is_borrower = z.Bool("payer_is_borrower")

reserves_present = z.And(leg.claims > 0, leg.dust > 0, leg.fee_reserve > 0, leg.other_reserve > 0,
                         leg.physical > leg.globally_reserved)
other_loan_present = z.And(leg.sibling.lock > 0, leg.sibling.principal > 0, leg.other_principal > 0)
# Concrete rate examples constrain witnesses only. The proof guards use
# raw measured fees and the valid allocation range from production.
EXAMPLE_BUNDLE = 17 * SCALE // 100
selected_example = z.And(leg.supply == 4_991 * EXAMPLE_BUNDLE,
                         leg.selected.lock == 990 * EXAMPLE_BUNDLE,
                         leg.selected.debt == 693 * EXAMPLE_BUNDLE,
                         leg.selected.penalty == 70 * EXAMPLE_BUNDLE)
positive_books = z.And(reserves_present, other_loan_present)
mint_base = backing(leg.supply + issued) - backing(leg.supply)
mint_quote = mint_base + ceil(fee_shares, SCALE)
minted = settle_backing(leg, vault_delta=mint_base, inbound=amount,
                        protocol=amount - mint_base - holder_fee, holder=holder_fee)
minted = minted._replace(supply=leg.supply + issued)
leg_step("backingMint",
         z.And(leg.active, issued > 0, fee_shares >= 0, mint_quote <= maximum,
               amount >= mint_base, holder_fee >= 0, holder_fee <= amount - mint_base),
         minted,
         z.And(mint_base >= 0, loan_frame(leg, minted), shared_frame(leg, minted),
               minted.physical == leg.physical + amount, minted.claims == leg.claims),
         z.And(positive_books, selected_example, issued == 111 * EXAMPLE_BUNDLE,
               fee_shares == 20 * EXAMPLE_BUNDLE, amount == mint_quote, holder_fee > 0, mint_base > 0))

# A basket-wide all-zero principal vector must be rejected. A positive example
# covers that check here. A legitimate zero-principal leg projects as zero.
borrow_ready, advanced, origin_fee, principal = borrow_asset(
    leg, "selected", fee_shares, share_lock, debt_shares, penalty_shares, staker_fee, holder_fee,
)
leg_step("backingBorrow", borrow_ready, advanced,
         z.And(leg_loan_equal(advanced.sibling, leg.sibling), credit_reward_frame(leg, advanced, holder_fee),
               advanced.fee_reserve == leg.fee_reserve + origin_fee - holder_fee,
               shared_frame(leg, advanced), advanced.physical == leg.physical - principal,
               advanced.outstanding == leg.outstanding + principal,
               origin_fee + principal <= leg.vault),
         z.And(positive_books, leg.supply == 4_991 * EXAMPLE_BUNDLE,
               fee_shares == 40 * EXAMPLE_BUNDLE, share_lock == 990 * EXAMPLE_BUNDLE,
               debt_shares == 693 * EXAMPLE_BUNDLE, penalty_shares == 70 * EXAMPLE_BUNDLE,
               origin_fee > 0, principal > 0, debt_shares % SCALE != 0,
               holder_fee == floor(origin_fee * 4500, BPS), staker_fee == floor(origin_fee * 4500, BPS)))


# Extension fees use the ceiling of principal times configured BPS. The
# numerator overapproximates the product within the configured BPS range.
# The wallet projection checks borrower identity, active loan and maturity.
extension_fee = ceil(extension_numerator, BPS)
asset_extended = settle_backing(leg, inbound=amount, protocol=amount - holder_fee,
                                staker=staker_fee, holder=holder_fee)
leg_step("backingExtend",
         z.And(leg.active, leg.selected.lock > 0, extension_numerator >= 0,
               extension_numerator <= leg.selected.principal * BPS,
               amount >= extension_fee, holder_fee >= 0, staker_fee >= 0, holder_fee + staker_fee <= amount),
         asset_extended,
         z.And(loan_frame(leg, asset_extended), credit_reward_frame(leg, asset_extended, holder_fee),
               shared_frame(leg, asset_extended), asset_extended.vault == leg.vault,
               asset_extended.physical == leg.physical + amount,
               asset_extended.fee_reserve == leg.fee_reserve + amount - holder_fee),
         z.And(positive_books, selected_example, extension_numerator == leg.selected.principal * 50,
               extension_numerator % BPS != 0, extension_fee > 0, amount > extension_fee, holder_fee > 0))

def repay_asset(leg, which, amount, payer_is_borrower, staker_fee):
    current = getattr(leg, which)
    ready = z.And(z.Not(leg.impaired), current.lock > 0, amount >= current.principal,
                  z.Implies(current.principal == 0, amount == 0),
                  amount <= z.If(payer_is_borrower, leg.borrower_cash, leg.payer_cash),
                  staker_fee >= 0, staker_fee <= amount - current.principal)
    repaid = settle_backing(leg, vault_delta=current.principal, inbound=amount,
                            protocol=amount - current.principal, staker=staker_fee)
    repaid = repaid._replace(
        outstanding=leg.outstanding - current.principal,
        borrower_cash=leg.borrower_cash - z.If(payer_is_borrower, amount, 0),
        payer_cash=leg.payer_cash - z.If(payer_is_borrower, 0, amount),
        **{which: EMPTY_LEG_LOAN},
    )
    return ready, repaid


asset_repay_ready, asset_repaid = repay_asset(leg, "selected", amount, payer_is_borrower, staker_fee)
leg_step("backingRepay", asset_repay_ready, asset_repaid,
         z.And(leg_loan_equal(asset_repaid.sibling, leg.sibling), reward_frame(leg, asset_repaid),
               shared_frame(leg, asset_repaid), asset_repaid.outstanding == leg.outstanding - leg.selected.principal,
               asset_repaid.physical == leg.physical + amount,
               z.Implies(z.Not(payer_is_borrower),
                         z.And(asset_repaid.borrower_cash == leg.borrower_cash,
                               asset_repaid.payer_cash == leg.payer_cash - amount))),
         z.And(positive_books, selected_example, z.Not(payer_is_borrower),
               amount == leg.selected.principal, amount > 0))

def recover_asset(leg, which, caller_is_borrower, staker_fee, holder_fee):
    current = getattr(leg, which)
    supply = leg.supply - current.debt - current.penalty
    penalty = backing(leg.supply) - backing(supply) - current.principal
    caller_part = floor(penalty * 2_000, BPS)
    protocol_part = penalty - caller_part
    ready = z.And(z.Not(leg.impaired), current.lock > 0, holder_fee >= 0, staker_fee >= 0,
                  holder_fee + staker_fee <= protocol_part)
    recovered = settle_backing(leg, vault_delta=-penalty, outbound=caller_part,
                                protocol=protocol_part - holder_fee, staker=staker_fee, holder=holder_fee)
    recovered = recovered._replace(
        supply=supply, outstanding=leg.outstanding - current.principal,
        borrower_cash=leg.borrower_cash + z.If(caller_is_borrower, caller_part, 0),
        payer_cash=leg.payer_cash + z.If(caller_is_borrower, 0, caller_part),
        **{which: EMPTY_LEG_LOAN},
    )
    return ready, recovered, penalty, caller_part, protocol_part


removed_shares = leg.selected.debt + leg.selected.penalty
new_supply = leg.supply - removed_shares
gross_reduction = backing(leg.supply) - backing(new_supply)
recovery_caller_is_borrower = z.Bool("recovery_caller_is_borrower")
asset_recover_ready, asset_recovered, penalty_underlying, caller_part, protocol_part = recover_asset(
    leg, "selected", recovery_caller_is_borrower, staker_fee, holder_fee,
)
leg_step("backingRecover", asset_recover_ready, asset_recovered,
         z.And(penalty_underlying >= 0, penalty_underlying <= leg.vault, caller_part >= 0, protocol_part >= 0,
               leg_loan_equal(asset_recovered.sibling, leg.sibling),
               credit_reward_frame(leg, asset_recovered, holder_fee),
               shared_frame(leg, asset_recovered), asset_recovered.physical == leg.physical - caller_part,
               asset_recovered.fee_reserve == leg.fee_reserve + protocol_part - holder_fee,
               z.Implies(z.Not(recovery_caller_is_borrower),
                         z.And(asset_recovered.borrower_cash == leg.borrower_cash,
                               asset_recovered.payer_cash == leg.payer_cash + caller_part))),
         z.And(positive_books, selected_example, z.Not(recovery_caller_is_borrower),
               holder_fee == floor(protocol_part * 4500, BPS),
               staker_fee == floor(protocol_part * 4500, BPS),
               leg.selected.lock > removed_shares, penalty_underlying > 0, caller_part > 0,
               protocol_part > 0, leg.selected.debt % SCALE != 0, new_supply % SCALE != 0))

redeem_base = backing(leg.supply) - backing(leg.supply - issued)
redeem_fee = ceil(fee_shares, SCALE)
redeem_payout = z.If(redeem_fee < redeem_base, redeem_base - redeem_fee, 0)
redemption_guard = z.And(issued > 0, issued <= leg.supply - total_locks(leg), exit_mode == leg.any_impaired)
redeemed = settle_backing(leg, vault_delta=-redeem_base, outbound=redeem_payout,
                          protocol=redeem_base - redeem_payout - holder_fee, holder=holder_fee)
redeemed = redeemed._replace(supply=leg.supply - issued)
# The proof derives available backing from remaining supply and locks. The
# production minimum-output check here is independent of that deduction.
leg_step("backingRedeem",
         z.And(redemption_guard, z.Not(leg.impaired), fee_shares >= 0, minimum >= 0,
               minimum <= redeem_payout, holder_fee >= 0, holder_fee <= redeem_base - redeem_payout),
         redeemed,
         z.And(redeem_base >= 0, redeem_base <= leg.vault, redeem_payout >= 0,
               loan_frame(leg, redeemed), shared_frame(leg, redeemed), redeemed.claims == leg.claims,
               redeemed.physical == leg.physical - redeem_payout),
         z.And(positive_books, selected_example, exit_mode, issued == 81 * EXAMPLE_BUNDLE,
               fee_shares == 20 * EXAMPLE_BUNDLE, minimum == redeem_payout, minimum > 0, holder_fee > 0))

impaired = leg._replace(active=False, impaired=True, any_impaired=True)
leg_step("backingImpair", z.Not(leg.impaired), impaired,
         z.And(z.Not(impaired.active), impaired.any_impaired, impaired.impaired, loan_frame(leg, impaired),
               custody_frame(leg, impaired), impaired.vault == leg.vault, impaired.written_off == leg.written_off),
         z.And(selected_example, positive_books, leg.active, leg.vault > 0))

written_off = leg._replace(
    selected=EMPTY_LEG_LOAN, outstanding=leg.outstanding - leg.selected.principal,
    written_off=leg.written_off + leg.selected.principal,
)
leg_step("backingImpairedRepay", z.And(leg.impaired, leg.selected.lock > 0), written_off,
         z.And(leg_loan_equal(written_off.sibling, leg.sibling), custody_frame(leg, written_off),
               written_off.vault == leg.vault, written_off.supply == leg.supply,
               written_off.borrower_cash == leg.borrower_cash, written_off.payer_cash == leg.payer_cash,
               written_off.written_off == leg.written_off + leg.selected.principal),
         z.And(positive_books, selected_example, leg.selected.principal > 0))

impaired_recovery = written_off._replace(supply=new_supply, forgone=leg.forgone + gross_reduction)
leg_step("backingImpairedRecover", z.And(leg.impaired, leg.selected.lock > 0), impaired_recovery,
         z.And(gross_reduction >= 0, leg_loan_equal(impaired_recovery.sibling, leg.sibling),
               custody_frame(leg, impaired_recovery), impaired_recovery.vault == leg.vault,
               impaired_recovery.written_off == leg.written_off + leg.selected.principal,
               impaired_recovery.forgone == leg.forgone + gross_reduction),
         z.And(positive_books, selected_example, leg.selected.principal > 0, gross_reduction > 0))

# Impaired redemption skips all asset effects, including reads of the asset.
# The forgone amount is ghost bookkeeping for shares burned with no payout.
impaired_redemption = leg._replace(supply=leg.supply - issued, forgone=leg.forgone + redeem_base)
leg_step("backingImpairedRedeem", z.And(redemption_guard, leg.impaired, minimum == 0), impaired_redemption,
         z.And(redeem_base >= 0, loan_frame(leg, impaired_redemption), custody_frame(leg, impaired_redemption),
               impaired_redemption.vault == leg.vault, impaired_redemption.written_off == leg.written_off,
               impaired_redemption.forgone == leg.forgone + redeem_base),
         z.And(positive_books, selected_example, issued == 81 * EXAMPLE_BUNDLE, redeem_base > 0))


# FV3 supplies the entitlement partition. Here it is consumed through a
# custody interface: assigning whole credit and dust draws from unassigned
# backing. Explicit funding may roll maturities and routes any available dust.
all_dust = leg.dust + new_dust
reward_funded = leg._replace(
    physical=leg.physical + funded, globally_reserved=leg.globally_reserved + funded,
    reward_reserve=leg.reward_reserve + funded - all_dust,
    claims=leg.claims + acquired_credit, unassigned=leg.unassigned + funded - acquired_credit - new_dust,
    dust=0, fee_reserve=leg.fee_reserve + all_dust, treasury=leg.treasury + all_dust,
)
leg_step("custodyFund",
         z.And(z.Not(leg.impaired), can_fund, funded > 0, acquired_credit >= 0, new_dust >= 0,
               acquired_credit + new_dust <= leg.unassigned + funded),
         reward_funded,
         z.And(loan_frame(leg, reward_funded), shared_frame(leg, reward_funded), reward_funded.vault == leg.vault,
               reward_funded.physical == leg.physical + funded,
               reward_funded.reward_reserve + reward_funded.fee_reserve == leg.reward_reserve + leg.fee_reserve + funded),
         z.And(positive_books, funded > acquired_credit, acquired_credit > 0, new_dust > 0))

claimed = leg._replace(
    physical=leg.physical - amount, globally_reserved=leg.globally_reserved - amount,
    reward_reserve=leg.reward_reserve - amount, claims=leg.claims - amount,
)
leg_step("custodyClaim", z.And(claimant_able, amount > 0, amount <= leg.claims), claimed,
         z.And(loan_frame(leg, claimed), shared_frame(leg, claimed), claimed.vault == leg.vault,
               claimed.physical == leg.physical - amount, claimed.fee_reserve == leg.fee_reserve),
         z.And(positive_books, amount < leg.claims, leg.impaired))

routed = leg._replace(
    reward_reserve=leg.reward_reserve - leg.dust, dust=0,
    fee_reserve=leg.fee_reserve + leg.dust, treasury=leg.treasury + leg.dust,
)
leg_step("custodyRouteDust", leg.dust > 0, routed,
         z.And(loan_frame(leg, routed), shared_frame(leg, routed), routed.vault == leg.vault,
               routed.physical == leg.physical, routed.globally_reserved == leg.globally_reserved,
               routed.claims == leg.claims, routed.staker == leg.staker),
         positive_books)

# Model funded treasury withdrawals up to the available credit. The witness
# exercises the full withdrawal performed by distributeTreasuryFees.
fee_withdrawn = leg._replace(
    physical=leg.physical - amount, globally_reserved=leg.globally_reserved - amount,
    fee_reserve=leg.fee_reserve - amount, treasury=leg.treasury - amount,
)
leg_step("custodyWithdrawFee", z.And(amount > 0, amount <= leg.treasury), fee_withdrawn,
         z.And(loan_frame(leg, fee_withdrawn), shared_frame(leg, fee_withdrawn), reward_frame(leg, fee_withdrawn),
               fee_withdrawn.vault == leg.vault, fee_withdrawn.staker == leg.staker),
         z.And(positive_books, leg.staker > 0, amount == leg.treasury))

donated = leg._replace(physical=leg.physical + amount)
leg_step("custodyDonate", amount > 0, donated,
         z.And(loan_frame(leg, donated), reward_frame(leg, donated), donated.vault == leg.vault,
               donated.physical - donated.globally_reserved == leg.physical - leg.globally_reserved + amount),
         z.And(positive_books, leg.vault > 0))

other_book = leg._replace(other_reserve=leg.other_reserve + reserved_delta,
                          globally_reserved=leg.globally_reserved + reserved_delta)
leg_step("custodySharedReservation",
         z.And(leg.other_reserve + reserved_delta >= 0, reserved_delta <= leg.physical - leg.globally_reserved),
         other_book,
         z.And(loan_frame(leg, other_book), reward_frame(leg, other_book), other_book.vault == leg.vault,
               other_book.fee_reserve == leg.fee_reserve, other_book.physical == leg.physical,
               other_book.physical - other_book.globally_reserved
               == leg.physical - leg.globally_reserved - reserved_delta),
         z.And(positive_books, reserved_delta > 0, reserved_delta < leg.physical - leg.globally_reserved))


# Bounded refinement for the same two loans and actors in both projections.
# Each raw share contributes 17/100 of a raw asset unit on this leg. The
# init state supplies the funded, previously accrued reward position and
# other custody classes. Both loans are created by the transition functions.
# The exact historic claim checks below use the all-treasury credit projection.
# The individual backing steps above separately include both reward allocations.
def linked(wallet, asset):
    return z.And(
        credit_invariant(wallet), leg_invariant(asset),
        asset.supply == wallet.supply * EXAMPLE_BUNDLE,
        asset.other_locked == (wallet.borrower_other_locks + wallet.payer.locked + wallet.other_locked)
        * EXAMPLE_BUNDLE,
        asset.selected.lock == wallet.selected.lock * EXAMPLE_BUNDLE,
        asset.selected.debt == wallet.selected.debt * EXAMPLE_BUNDLE,
        asset.selected.penalty == wallet.selected.penalty * EXAMPLE_BUNDLE,
        asset.sibling.lock == wallet.sibling.lock * EXAMPLE_BUNDLE,
        asset.sibling.debt == wallet.sibling.debt * EXAMPLE_BUNDLE,
        asset.sibling.penalty == wallet.sibling.penalty * EXAMPLE_BUNDLE,
        earned(wallet.borrower) + earned(wallet.payer) <= asset.claims,
    )


trace_dust, trace_unassigned, trace_other, trace_donation, trace_payer_cash = z.Ints(
    "trace_dust trace_unassigned trace_other trace_donation trace_payer_cash"
)
seed_backing = backing(seed.supply * EXAMPLE_BUNDLE)
seed_claims = earned(seed.borrower) + earned(seed.payer) + 1
seed_rewards = seed_claims + trace_dust + trace_unassigned
seed_reservations = seed_backing + seed_rewards + 8 + trace_other
asset_seed = empty_leg._replace(
    supply=seed.supply * EXAMPLE_BUNDLE, vault=seed_backing, backing_reserve=seed_backing,
    reward_reserve=seed_rewards, claims=seed_claims, dust=trace_dust, unassigned=trace_unassigned,
    fee_reserve=8, treasury=3, staker=5, globally_reserved=seed_reservations,
    other_reserve=trace_other, physical=seed_reservations + trace_donation, payer_cash=trace_payer_cash,
)
asset_seed_ready, first_asset, first_origin_fee, first_principal = borrow_asset(
    asset_seed, "selected", *(qty * EXAMPLE_BUNDLE for qty in selected_quote), 0, 0,
)
asset_sibling_ready, both_assets, second_origin_fee, second_principal = borrow_asset(
    first_asset, "sibling", *(qty * EXAMPLE_BUNDLE for qty in sibling_quote), 0, 0,
)


def close_linked(wallet, asset, which, at, terminal):
    shares_ready, after_wallet = close_shares(wallet, which, at, terminal)
    if terminal == REPAID:
        principal = getattr(asset, which).principal
        asset_ready, after_asset = repay_asset(asset, which, principal, False, 0)
        payer_delta = -principal
        fee_delta = 0
    else:
        asset_ready, after_asset, _, caller_amount, fee_delta = recover_asset(asset, which, False, 0, 0)
        payer_delta = caller_amount
    return z.And(shares_ready, asset_ready), after_wallet, after_asset, payer_delta, fee_delta


def linked_close_order(name, repay_first):
    # The same ID is paid by the third party and the other ID is recovered
    # by that actor in both orderings. Reverse only the transaction order.
    first_id, second_id = ("selected", "sibling") if repay_first else ("sibling", "selected")
    first_terminal, second_terminal = (REPAID, RECOVERED) if repay_first else (RECOVERED, REPAID)
    first_ready, first_wallet, first_leg, first_cash, first_fee = close_linked(
        two_open, both_assets, first_id, at, first_terminal,
    )
    second_ready, final_wallet, final_leg, second_cash, second_fee = close_linked(
        first_wallet, first_leg, second_id, later, second_terminal,
    )
    post = z.And(
        linked(first_seed, first_asset), linked(two_open, both_assets),
        linked(first_wallet, first_leg), linked(final_wallet, final_leg),
        same_loan(getattr(first_wallet, second_id), getattr(two_open, second_id)),
        leg_loan_equal(getattr(first_leg, second_id), getattr(both_assets, second_id)),
        first_wallet.borrower.locked == getattr(two_open, second_id).lock,
        earned(first_wallet.borrower) == earned(seed.borrower), earned(first_wallet.payer) == earned(seed.payer),
        earned(final_wallet.borrower) == earned(seed.borrower), earned(final_wallet.payer) == earned(seed.payer),
        reward_frame(both_assets, first_leg), reward_frame(both_assets, final_leg),
        shared_frame(both_assets, first_leg), shared_frame(both_assets, final_leg),
        first_leg.borrower_cash == first_principal + second_principal,
        final_leg.borrower_cash == first_principal + second_principal,
        first_leg.payer_cash == both_assets.payer_cash + first_cash,
        final_leg.payer_cash == both_assets.payer_cash + first_cash + second_cash,
        first_leg.physical == both_assets.physical - first_cash,
        final_leg.physical == both_assets.physical - first_cash - second_cash,
        first_leg.fee_reserve == both_assets.fee_reserve + first_fee,
        final_leg.fee_reserve == both_assets.fee_reserve + first_fee + second_fee,
        final_leg.outstanding == 0, final_wallet.borrower.locked == 0,
        final_wallet.selected.status == REPAID, final_wallet.sibling.status == RECOVERED,
        closed_forever(final_wallet, "selected"), closed_forever(final_wallet, "sibling"),
    )
    witness = z.And(
        first_principal > 0, second_principal > 0, first_origin_fee > 0, second_origin_fee > 0,
        two_open.borrower.balance > two_open.borrower.locked,
        earned(seed.borrower) > 0, earned(seed.payer) > 0,
        first_wallet.borrower.locked > 0, final_wallet.borrower.balance > 0,
        both_assets.supply % SCALE != 0, final_leg.supply % SCALE != 0,
        (second_cash if repay_first else first_cash) > 0,
        (first_cash if repay_first else second_cash) < 0, first_fee + second_fee > 0,
        final_leg.vault > 0, final_leg.reward_reserve > 0, final_leg.fee_reserve > 0,
        final_leg.other_reserve > 0, trace_dust > 0, trace_unassigned > 0, trace_donation > 0, later > at,
    )
    obligation(name, z.And(linked(seed, asset_seed), seed_ready, sibling_ready, asset_seed_ready,
                           asset_sibling_ready, first_ready, second_ready), post, witness)


linked_close_order("creditBackingRepayThenRecover", True)
linked_close_order("creditBackingRecoverThenRepay", False)

assert all(row["reach"] == "sat" and row["negated"] == "unsat" for row in RESULTS)
print(len(RESULTS), "nonvacuous obligations proved", flush=True)
