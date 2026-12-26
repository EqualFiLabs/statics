"""Wallet reward accrual over a basket, an asset and an arbitrary cohort.

Integer rules model the ledger at successful transaction boundaries. Products
that multiply two inputs use separate order and distributivity lemmas over
reals, which include all integer valuations. At the call boundary the model
assumes monotonic, representable timestamps and periods, authentic token
balance notifications, and successful checked custody operations. The model
does not execute Solidity or establish deployment reachability.
"""

from dataclasses import dataclass, replace

import z3 as z

from obligations import finish, obligation


RAY = 10**27
WORD = 2**256
MAX_WORD = WORD - 1
HOUR = 3600
DELAY = 24 * HOUR
SLOTS = 25


def index_rules(prove):
    # Arithmetic bridges for the linear Euclidean rules. Multiplication by
    # positive supply preserves order and separates distinct integer quotients
    # by at least one supply. The maturing-wallet and funding folds use the
    # same distributivity law to multiply an arbitrary sum of weights.
    left, right, scale = z.Reals("left right scale")
    prove(
        "accrualProductOrder",
        scale > 0,
        z.And(
            z.Implies(left <= right, left * scale <= right * scale),
            z.Implies(left >= right + 1, left * scale >= right * scale + scale),
        ),
        z.And(scale > 1, left == right + 1, right > 0),
    )
    prove(
        "accrualProductAdditivity",
        z.And(left >= 0, right >= 0, scale >= 0),
        (left + right) * scale == left * scale + right * scale,
        z.And(left > 0, right > 0, scale > 0),
    )

    # Math.add512 splits a low-word sum and increments the high word by 0 or 1.
    # _indexFits compares the exact results of two such operations.
    lh, ll, lc, rh, rl, rc = z.Ints("lh ll lc rh rl rc")
    limbs = z.And(*(z.And(value >= 0, value < WORD) for value in (lh, ll, lc, rh, rl, rc)))
    next_lh = lh + z.If(ll + lc >= WORD, 1, 0)
    next_ll = z.If(ll + lc >= WORD, ll + lc - WORD, ll + lc)
    next_rh = rh + z.If(rl + rc >= WORD, 1, 0)
    next_rl = z.If(rl + rc >= WORD, rl + rc - WORD, rl + rc)
    lhs = WORD * lh + ll + lc
    rhs = WORD * rh + rl + rc
    lex = z.Or(next_lh < next_rh, z.And(next_lh == next_rh, next_ll <= next_rl))
    prove(
        "accrualWideComparison",
        z.And(limbs, lhs < WORD**2, rhs < WORD**2),
        z.And(
            next_lh < WORD, next_rh < WORD,
            next_ll >= 0, next_ll < WORD, next_rl >= 0, next_rl < WORD,
            WORD * next_lh + next_ll == lhs,
            WORD * next_rh + next_rl == rhs,
            lex == (lhs <= rhs),
        ),
        z.And(ll + lc >= WORD, rl + rc < WORD, next_lh == next_rh, next_ll == next_rl),
    )

    amount, supply, carry, room, room_product = z.Ints("amount supply carry room room_product")
    # ProductOrder gives room * supply <= MAX_WORD * supply. The limb proof
    # uses that bound without requiring a solver to bit-blast 256-bit products.
    prove(
        "accrualWideBounds",
        z.And(
            amount >= 0, amount <= MAX_WORD, carry >= 0, carry < WORD,
            supply > 0, supply <= MAX_WORD, room >= 0, room <= MAX_WORD,
            room_product >= 0, room_product <= MAX_WORD * supply,
        ),
        z.And(
            amount * RAY + carry < WORD**2,
            room_product + supply - 1 < WORD**2,
        ),
        z.And(amount == MAX_WORD, supply == MAX_WORD, room == MAX_WORD,
              room_product == MAX_WORD**2, carry == supply - 1),
    )

    # If q and r are the Euclidean quotient and remainder of the exact
    # numerator, compare q*supply+r to the exact wide limit. ProductOrder
    # supplies the two order facts about q*supply and room*supply.
    q, qs, r, indexed = z.Ints("quotient quotient_product rem indexed")
    capacity_state = z.And(
        supply > 0, supply <= MAX_WORD, room >= 0, room <= MAX_WORD,
        q >= 0, qs >= 0, r >= 0, r < supply, room_product >= 0,
        indexed >= 0, indexed <= MAX_WORD, amount > 0, amount <= MAX_WORD,
        carry >= 0, carry < supply, qs + r == amount * RAY + carry,
        z.If(q <= room, qs <= room_product, qs >= room_product + supply),
    )
    fits = z.And(amount <= MAX_WORD - indexed, amount * RAY + carry <= room_product + supply - 1)
    representable = z.And(indexed + amount <= MAX_WORD, MAX_WORD - room + q <= MAX_WORD)
    prove(
        "accrualCapacityExact",
        capacity_state,
        fits == representable,
        z.And(fits, q == room, r == supply - 1, indexed + amount == MAX_WORD,
              supply == RAY, q == amount, qs == RAY * q, room_product == RAY * room),
    )
    prove(
        "accrualCapacityRejectsFirstOverflow",
        z.And(capacity_state, z.Or(q > room, indexed + amount > MAX_WORD)),
        z.And(z.Not(fits), z.Not(representable)),
        z.And(q == room + 1, r == 0, indexed + amount == MAX_WORD,
              supply == RAY, carry == 0, q == amount, qs == RAY * q, room_product == RAY * room),
    )

    base_product, base_remainder = z.Ints("base_product base_remainder")
    # LibIndexMath.indexDelta starts with mulDiv and mulmod. An incoming
    # normalized carry can increment the quotient at most once.
    rounded = base_remainder >= supply - carry
    increase_product = base_product + z.If(rounded, supply, 0)
    residue = z.If(rounded, base_remainder - (supply - carry), base_remainder + carry)
    prove(
        "accrualNormalizeIndexDelta",
        z.And(supply > 0, amount > 0, carry >= 0, carry < supply, base_product >= 0,
              base_remainder >= 0, base_remainder < supply,
              amount * RAY == base_product + base_remainder),
        z.And(residue >= 0, residue < supply, increase_product + residue == amount * RAY + carry),
        z.And(rounded, residue > 0, supply == 3, amount == 2, base_product == 2 * RAY - 2),
    )

    # The capacity preview applies the exact per-book portion of
    # _rollMaturities. The ring rules justify that a positive due sum is the
    # only way effective supply can differ from recorded eligible supply.
    stored, activated, residue_before = z.Ints("stored_supply activated_supply residue_before")
    due_supply = stored + activated
    flush = due_supply != stored
    effective_indexed = z.If(flush, indexed - residue_before / RAY, indexed)
    effective_residue = z.If(flush, 0, residue_before)
    actual_indexed = indexed - z.If(activated > 0, residue_before / RAY, 0)
    actual_residue = z.If(activated > 0, 0, residue_before)
    prove(
        "accrualCapacityAfterRollover",
        z.And(
            stored >= 0, activated >= 0, due_supply > 0, due_supply <= MAX_WORD,
            indexed >= 0, indexed <= MAX_WORD, residue_before >= 0,
            residue_before <= indexed * RAY, z.If(stored == 0, residue_before == 0, residue_before < stored),
        ),
        z.And(
            effective_indexed == actual_indexed, effective_residue == actual_residue,
            actual_indexed >= 0, actual_indexed <= MAX_WORD, actual_residue >= 0,
            actual_residue < due_supply,
        ),
        z.And(activated > 0, residue_before >= RAY, residue_before % RAY > 0),
    )

    # Same supply, same live period and no intervening flush. Use the
    # actual quotient products. Real arithmetic broadens the domain, with
    # the integer separation law retained for the candidate quotients.
    first, second, split_supply, original, intermediate, final = z.Reals(
        "first second split_supply original intermediate final"
    )
    single_q, first_q, second_q, single_r = z.Reals("single_q first_q second_q single_r")
    split_q = first_q + second_q
    first_product = first_q * split_supply
    second_product = second_q * split_supply
    single_product = single_q * split_supply
    prove(
        "accrualSplitFunding",
        z.And(
            split_supply > 0, first > 0, second > 0,
            *(z.And(value >= 0, value < split_supply) for value in (original, intermediate, final, single_r)),
            first_q >= 0, second_q >= 0, single_q >= 0,
            first_product + intermediate == first * RAY + original,
            second_product + final == second * RAY + intermediate,
            single_product + single_r == (first + second) * RAY + original,
            z.Or(split_q <= single_q - 1, split_q == single_q, split_q >= single_q + 1),
        ),
        z.And(split_q == single_q, final == single_r, first_product + second_product == single_product),
        z.And(split_supply == 3, first == 1, second == 1, original == 1, intermediate == 2, final == 0,
              first_q == (RAY - 1) // 3, second_q == (RAY + 2) // 3),
    )


def eligibility_rules(prove):
    last, now, epoch, other = z.Ints("last now epoch other")
    last_window = z.And(last >= 0, epoch > last, epoch <= last + SLOTS)
    elapsed = z.If(now - last < SLOTS, now - last, SLOTS)
    scanned = z.And(epoch > last, epoch <= last + elapsed)
    prove(
        "accrualRingCoversIdle",
        z.And(last_window, now >= last),
        scanned == (epoch <= now),
        z.And(now >= last + 2 * SLOTS, epoch == last + SLOTS),
    )
    prove(
        "accrualRingLiveSlotsDistinct",
        z.And(last_window, other > last, other <= last + SLOTS, other != epoch),
        epoch % SLOTS != other % SLOTS,
        z.And(epoch == last + SLOTS, other == last + 1, epoch % SLOTS == 0),
    )

    new_epoch, cohort = z.Ints("new_epoch cohort")
    weights = z.Array("ring_weights", z.IntSort(), z.IntSort())
    checkpoints = z.Array("activation_checkpoints", z.IntSort(), z.IntSort())
    snapshot = z.Int("checkpoint")
    slot = epoch % SLOTS
    cleared = z.Store(weights, slot, 0)
    reused = z.Store(cleared, new_epoch % SLOTS, cohort)
    activated = z.Store(checkpoints, epoch, snapshot)
    prove(
        "accrualRingReusePreservesCheckpoint",
        z.And(last_window, now >= epoch, new_epoch > now, new_epoch <= now + SLOTS,
              new_epoch % SLOTS == slot, weights[slot] > 0, cohort > 0,
              snapshot > 0, snapshot <= epoch, checkpoints[new_epoch] == 0),
        z.And(
            cleared[slot] == 0, reused[slot] == cohort,
            activated[epoch] == snapshot, activated[new_epoch] == 0,
            z.Implies(other % SLOTS != slot, reused[other % SLOTS] == weights[other % SLOTS]),
            z.Implies(other != epoch, activated[other] == checkpoints[other]),
        ),
        z.And(epoch == last + SLOTS, now == epoch, new_epoch == epoch + SLOTS, cohort != weights[slot]),
    )

    # weightedPendingStart caps the old age before taking a weighted mean
    # with newly received age-zero shares. Floor can only lower that mean.
    pending_real, added_real, prior_age, effective_age = z.Reals(
        "pending_real added_real prior_age effective_age"
    )
    prove(
        "accrualWeightedAgeBelowDelay",
        z.And(
            pending_real >= 0, added_real > 0, prior_age >= 0, prior_age <= DELAY,
            effective_age >= 0,
            effective_age * (pending_real + added_real) <= pending_real * prior_age,
        ),
        effective_age < DELAY,
        z.And(pending_real == 3, added_real == 1, prior_age == DELAY, effective_age == 3 * DELAY // 4),
    )

    # Once a wallet has synchronized, only the delay and the rounded
    # effective age determine where a top-up fits in the future ring.
    timestamp, age = z.Ints("timestamp age")
    epoch_at = (timestamp - age + DELAY + HOUR - 1) / HOUR
    prove(
        "accrualTopupStaysInFutureRing",
        z.And(timestamp >= age, age >= 0, age < DELAY),
        z.And(epoch_at > timestamp / HOUR, epoch_at <= timestamp / HOUR + SLOTS),
        z.And(age > 0, age < HOUR, timestamp % HOUR == HOUR - 1),
    )

    # A prefix accumulator for effectiveEligibleShares and _rollMaturities.
    # For an arbitrary disjoint next cohort, move the visited amount from the
    # untouched due sum into activated supply. Non-due or empty slots add zero.
    recorded, prefix, remaining, original, weight = z.Ints("recorded prefix remaining original weight")
    due, occupied = z.Bools("due occupied")
    move = z.If(z.And(due, occupied), weight, 0)
    prove(
        "accrualRingScanPrefix",
        z.And(recorded >= 0, original >= 0, prefix >= 0, remaining >= 0,
              prefix + remaining == original, weight >= 0, occupied == (weight > 0),
              move <= remaining),
        z.And(
            prefix + move >= 0, remaining - move >= 0,
            prefix + move + remaining - move == original,
            recorded + prefix + move + remaining - move == recorded + original,
            z.Implies(remaining == move, recorded + prefix + move == recorded + original),
        ),
        z.And(due, occupied, recorded > 0, prefix > 0, remaining == move),
    )

    # A single roll and disjoint rolls over the same due weights take the
    # same denominator and discard exactly one carry. With no intervening
    # funding, their snapshots also have the same value. This composes over
    # any partition of a due set and any visit order within that set.
    first, second, ray_index, residue = z.Ints("first_roll second_roll ray_index roll_residue")
    # This is the resolved per-epoch value, after both activation mappings.
    indexes = z.Array("resolved_epoch_indexes", z.IntSort(), z.IntSort())
    first_due, second_due = z.Bools("first_due second_due")

    def roll_book(supply, carry, snapshots, epoch_key, cohort_weight, is_due):
        changes = z.And(is_due, cohort_weight > 0)
        return (
            supply + z.If(changes, cohort_weight, 0),
            z.If(changes, 0, carry),
            z.If(z.And(changes, ray_index > 0), z.Store(snapshots, epoch_key, ray_index), snapshots),
            z.If(changes, carry / RAY, 0),
        )

    s1, r1, a1, d1 = roll_book(recorded, residue, indexes, epoch, first, first_due)
    s12, r12, a12, d12 = roll_book(s1, r1, a1, other, second, second_due)
    s2, r2, a2, d2 = roll_book(recorded, residue, indexes, other, second, second_due)
    s21, r21, a21, d21 = roll_book(s2, r2, a2, epoch, first, first_due)
    due_amount = z.If(first_due, first, 0) + z.If(second_due, second, 0)
    prove(
        "accrualRollPartitionsWithoutFunding",
        z.And(
            recorded >= 0, residue >= 0, first >= 0, second >= 0,
            epoch > 0, other > 0, epoch != other, ray_index >= 0,
            indexes[epoch] == 0, indexes[other] == 0,
        ),
        z.And(
            s12 == recorded + due_amount, s12 == s21,
            r12 == z.If(due_amount > 0, 0, residue), r12 == r21,
            d1 + d12 == z.If(due_amount > 0, residue / RAY, 0), d1 + d12 == d2 + d21,
            a12 == a21,
            a12[epoch] == z.If(z.And(first_due, first > 0), ray_index, 0),
            a12[other] == z.If(z.And(second_due, second > 0), ray_index, 0),
        ),
        z.And(first_due, second_due, first > 0, second > 0, residue > RAY, ray_index > 0),
    )

    # An arbitrary wallet and the already-folded rest of the wallet set.
    # Stored maturity may lag; recorded supply includes pending cohorts as
    # soon as their epoch has rolled, even before their wallets synchronize.
    mature, pending, rolled, effective, rest_stored, rest_effective = z.Ints(
        "mature pending rolled effective rest_stored rest_effective"
    )
    wallet_state = z.And(last >= 0, now >= last, mature >= 0, pending >= 0,
                         rest_stored >= 0, rest_effective >= rest_stored, epoch >= 0,
                         (pending == 0) == (epoch == 0),
                         rolled == rest_stored + mature + z.If(epoch <= last, pending, 0),
                         effective == rest_effective + mature + z.If(epoch <= now, pending, 0))
    due_here = z.If(z.And(epoch > last, epoch <= now), pending, 0)
    other_due = rest_effective - rest_stored
    moved_here = z.If(epoch <= now, pending, 0)
    mature_after = mature + moved_here
    pending_after = pending - moved_here
    epoch_after = z.If(pending_after == 0, 0, epoch)
    prove(
        "accrualEffectiveWalletFold",
        wallet_state,
        z.And(
            effective == rolled + other_due + due_here,
            mature_after + pending_after == mature + pending,
            effective == rest_effective + mature_after + z.If(epoch_after <= now, pending_after, 0),
        ),
        z.And(epoch > last, now >= epoch, pending > 0, mature > 0, other_due > 0),
    )

    # Sync before a debit, then remove pending first. The resulting global
    # bucket and supply deltas equal the removed parts of the selected wallet.
    amount, bucket, supply = z.Ints("debit bucket supply")
    debit_pending = z.If(pending_after < amount, pending_after, amount)
    debit_mature = amount - debit_pending
    remaining_pending = pending_after - debit_pending
    remaining_mature = mature_after - debit_mature
    prove(
        "accrualMixedDebitAfterSync",
        z.And(wallet_state, amount > 0, amount <= mature + pending,
              bucket >= pending_after, supply == rest_effective + mature_after),
        z.And(
            remaining_pending >= 0, remaining_mature >= 0,
            remaining_pending + remaining_mature == mature + pending - amount,
            bucket - debit_pending == bucket - pending_after + remaining_pending,
            supply - debit_mature == rest_effective + remaining_mature,
            z.Implies(remaining_pending > 0, epoch > now),
        ),
        z.And(epoch > now, pending > 0, mature > 0, amount > pending, bucket > pending),
    )

    # _credit updates the normalized wallet's pending cell; the net change
    # across old and new buckets is the incoming amount. Included-to-included
    # moves compose a debit and credit, while excluded endpoints contribute
    # zero to the wallet sums.
    old_bucket, new_bucket, credit = z.Ints("old_bucket new_bucket credit")
    same_slot = z.Bool("same_slot")
    source_delta = z.If(same_slot, credit, -pending_after)
    destination_delta = z.If(same_slot, 0, pending_after + credit)
    prove(
        "accrualCreditRebucketsPending",
        z.And(wallet_state, old_bucket >= pending_after, new_bucket >= 0, credit > 0),
        z.And(
            old_bucket + source_delta >= 0, new_bucket + destination_delta >= 0,
            source_delta + destination_delta == credit,
            mature_after + pending_after + credit == mature + pending + credit,
        ),
        z.And(z.Not(same_slot), pending_after > 0, old_bucket > pending_after, new_bucket > 0),
    )

    # The production call exits before making any progress on the ring if the
    # amount is zero, the addresses match, or both addresses are excluded.
    same, included_from, included_to = z.Bools("same included_from included_to")
    touched = z.And(amount != 0, z.Not(same), z.Or(included_from, included_to))
    supply_next = z.If(touched, rolled + other_due + due_here, rolled)
    clock_next = z.If(touched, now, last)
    prove(
        "accrualNoopLeavesDeferredMaturity",
        z.And(wallet_state, amount >= 0),
        z.Implies(
            z.Or(amount == 0, same, z.And(z.Not(included_from), z.Not(included_to))),
            z.And(supply_next == rolled, clock_next == last),
        ),
        z.And(same, included_from, amount > 0, due_here > 0, now > last),
    )


def settlement_rules(prove):
    # A roll has no intervening funding between its due cohorts. A lazy
    # wallet reads the full epoch's saved checkpoint after a slot is reused.
    # Closing a generation requires zero eligible weight, so a positive
    # activated cohort cannot span a close before its next synchronization.
    start, activation, current = z.Reals("start activation current")
    mature, pending, fraction = z.Reals("mature pending fraction")
    eager_at_activation = mature * (activation - start) + fraction
    eager = eager_at_activation + (mature + pending) * (current - activation)
    lazy = mature * (current - start) + pending * (current - activation) + fraction
    prove(
        "accrualLazyEqualsEagerScaled",
        z.And(start >= 0, activation >= start, current >= activation,
              mature >= 0, pending >= 0, fraction >= 0, fraction < RAY),
        eager == lazy,
        z.And(mature > 0, pending > 0, fraction > 0, current > activation, activation > start),
    )

    # Once scale-product terms are computed, settle uses two Euclidean splits
    # in sequence. Any eager checkpoint schedule represents the same scaled
    # value; each split preserves the quotient accumulated and the residual.
    mature_scaled, pending_scaled, old_fraction = z.Ints("mature_scaled pending_scaled old_fraction")
    first = mature_scaled + old_fraction
    first_credit = first / RAY
    last = pending_scaled + first % RAY
    last_credit = last / RAY
    whole = first_credit + last_credit
    residual = last % RAY
    total = first + pending_scaled
    prove(
        "accrualLazyEqualsEagerCredit",
        z.And(mature_scaled >= 0, pending_scaled >= 0, old_fraction >= 0, old_fraction < RAY),
        z.And(whole == total / RAY, residual == total % RAY, whole * RAY + residual == total),
        z.And(mature_scaled == 2 * RAY - 2, pending_scaled == RAY + 1, old_fraction == 2),
    )


@dataclass(frozen=True)
class Book:
    funded: object
    paid: object
    treasury: object
    reserve: object
    unpaid: object
    dust: object
    indexed: object
    assigned: object
    latent: object
    residue: object
    discarded: object
    supply: object


def reserve_rules(prove):
    # One basket/asset reserve. 'latent' sums live scaled wallet entitlement
    # including fractions held by zero-weight wallets of this period.
    # 'discarded' holds fractional residue lost by denominator changes.
    # 'treasury' counts routing to fee custody, not treasury withdrawal.
    b = Book(*z.Ints("funded paid treasury reserve unpaid dust indexed assigned latent residue discarded supply"))

    def invariant(v):
        return z.And(
            *(value >= 0 for value in vars(v).values()),
            v.indexed <= v.funded,
            v.funded == v.paid + v.treasury + v.reserve,
            v.reserve == v.unpaid + v.dust + v.indexed - v.assigned,
            (v.indexed - v.assigned) * RAY == v.latent + v.residue + v.discarded,
            z.If(
                v.supply == 0,
                z.And(v.indexed == 0, v.assigned == 0, v.residue == 0),
                v.residue < v.supply,
            ),
        )

    def step(name, guard, after, witness):
        prove(name, z.And(invariant(b), guard), invariant(after), witness)

    def witness_book(concrete):
        return z.And(*(getattr(b, field) == value for field, value in vars(concrete).items()))

    # Fund four units with weights one and two. Settle the larger wallet
    # before funding again or settling the smaller wallet.
    small_index, small_carry = divmod(4 * RAY, 3)
    small_funded = Book(
        funded=4, paid=0, treasury=0, reserve=4, unpaid=2, dust=0,
        indexed=4, assigned=2, latent=2 * RAY - small_carry,
        residue=small_carry, discarded=0, supply=3,
    )
    small_fraction = small_index % RAY
    other_fraction = (2 * small_index) % RAY

    # A separate funding uses weights RAY+1 and RAY+2. The index rises by
    # one, leaving more than one token unit in the global carry. The first
    # wallet has settled one whole unit.
    large_supply = 2 * RAY + 3
    large_carry = 4 * RAY - large_supply
    large_funded = replace(
        small_funded, supply=large_supply, residue=large_carry,
        unpaid=1, assigned=1, latent=RAY + 3,
    )

    # In the first history the weight-one wallet also checkpoints. The
    # other wallet exits, discarding the one-unit scaled carry. The first
    # wallet then grows to large_supply and four more tokens are funded.
    # The additional index increment is one.
    closing = replace(
        small_funded, funded=8, reserve=8, unpaid=3, indexed=8, assigned=3,
        supply=large_supply, residue=large_carry, discarded=small_carry,
        latent=large_supply + small_fraction + other_fraction,
    )
    after_close = replace(
        closing, unpaid=5, dust=3, indexed=0, assigned=0, latent=0, residue=0, discarded=0, supply=0,
    )

    empty = z.And(*(value == 0 for value in vars(b).values()))
    prove("accrualReserveStartsEmpty", empty, invariant(b), empty)

    amount, weighted, residue = z.Ints("fund_amount weighted_index_delta new_residue")
    # ProductAdditivity and the supply fold lift per-wallet index growth to
    # weighted = deltaIndex * supply. NormalizeIndexDelta supplies its equation.
    # Net received or moved custody is the same amount given to accrueReserved.
    step(
        "accrualReserveFund",
        z.And(b.supply > 0, amount > 0, residue >= 0, residue < b.supply,
              weighted >= 0, weighted + residue == amount * RAY + b.residue),
        replace(b, funded=b.funded + amount, reserve=b.reserve + amount,
                indexed=b.indexed + amount, latent=b.latent + weighted, residue=residue),
        z.And(witness_book(small_funded), residue == 2, weighted == 4 * RAY - 1, amount == 4),
    )

    wallet_scaled = z.Int("wallet_scaled")
    credited = wallet_scaled / RAY
    # The settlement rules yield a whole credit and a normalized fraction.
    # Latent becomes other wallets' scaled values plus the selected fraction.
    step(
        "accrualReserveCheckpoint",
        z.And(b.supply > 0, wallet_scaled >= 0, wallet_scaled <= b.latent),
        replace(b, assigned=b.assigned + credited, unpaid=b.unpaid + credited,
                latent=b.latent - wallet_scaled + wallet_scaled % RAY),
        z.And(witness_book(small_funded), wallet_scaled == small_index),
    )

    # Snapshotting creates no scaled entitlement for newly activated weight:
    # its initial index equals the current index. _flushRemainders assigns the
    # whole part before the supply change and drops only its fractional part.
    after_supply = z.Int("after_supply")
    flush_dust = b.residue / RAY
    flushed = replace(b, supply=after_supply, residue=0, indexed=b.indexed - flush_dust,
                      dust=b.dust + flush_dust, discarded=b.discarded + b.residue % RAY)
    step(
        "accrualReserveDenominatorChange",
        z.And(after_supply > 0, after_supply != b.supply),
        flushed,
        z.And(witness_book(large_funded), after_supply == large_supply + 1),
    )

    # The supply fold and pending-first debit leave no other live weight on
    # last exit. The selected wallet can still earn whole credit on settlement.
    # Other wallets can have both unpaid credit and saved sub-unit fractions.
    actual_mature, other_mature, removed = z.Ints("actual_mature other_mature mature_removed")
    other_fractions, old_credit = z.Ints("other_saved_fractions selected_old_credit")
    selected_whole, selected_fraction = z.Ints("selected_whole selected_fraction")
    last_exit = z.And(
        actual_mature >= 0, other_mature >= 0, removed > 0, removed <= actual_mature,
        b.supply == actual_mature + other_mature, b.supply - removed == 0,
        old_credit >= 0, old_credit <= b.unpaid, other_fractions >= 0,
        selected_whole >= 0, selected_fraction >= 0, selected_fraction < RAY,
        wallet_scaled == selected_whole * RAY + selected_fraction,
        b.latent == wallet_scaled + other_fractions,
    )
    settled_and_flushed = replace(
        b, assigned=b.assigned + selected_whole, unpaid=b.unpaid + selected_whole,
        latent=other_fractions + selected_fraction, residue=0, indexed=b.indexed - flush_dust,
        dust=b.dust + flush_dust, discarded=b.discarded + b.residue % RAY,
    )
    closed = replace(
        settled_and_flushed, supply=0,
        dust=settled_and_flushed.dust + settled_and_flushed.indexed - settled_and_flushed.assigned,
        indexed=0, assigned=0, latent=0, discarded=0,
    )
    selected_due = old_credit + selected_whole
    after_last_claim = replace(
        closed, reserve=closed.reserve - selected_due,
        unpaid=closed.unpaid - selected_due, paid=closed.paid + selected_due,
    )
    prove(
        "accrualReserveClose",
        z.And(invariant(b), last_exit),
        z.And(
            other_mature == 0, removed == actual_mature,
            invariant(settled_and_flushed), invariant(closed), invariant(after_last_claim),
            closed.unpaid == b.unpaid + selected_whole,
            (closed.dust - b.dust) * RAY ==
            other_fractions + selected_fraction + b.residue + b.discarded,
            after_last_claim.reserve == b.unpaid - old_credit + closed.dust,
            after_last_claim.unpaid == b.unpaid - old_credit,
        ),
        z.And(witness_book(closing), actual_mature == large_supply, other_mature == 0,
              removed == large_supply, old_credit == 1, selected_whole == 2,
              selected_fraction == small_fraction + 3, other_fractions == other_fraction),
    )
    step(
        "accrualReserveRestart",
        z.And(b.supply == 0, after_supply > 0),
        replace(b, supply=after_supply),
        z.And(witness_book(after_close), after_supply == 2),
    )

    # Claims and dust routing are the only outflows from this reservation.
    # Funding fallback and reverted token movements have zero net effect here.
    due = z.Int("wallet_unpaid")
    step(
        "accrualReservePayout",
        z.And(due >= 0, due <= b.unpaid),
        replace(b, reserve=b.reserve - due, unpaid=b.unpaid - due, paid=b.paid + due),
        z.And(witness_book(after_close), due == 3),
    )
    step(
        "accrualReserveRouteDust",
        b.dust > 0,
        replace(b, treasury=b.treasury + b.dust, reserve=b.reserve - b.dust, dust=0),
        witness_book(after_close),
    )

    # _unsettled admits saved fractions only from the current period.
    # Preserve the existing whole credit in both branches and witness an
    # amount exactly at the threshold that only valid carry can cross.
    saved_period, live_period, saved_fraction, credited_before, new_scaled = z.Ints(
        "saved_period live_period saved_fraction credited_before new_scaled"
    )
    active_fraction = z.If(saved_period == live_period, saved_fraction, 0)
    computed_credit = credited_before + (new_scaled + active_fraction) / RAY
    prove(
        "accrualFractionRequiresLivePeriod",
        z.And(saved_period >= 0, live_period >= saved_period,
              saved_fraction >= 0, saved_fraction < RAY,
              credited_before >= 0, new_scaled >= 0),
        z.And(
            z.Implies(saved_period < live_period, computed_credit == credited_before + new_scaled / RAY),
            z.Implies(
                z.And(saved_period == live_period, new_scaled < RAY, new_scaled + saved_fraction >= RAY),
                computed_credit == credited_before + 1,
            ),
        ),
        z.And(saved_period == live_period, saved_fraction == RAY - 1, credited_before > 0, new_scaled == 1),
    )

    # Close changes the period but keeps the index and whole credit. The
    # restarted wallet has zero mature weight, so its old checkpoint is
    # skipped. An independent new activation snapshot controls its growth.
    old_checkpoint, close_index, activation_index, current_index, new_weight = z.Ints(
        "old_checkpoint close_index new_activation_index current_index new_weight"
    )
    restarted_period = live_period + 1
    opening_fraction = z.If(saved_period == restarted_period, saved_fraction, 0)
    pending_growth = new_weight * (current_index - activation_index)
    prove(
        "accrualClosedFractionCannotResurrect",
        z.And(saved_period >= 0, live_period >= saved_period, restarted_period < 2**64,
              saved_fraction >= 0, saved_fraction < RAY, credited_before >= 0,
              old_checkpoint >= 0, close_index >= old_checkpoint, activation_index >= close_index,
              current_index >= activation_index, new_weight > 0, new_scaled == pending_growth),
        z.And(
            opening_fraction == 0,
            credited_before + (pending_growth + opening_fraction) / RAY == credited_before + new_scaled / RAY,
            (pending_growth + opening_fraction) % RAY == new_scaled % RAY,
        ),
        z.And(saved_fraction == RAY - 1, credited_before > 0, new_scaled == 1,
              old_checkpoint < close_index, close_index < activation_index,
              current_index == activation_index + 1, new_weight == 1),
    )

    # At index == MAX_WORD the exact _indexFits limit reduces to supply - 1.
    # With this supply every positive funding would advance the index.
    # Neither last exit nor payment requires another index increment.
    saturated_index = z.Int("saturated_index")
    capacity_limit = (MAX_WORD - saturated_index) * b.supply + b.supply - 1
    # A previous period reached MAX_WORD - small_index - 1 with supply RAY,
    # paid all credit, then closed. Repeat the weight-one/weight-two history,
    # grow the selected wallet to RAY shares, and fund one more token. This
    # spends the last index unit and leaves five live units in the reserve.
    old_period_funding = MAX_WORD - small_index - 1
    saturated = replace(
        closing, funded=old_period_funding + 5, paid=old_period_funding, reserve=5,
        indexed=5, supply=RAY, residue=0, latent=RAY + small_fraction + other_fraction,
    )
    prove(
        "accrualSaturationPreservesExitAndClaim",
        z.And(invariant(b), last_exit, b.supply <= RAY, amount > 0, amount <= MAX_WORD,
              saturated_index == MAX_WORD),
        z.And(
            amount * RAY + b.residue > capacity_limit,
            invariant(after_last_claim),
            after_last_claim.reserve == b.unpaid - old_credit + closed.dust,
            after_last_claim.paid == b.paid + selected_due,
        ),
        z.And(witness_book(saturated), amount == 1, actual_mature == RAY, other_mature == 0,
              removed == RAY, old_credit == 1, selected_whole == 1,
              selected_fraction == small_fraction, other_fractions == other_fraction),
    )


def main():
    index_rules(obligation)
    eligibility_rules(obligation)
    settlement_rules(obligation)
    reserve_rules(obligation)
    finish()


if __name__ == "__main__":
    main()
