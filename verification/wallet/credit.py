"""Selective credit obligations in atomic units and unbounded integers."""

import z3 as z

from obligations import finish, obligation


def positive(value):
    return z.If(value > 0, value, 0)


def maximum(left, right):
    return z.If(left >= right, left, right)


def receivable(principal, entitlement):
    return positive(principal - entitlement)


def reserve(principal, entitlement):
    return positive(entitlement - principal)


def custody_change(principal_delta, entitlement_delta, backing_delta):
    next_principal = principal + principal_delta
    next_entitlement = entitlement + entitlement_delta
    return (backing_delta + receivable(principal, entitlement)
            - receivable(next_principal, next_entitlement)
            + reserve(next_principal, next_entitlement) - reserve(principal, entitlement))


principal, required, entitlement, locked = z.Ints("principal required entitlement locked")
debt, cost, removed, release = z.Ints("debt cost removed release")
delta, claim, units = z.Ints("delta claim units")

state = z.And(principal >= 0, required >= principal, entitlement >= 0, locked >= 0,
              required <= entitlement + locked)
free = positive(entitlement - required)

obligation("creditPartition", state,
           z.And(principal - receivable(principal, entitlement) == entitlement - reserve(principal, entitlement),
                 free <= reserve(principal, entitlement), receivable(principal, entitlement) <= locked),
           z.And(principal == 40, required == 50, entitlement == 80, locked == 0))
obligation("creditDrawCash", z.And(state, delta > 0), custody_change(delta, 0, 0) == -delta,
           z.And(principal == 40, required == 50, entitlement == 80, delta == 45))
obligation("creditRepayCash", z.And(state, delta > 0, delta <= principal), custody_change(-delta, 0, 0) == delta,
           z.And(principal == 85, required == 100, entitlement == 80, delta == 10))
obligation("creditClaimCashAndLock", z.And(state, claim > 0, claim <= free),
           z.And(custody_change(0, -claim, 0) == -claim,
                 positive(required - entitlement + claim) == positive(required - entitlement),
                 claim <= reserve(principal, entitlement)),
           z.And(principal == 40, required == 50, entitlement == 80, claim == 30))
obligation("creditOffsetCashAndLock",
           z.And(state, delta > 0, delta <= principal, delta <= entitlement,
                 removed >= delta, required - removed >= principal - delta),
           z.And(custody_change(-delta, -delta, 0) == 0,
                 positive(required - removed - entitlement + delta) <= positive(required - entitlement)),
           z.And(principal == 40, required == 50, entitlement == 30, removed == 25, delta == 20))
obligation("creditRepayReleasesCoverage", z.And(state, removed >= 0, removed <= required),
           positive(required - removed - entitlement) <= positive(required - entitlement),
           z.And(required == 50, entitlement == 30, removed == 10))

obligation("creditDefaultCostCovered", z.And(state, cost >= 0, cost <= required),
           positive(cost - entitlement) <= locked,
           z.And(cost == 80, entitlement == 10, locked == 70))
recovery = z.And(state, debt >= 0, debt <= principal, cost >= debt, removed >= cost,
                 required - removed >= principal - debt, release >= 0,
                 release <= locked, cost <= entitlement + release)
recovery_witness = z.And(principal == 64, required == 80, entitlement == 0, locked == 80,
                         debt == 64, cost == 80, removed == 80, release == 80)
obligation("creditRecoveryPreservesCoverage", recovery,
           z.And(entitlement + release - cost >= 0,
                 positive(required - removed - (entitlement + release - cost)) <= locked - release),
           recovery_witness)
obligation("creditRecoveryCash", recovery, custody_change(-debt, release - cost, -release) == debt - cost,
           recovery_witness)
obligation("creditRecoveryWithoutBurn", z.And(recovery, release == 0),
           z.And(cost <= entitlement, required - removed <= entitlement - cost + locked),
           z.And(principal == 40, required == 50, entitlement == 80, locked == 0,
                 debt == 40, cost == 50, removed == 50))

best, next_leg, target = z.Ints("best next_leg target")
obligation("creditMaximumFold", z.And(best >= 0, next_leg >= 0, target >= 0),
           z.And(maximum(best, next_leg) >= best, maximum(best, next_leg) >= next_leg,
                 (target >= maximum(best, next_leg)) == z.And(target >= best, target >= next_leg)),
           z.And(best == 80, next_leg == 50, target == 79))
