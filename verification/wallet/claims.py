"""Per-position claim refinement and induction over a beneficiary batch.

The projection uses history.py's normalized entitlement and masks.py's
positional mask and atomic commit assumptions. Amounts are mathematical
integers with successful ledger arithmetic presumed representable. The
history model relates the scaled growth terms to index and weight. Successful
transfers are exact and non-reentrant.
"""

import z3 as z

from masks import MASK_WIDTH, MAX_POSITIONS
from obligations import finish, obligation

RAY = 10**27
MAX_ACCOUNTS = 20

# Distinct configured assets, with shares at position zero, have one
# coordinate per position regardless of the ordering of constituents.
count, position, mask = z.BitVecs("count position mask", MASK_WIDTH)
selected = mask & (z.BitVecVal(1, MASK_WIDTH) << position) != 0
mask_ok = z.And(
    z.UGE(count, 2), z.ULE(count, MAX_POSITIONS), z.ULT(position, count),
    mask != 0, z.ULT(mask, z.BitVecVal(1, MASK_WIDTH) << count),
)
mature, pending, stored, fraction, mature_growth, pending_growth = z.Ints(
    "mature pending stored fraction mature_growth pending_growth"
)
same_period, due, recorded = z.Bools("same_period due recorded")
state = z.And(
    mature >= 0, pending >= 0, stored >= 0, fraction >= 0, fraction < RAY,
    mature_growth >= 0, pending_growth >= 0,
    z.Implies(mature == 0, mature_growth == 0),
    z.Implies(recorded, due),
    z.Implies(z.Not(recorded), pending_growth == 0),
    z.Implies(due, pending > 0),
)
# A newly rolled cohort snapshots the current index without prior growth.
# A previously rolled cohort uses the activation index already cached.
mature_raw = z.If(same_period, fraction, 0) + mature_growth
pending_raw = z.If(recorded, pending_growth, 0)
eager_scaled = stored * RAY + mature_raw + pending_raw
# _unsettled normalizes each contribution, passing carry to the next.
after_roll_pending = mature_raw % RAY + z.If(due, pending_growth, 0)
normalized = stored + mature_raw / RAY + after_roll_pending / RAY
carry = after_roll_pending % RAY
rolled_now = z.And(due, z.Not(recorded))
accrued_since_roll = z.And(recorded, pending_growth > 0)
whole_and_carry = z.And(
    normalized == eager_scaled / RAY, carry == eager_scaled % RAY,
    eager_scaled == normalized * RAY + carry, carry >= 0, carry < RAY,
)
obligation(
    "claimNewMaturityPreservesEntitlement",
    z.And(state, rolled_now),
    whole_and_carry,
    z.And(mature > 0, mature_growth == RAY + 1, same_period, fraction > 0),
)
obligation(
    "claimCachedMaturityPreservesEntitlement",
    z.And(state, recorded),
    whole_and_carry,
    z.And(accrued_since_roll, mature_growth == RAY - 1, pending_growth == 2, same_period, fraction == 0),
)

# An unselected position only gets written when the wallet synchronizes.
# A same-block share payout adds immature weight without an index delta.
shares_paid = z.Int("shares_paid")
represented_scaled = z.If(z.Or(selected, due), normalized * RAY + carry, eager_scaled)
paid = z.If(selected, normalized, 0)
next_scaled = represented_scaled - paid * RAY
next_mature = mature + z.If(due, pending, 0)
next_pending = z.If(due, 0, pending) + shares_paid
payout_guard = z.And(
    mask_ok, state, shares_paid >= 0,
    z.Implies(mask & 1 == 0, shares_paid == 0),
    z.Implies(position == 0, shares_paid == paid),
)
obligation(
    "claimUnselectedPositionFrame",
    z.And(payout_guard, z.Not(selected)),
    z.And(
        paid == 0, next_scaled == eager_scaled, next_scaled % RAY == eager_scaled % RAY,
        next_mature + next_pending == mature + pending + shares_paid,
    ),
    z.And(count == MAX_POSITIONS, position == 16, mask == 1, shares_paid > 0, accrued_since_roll, stored > 0),
)
obligation(
    "claimSelectedClearsWholeCreditOnly",
    z.And(payout_guard, selected),
    z.And(
        paid == eager_scaled / RAY, next_scaled == eager_scaled % RAY, next_scaled / RAY == 0,
        next_mature + next_pending == mature + pending + shares_paid,
    ),
    z.And(position == 0, shares_paid > 0, rolled_now, mature_growth == RAY + 1, same_period),
)

# After a selected checkpoint, the only same-time entitlement is the
# normalized carry. This remains true after receiving the selected shares.
obligation(
    "claimRepeatAfterShareReceipt",
    z.And(payout_guard, selected),
    z.And(next_scaled >= 0, next_scaled < RAY, next_scaled / RAY == 0),
    z.And(position == 0, shares_paid > 0, accrued_since_roll, carry > 0),
)

reserve, physical, backing, fees, dust, assigned_on_roll = z.Ints(
    "reserve physical backing fees dust assigned_on_roll"
)
swept = z.If(selected, dust + assigned_on_roll, 0)
reserve_after = reserve - paid - swept
dust_after = dust + assigned_on_roll - swept
obligation(
    "claimRollDustAndReservationFrame",
    z.And(
        payout_guard, dust >= 0, assigned_on_roll >= 0, fees >= 0, backing >= 0,
        reserve >= normalized + dust + assigned_on_roll, physical >= reserve + fees + backing,
    ),
    z.And(
        reserve_after >= next_scaled / RAY + dust_after,
        physical - paid - (reserve_after + fees + swept + backing) == physical - reserve - fees - backing,
        z.Implies(z.Not(selected), z.And(reserve_after == reserve, swept == 0, dust_after == dust + assigned_on_roll)),
    ),
    z.And(z.Not(selected), rolled_now, assigned_on_roll > 0, backing > 0, normalized > 0),
)

# Induct over a prefix of claimForMany. For an arbitrary tracked wallet, seen
# means this authorized receiver has already been visited in the prefix.
# A zero-entitlement beneficiary still counts as a visit.
length, step = z.Ints("length step")
wallet, account, caller = z.Ints("wallet account caller")
opening, remaining, received, total = z.Ints("opening remaining received total")
seen, allowed = z.Bools("seen allowed")
addresses = z.And(wallet >= 0, account >= 0, caller >= 0)
bound = z.And(length >= 0, length <= MAX_ACCOUNTS, step >= 0, step <= length)
visit = z.And(allowed, account == wallet)


def wallet_invariant(credit, balance_delta, visited):
    return z.And(credit == z.If(visited, 0, opening), balance_delta == z.If(visited, opening, 0))


# The first visit reads the normalized whole entitlement irrespective of
# which side of lazy maturity activation the wallet started on.
obligation(
    "claimBatchOpeningCreditMatchesEntitlement",
    z.And(state, opening == normalized),
    z.And(opening == eager_scaled / RAY, wallet_invariant(normalized, 0, False)),
    z.And(accrued_since_roll, normalized > 0, carry > 0),
)

local_amount = z.If(visit, remaining, 0)
obligation(
    "claimBatchVisitPreservesBeneficiaryFrame",
    z.And(bound, step < length, addresses, opening >= 0, wallet_invariant(remaining, received, seen)),
    z.And(
        wallet_invariant(remaining - local_amount, received + local_amount, z.Or(seen, visit)),
        z.Implies(z.Or(seen, z.Not(visit)), local_amount == 0),
        z.Implies(z.And(caller == wallet, account != wallet), received + local_amount == received),
    ),
    z.And(length == MAX_ACCOUNTS, step == MAX_ACCOUNTS - 1, seen, visit, opening > 0, caller != wallet),
)
obligation(
    "claimBatchOptOutKeepsCredit",
    z.And(bound, step < length, addresses, account == wallet, z.Not(allowed), opening >= 0,
          wallet_invariant(remaining, received, seen)),
    z.And(local_amount == 0, wallet_invariant(remaining, received, z.Or(seen, visit))),
    z.And(caller != wallet, z.Not(seen), opening > 0),
)

# Apply the prefix invariant at the current account. At a fixed timestamp,
# a repeated visit cannot earn new whole credit.
amount = z.If(allowed, remaining, 0)
tentative_reserve = reserve - total
tentative_physical = physical - total
incompatible = z.Bool("incompatible")
failed = z.And(amount > 0, incompatible)
transaction = z.And(
    bound, step < length, addresses, account == wallet, opening >= 0,
    wallet_invariant(remaining, received, seen), total >= received,
    reserve >= total + remaining + dust, dust >= 0, physical >= reserve + fees + backing,
    fees >= 0, backing >= 0,
)
expected_amount = z.If(z.And(allowed, z.Not(seen)), opening, 0)
obligation(
    "claimBatchPrefixPayoutConservation",
    z.And(transaction, z.Not(failed)),
    z.And(
        amount == expected_amount,
        wallet_invariant(remaining - amount, received + amount, z.Or(seen, allowed)),
        tentative_reserve - amount >= remaining - amount + dust,
        tentative_physical - amount - (tentative_reserve - amount + fees + backing)
            == physical - (reserve + fees + backing),
        tentative_reserve - amount + total + amount == reserve,
    ),
    z.And(step > 0, total > 0, amount > 0, z.Not(seen), caller != wallet),
)