# The production arithmetic harness checks the conversion from lots to
# consecutive capacities. This model checks the resulting interval.
deficit, capacity = z.Ints("deficit capacity")
obligation("creditCeilingMinimality", z.And(deficit > 0, units > 0, capacity >= units,
                                           deficit <= capacity, deficit > capacity - units),
           z.And(capacity - deficit >= 0, capacity - deficit < units),
           z.And(deficit == 11, capacity == 12, units == 3))
obligation("creditImpairmentLock", z.And(best >= 0, next_leg >= 0), best <= maximum(best, next_leg),
           z.And(best == 50, next_leg == 80))

all_backing, locked_backing, total_receivable, vault = z.Ints("all_backing locked_backing total_receivable vault")
obligation("backingUnlocked", z.And(total_receivable >= 0, total_receivable <= locked_backing,
                                   locked_backing >= 0, all_backing >= locked_backing,
                                   vault == all_backing - total_receivable),
           vault >= all_backing - locked_backing,
           z.And(all_backing == 27, locked_backing == 15, total_receivable == 12))
numerator, backing = z.Ints("numerator backing")
Q = 10**18
obligation("backingExactBurn", z.And(release >= 0, numerator >= release * Q,
                                    (backing - 1) * Q < numerator, numerator <= backing * Q),
           z.And((backing - release - 1) * Q < numerator - release * Q,
                 numerator - release * Q <= (backing - release) * Q),
           z.And(numerator == 19 * Q + 1, release == 7))

other_principal, other_entitlement = z.Ints("other_principal other_entitlement")
obligation("creditWalletReserveIsolation", z.And(state, other_principal >= 0, other_entitlement >= 0),
           reserve(principal, entitlement) + reserve(other_principal, other_entitlement)
           >= reserve(principal + other_principal, entitlement + other_entitlement),
           z.And(principal == 40, required == 50, entitlement == 80,
                 other_principal == 50, other_entitlement == 0))
remaining, written = z.Ints("remaining written")
obligation("creditFrozenCash", z.And(state, remaining >= 0, written > 0, remaining + written == principal),
           reserve(remaining + written, entitlement) == reserve(principal, entitlement),
           z.And(principal == 40, required == 50, entitlement == 80, remaining == 0))

released, defaults, withdrawals, new_cost = z.Ints("released defaults withdrawals new_cost")
history = z.And(principal >= 0, required >= principal, entitlement >= 0, locked >= 0,
                released >= 0, defaults >= 0, withdrawals >= 0, units > 0,
                entitlement == released - defaults - withdrawals)
obligation("creditRecoveryHistoryUpper", z.And(history, new_cost >= 0, release >= 0,
                                               new_cost <= entitlement + release),
           released + release >= defaults + withdrawals + new_cost,
           z.And(defaults == 7, withdrawals == 2, released == 12, units == 3, new_cost == 8, release == 6))
obligation("creditRecoveryHistoryWitness", z.And(history, release >= units, new_cost > entitlement + release - units),
           released + release - units < defaults + withdrawals + new_cost,
           z.And(defaults == 7, withdrawals == 2, released == 12, units == 3, new_cost == 8, release == 6))
obligation("creditZeroBurnHistoryWitness", z.And(history, released >= units, released - units < defaults + withdrawals,
                                                 new_cost >= 0, new_cost <= entitlement),
           z.And(released - units < defaults + withdrawals + new_cost,
                 released >= defaults + withdrawals + new_cost),
           z.And(defaults == 7, withdrawals == 2, released == 12, units == 4, new_cost == 3))
obligation("creditWithdrawalHistory", z.And(history, claim > 0, claim <= entitlement),
           z.And(released >= defaults + withdrawals + claim,
                 z.Implies(released - units < defaults + withdrawals,
                           released - units < defaults + withdrawals + claim)),
           z.And(defaults == 7, withdrawals == 2, released == 12, units == 4, claim == 2))
obligation("creditRetiredHistory", z.And(history, release >= 0),
           defaults + withdrawals <= released + release,
           z.And(defaults == 7, withdrawals == 2, released == 12, units == 4, release == 8))
obligation("creditBurnAndLockHistory", history,
           (required <= entitlement + locked) == (defaults + withdrawals + required <= released + locked),
           z.And(defaults == 7, withdrawals == 2, released == 12, units == 4, required == 10))

BPS = 10_000
quotient, remainder, prior_remainder, prior_quotient, product = z.Ints(
    "quotient remainder prior_remainder prior_quotient product")
residual_sum = prior_remainder + remainder
wrapped = z.If(residual_sum >= BPS, 1, 0)
next_remainder = residual_sum - wrapped * BPS
before_ceiling = prior_quotient + z.If(prior_remainder > 0, 1, 0)
fee_carry = quotient + wrapped + z.If(next_remainder > 0, 1, 0) - z.If(prior_remainder > 0, 1, 0)
old_numerator = prior_quotient * BPS + prior_remainder
new_numerator = old_numerator + product
new_ceiling = before_ceiling + fee_carry
solidity_fee = quotient + z.If(residual_sum > z.If(prior_remainder == 0, 0, BPS), 1, 0)
fee_guard = z.And(prior_quotient >= 0, quotient >= 0, prior_remainder >= 0, prior_remainder < BPS,
                  remainder >= 0, remainder < BPS, product == quotient * BPS + remainder)
obligation("creditOriginationFeeCarry", fee_guard,
           z.And(fee_carry == solidity_fee, fee_carry >= 0, (before_ceiling - 1) * BPS < old_numerator,
                 old_numerator <= before_ceiling * BPS,
                 (new_ceiling - 1) * BPS < new_numerator, new_numerator <= new_ceiling * BPS),
           z.And(prior_quotient == 1, quotient == 3, prior_remainder == 9900, remainder == 100))
obligation("creditOriginationRemainder", fee_guard,
           z.And(next_remainder >= 0, next_remainder < BPS,
                 new_numerator == (prior_quotient + quotient + wrapped) * BPS + next_remainder),
           z.And(prior_quotient == 1, quotient == 3, prior_remainder == 9900, remainder == 120))
UINT256_MAX = 2**256 - 1
obligation("creditRecoveryRepresentable", z.And(entitlement >= 0, release >= 0, release <= locked,
                                                entitlement + locked <= UINT256_MAX,
                                                cost >= 0, cost <= entitlement + release),
           z.And(entitlement + release <= UINT256_MAX, entitlement + release - cost >= 0,
                 entitlement + release - cost <= UINT256_MAX),
           z.And(entitlement == UINT256_MAX - 3, locked == 3, release == 3, cost == 3))

recovery_cash, fee_cash, reward_cash, movement = z.Ints("recovery_cash fee_cash reward_cash movement")
custody = z.And(vault >= 0, recovery_cash >= 0, fee_cash >= 0, reward_cash >= 0)
global_reserved = vault + recovery_cash + fee_cash + reward_cash
obligation("custodyRecoveryMove", z.And(custody, movement >= -recovery_cash, movement <= vault),
           z.And(vault - movement >= 0, recovery_cash + movement >= 0,
                 vault - movement + recovery_cash + movement + fee_cash + reward_cash == global_reserved),
           z.And(vault == 100, recovery_cash == 20, fee_cash == 5, reward_cash == 8, movement == 25))
obligation("custodyRecoveryClaim", z.And(custody, claim > 0, claim <= recovery_cash),
           z.And(recovery_cash - claim >= 0, vault + recovery_cash - claim + fee_cash + reward_cash
                 == global_reserved - claim),
           z.And(vault == 100, recovery_cash == 20, fee_cash == 5, reward_cash == 8, claim == 10))

# Credit changes the lock without touching reward weight. A burn consumes
# the pending balance first, and checkpointing preserves pre-burn earnings.
pending, mature, burn, earned, index_delta = z.Ints("pending mature burn earned index_delta")
pending_after = positive(pending - burn)
mature_after = mature - positive(burn - pending)
obligation("creditPendingFirstBurn",
           z.And(pending >= 0, mature >= 0, burn >= 0, burn <= pending + mature,
                 earned >= 0, index_delta >= 0),
           z.And(mature_after >= 0, pending_after + mature_after == pending + mature - burn,
                 earned + mature * index_delta >= earned),
           z.And(pending == 10, mature == 50, burn == 15, earned == 20, index_delta == 3))


def burn_lots(first_entitlement, second_entitlement, first_cost, second_cost):
    short_first = positive(first_cost - first_entitlement)
    short_second = (positive(second_cost - second_entitlement) + 2) / 3
    return maximum(short_first, short_second)