# A distinct tracked wallet can be a previously paid beneficiary, the
# submitter, an opted-out recipient, or an account outside the list.
tracked, tracked_opening, tracked_remaining, tracked_received = z.Ints(
    "tracked tracked_opening tracked_remaining tracked_received"
)
tracked_seen, tracked_allowed = z.Bools("tracked_seen tracked_allowed")


def tracked_invariant(credit, balance_delta, visited):
    return z.And(
        credit == z.If(visited, 0, tracked_opening),
        balance_delta == z.If(visited, tracked_opening, 0),
    )


tracked_prefix = z.And(
    tracked >= 0, tracked != account, tracked_opening >= 0,
    tracked_invariant(tracked_remaining, tracked_received, tracked_seen),
    z.Implies(tracked_seen, tracked_allowed),
    total >= received + tracked_received,
    reserve >= total + remaining + tracked_remaining + dust,
)

# The dust reclassification happens once after the beneficiary loop.
done_total = total + amount
final_step = step + 1 == length
obligation(
    "claimBatchSuccessfulEndpointRoutesDust",
    z.And(transaction, tracked_prefix, final_step, z.Not(failed)),
    z.And(
        reserve - done_total - dust >= remaining - amount + tracked_remaining,
        reserve - done_total - dust + done_total + dust == reserve,
        physical - done_total - (reserve - done_total - dust + fees + dust + backing)
            == physical - (reserve + fees + backing),
        tracked_invariant(tracked_remaining, tracked_received, tracked_seen),
    ),
    z.And(length == MAX_ACCOUNTS, total > 0, amount > 0, dust > 0, tracked_received > 0),
)
empty_reserve = reserve - dust
obligation(
    "claimEmptyBatchRoutesOnlyDust",
    z.And(bound, length == 0, total == 0, dust >= 0, opening >= 0, reserve >= opening + dust,
          remaining == opening, received == 0, physical >= reserve + fees + backing),
    z.And(
        empty_reserve >= opening,
        physical - (empty_reserve + fees + dust + backing) == physical - (reserve + fees + backing),
        wallet_invariant(remaining, received, False),
    ),
    z.And(dust > 0, opening > 0, backing > 0),
)

# EVM rollback is the atomic commit premise. A transfer can fail at any
# index in the prefix. Only a successful transaction exposes tentative effects.
publish = z.And(final_step, z.Not(failed))
committed = z.If(publish, done_total, 0)
endpoint_dust = z.If(publish, dust, 0)
endpoint_reserve = reserve - committed - endpoint_dust
endpoint_credit = z.If(publish, remaining - amount, opening)
endpoint_balance = z.If(publish, received + amount, 0)
endpoint_tracked_credit = z.If(publish, tracked_remaining, tracked_opening)
endpoint_tracked_balance = z.If(publish, tracked_received, 0)
endpoint_physical = physical - committed
rolled_back = z.And(
    endpoint_reserve == reserve, endpoint_physical == physical, endpoint_dust == 0,
    wallet_invariant(endpoint_credit, endpoint_balance, False),
    tracked_invariant(endpoint_tracked_credit, endpoint_tracked_balance, False),
)
prior_payout = z.And(step > 0, total > 0, tracked_received > 0, amount > 0)
obligation(
    "claimBatchLateFailureRollsBackPrefix",
    z.And(transaction, tracked_prefix, failed),
    rolled_back,
    z.And(length == MAX_ACCOUNTS, final_step, prior_payout, dust > 0, caller == tracked),
)

# A compatible retry from the exact restored pre-state replays the same
# deterministic prefix. Its debits restore the prefix invariant for both
# the failing account and the distinct tracked wallet.
retry_payout = z.If(allowed, endpoint_credit - received, 0)
retry_reserve = endpoint_reserve - total - retry_payout - dust
retry_balance = endpoint_balance + received + retry_payout
retry_tracked_credit = endpoint_tracked_credit - tracked_received
retry_tracked_balance = endpoint_tracked_balance + tracked_received
obligation(
    "claimBatchRetryMatchesSuccessfulFold",
    z.And(transaction, tracked_prefix, final_step, failed),
    z.And(
        retry_payout == expected_amount,
        wallet_invariant(endpoint_credit - received - retry_payout, retry_balance, z.Or(seen, allowed)),
        tracked_invariant(retry_tracked_credit, retry_tracked_balance, tracked_seen),
        retry_reserve == reserve - done_total - dust,
        endpoint_physical - total - retry_payout - (retry_reserve + fees + dust + backing)
            == physical - (reserve + fees + backing),
    ),
    z.And(prior_payout, dust > 0, length == MAX_ACCOUNTS, caller != account, caller != tracked),
)

finish()