first_e, second_e, first_a, second_a, first_b, second_b = z.Ints(
    "first_e second_e first_a second_a first_b second_b")
first_burn = burn_lots(first_e, second_e, first_a, second_a)
second_burn = burn_lots(first_e, second_e, first_b, second_b)
a_then_b = first_burn + burn_lots(first_e + first_burn - first_a, second_e + 3 * first_burn - second_a,
                                  first_b, second_b)
b_then_a = second_burn + burn_lots(first_e + second_burn - first_b, second_e + 3 * second_burn - second_b,
                                   first_a, second_a)
both_costs = burn_lots(first_e, second_e, first_a + first_b, second_a + second_b)
close_guard = z.And(first_e >= 0, second_e >= 0, first_a >= 0, second_a >= 0, first_b >= 0, second_b >= 0)
close_witness = z.And(first_e == 0, second_e == 0, first_a == 80, second_a == 0,
                      first_b == 0, second_b == 150)
obligation("creditRecoveryOrder", close_guard,
           z.And(a_then_b == both_costs, b_then_a == both_costs,
                 first_e + a_then_b - first_a - first_b == first_e + b_then_a - first_a - first_b,
                 second_e + 3 * a_then_b - second_a - second_b == second_e + 3 * b_then_a - second_a - second_b),
           close_witness)

# A borrower may have a second live ID in either leg. Repayment changes only
# the selected ID and does not consume entitlement. The order of a repayment
# and the other ID's recovery therefore preserves burns, books and headroom.
a_principal, b_principal, a_need, b_need = z.Ints("a_principal b_principal a_need b_need")
paid, b_cost = z.Ints("paid b_cost")
close_principal = a_principal + b_principal
close_required = a_need + b_need
burn = positive(b_cost - first_e)
ending_e = first_e + burn - b_cost
repay_then_recover = (close_principal - paid - b_principal, close_required - a_need - b_need, ending_e)
recover_then_repay = (close_principal - b_principal - paid, close_required - b_need - a_need, ending_e)
obligation("creditRepayRecoveryOrder",
           z.And(first_e >= 0, a_principal > 0, a_principal == paid, a_need >= a_principal,
                 b_principal > 0, b_cost >= b_principal, b_need >= b_cost),
           z.And(*(left == right for left, right in zip(repay_then_recover, recover_then_repay)),
                 repay_then_recover[0] == 0, repay_then_recover[1] == 0,
                 repay_then_recover[2] >= 0),
           z.And(first_e == 7, a_principal == 20, b_principal == 40, a_need == 25, b_need == 50, b_cost == 50))

loan_id, next_id, sibling_id, now, maturity, duration = z.Ints("loan_id next_id sibling_id now maturity duration")
borrower, caller = z.Ints("borrower caller")
live, exit_only = z.Bools("live exit_only")
can_increase = z.And(live, z.Not(exit_only), caller == borrower, now < maturity)
can_extend = z.And(live, z.Not(exit_only), caller == borrower, now <= maturity)
can_recover = z.And(live, now > maturity + 3600)
obligation("creditIncreaseAndExtensionBoundary", z.And(live, z.Not(exit_only), caller == borrower, now == maturity,
                                                       now >= 0, duration > 0, maturity + duration < 2**40),
           z.And(z.Not(can_increase), can_extend, now < maturity + duration, z.Not(can_recover)),
           z.And(maturity == 3600, duration == 7200, borrower == 1))
obligation("creditRecoveryGraceBoundary", z.And(live, maturity >= 0, now == maturity + 3600),
           z.And(z.Not(can_recover), z.Not(can_extend), z.Not(can_increase)),
           z.And(maturity == 3600, caller != borrower))
obligation("creditClosedIdCannotReopen", z.And(z.Not(live), loan_id >= 0, loan_id < next_id, sibling_id >= 0,
                                              sibling_id < next_id, sibling_id != loan_id),
           z.And(z.Not(can_increase), z.Not(can_extend), z.Not(can_recover),
                 next_id != loan_id, next_id != sibling_id),
           z.And(loan_id == 0, sibling_id == 1, next_id == 2))
obligation("creditBorrowerAuthority", z.And(live, z.Not(exit_only), caller != borrower, now < maturity),
           z.And(z.Not(can_extend), z.Not(can_increase)),
           z.And(loan_id == 0, caller == 2, borrower == 1, now == 3600, maturity == 7200))

finish()
