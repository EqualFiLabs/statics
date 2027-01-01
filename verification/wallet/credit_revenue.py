"""Per-asset fee distribution and custody frames for successful credit.

Products of a gross amount and a rate are projected as numerators. The
projection assumes the two nonnegative products sum to at most gross * BPS.
Integer division then models the production floor independently of EVM width.
The proofs assume accurate measurements and representable aggregate books.
"""

import z3 as z

from obligations import finish, obligation


BPS = 10_000
# This real-valued inequality includes all nonnegative integer amounts and
# validates the numerator premise without mixing products with integer floors.
amount, holder_rate, staker_rate = z.Reals("amount holder_rate staker_rate")
obligation(
    "creditRevenueBasisPointProducts",
    z.And(amount >= 0, holder_rate >= 0, staker_rate >= 0, holder_rate + staker_rate <= BPS),
    z.And(amount * holder_rate >= 0, amount * staker_rate >= 0,
          amount * holder_rate + amount * staker_rate <= amount * BPS),
    z.And(amount == 11, holder_rate == 4500, staker_rate == 4500),
)

# The same bound covers the uint16 custom amount and the uint64 default amount.
# EVM low-word multiplication and mulmod by MAX agree on the exact product.
MAX_WORD = 2**256 - 1
MAX_NARROW_GROSS = 2**64 - 1
MAX_NARROW_PRODUCT = MAX_NARROW_GROSS * BPS
obligation(
    "creditRevenueLowWordProductBound",
    z.And(amount >= 0, amount <= MAX_NARROW_GROSS, holder_rate >= 0, holder_rate <= BPS),
    z.And(amount * holder_rate >= 0, amount * holder_rate <= MAX_NARROW_PRODUCT,
          amount * holder_rate < MAX_WORD),
    z.And(amount == MAX_NARROW_GROSS, holder_rate == BPS),
)
bounded_product = z.Int("bounded_product")
obligation(
    "creditRevenueLowWordMulmod",
    z.And(bounded_product >= 0, bounded_product <= MAX_NARROW_PRODUCT),
    z.And(bounded_product % MAX_WORD == bounded_product, bounded_product % (MAX_WORD + 1) == bounded_product),
    bounded_product == MAX_NARROW_PRODUCT,
)

gross, holder_numerator, staker_numerator = z.Ints("gross holder_numerator staker_numerator")
holders, stakers = z.Bools("holders stakers")
holder_floor = holder_numerator / BPS
staker_floor = staker_numerator / BPS
holder = z.If(holders, holder_floor, 0)
staker = z.If(stakers, staker_floor, 0)
treasury = gross - holder - staker
rounding = gross - holder_floor - staker_floor
domain = z.And(gross >= 0, holder_numerator >= 0, staker_numerator >= 0,
               holder_numerator + staker_numerator <= gross * BPS)
example = z.And(gross == 11, holder_numerator == 11 * 4500, staker_numerator == 11 * 4500)

obligation(
    "creditRevenueFloorSumFitsGross",
    z.And(domain, gross <= MAX_WORD),
    z.And(holder_floor >= 0, staker_floor >= 0, holder_floor + staker_floor <= gross,
          holder_floor + staker_floor <= MAX_WORD),
    example,
)

for label, eligible_holders, eligible_stakers in (
    ("BothEligible", True, True),
    ("OnlyHolders", True, False),
    ("OnlyStakers", False, True),
    ("NeitherEligible", False, False),
):
    expected_holder = holder_floor if eligible_holders else 0
    expected_staker = staker_floor if eligible_stakers else 0
    expected_treasury = rounding + (0 if eligible_holders else holder_floor) + (
        0 if eligible_stakers else staker_floor
    )
    obligation(
        "creditRevenue" + label,
        z.And(domain, holders == eligible_holders, stakers == eligible_stakers),
        z.And(holder == expected_holder, staker == expected_staker, treasury == expected_treasury,
              holder >= 0, staker >= 0, treasury >= 0, holder + staker + treasury == gross),
        example,
    )

backing, rewards, stake, fees, other, surplus, recovery_cash = z.Ints(
    "backing rewards stake fees other surplus recovery_cash")
principal, penalty, measured, repayment = z.Ints("principal penalty measured repayment")
opening_cash = backing + recovery_cash
opening = opening_cash + rewards + stake + fees + other + surplus
book_domain = z.And(domain, backing >= 0, recovery_cash >= 0, rewards >= 0, stake >= 0,
                    fees >= 0, other > 0, surplus > 0, principal >= 0, penalty >= 0,
                    measured >= 0, repayment >= 0)
funded = rewards + holder + stake + staker + fees + treasury + other + surplus
opening_example = z.And(backing == 100, recovery_cash == 40, rewards == 23, stake == 12,
                        fees == 18, other == 7, surplus == 3)

obligation(
    "creditRevenueOriginationFrame",
    z.And(book_domain, opening_cash >= principal, gross < principal),
    z.And(opening_cash - principal + funded == opening - (principal - gross),
          holder + staker + treasury == gross),
    z.And(example, opening_example, principal == 37, holders, stakers),
)
obligation(
    "creditRevenueExtensionFrame",
    z.And(book_domain, gross == measured),
    z.And(opening_cash + funded == opening + measured, fees + treasury >= fees),
    z.And(example, opening_example, measured == 11, holders, z.Not(stakers)),
)

bounty = penalty / 5
obligation(
    "creditRevenueRecoveryFrame",
    z.And(book_domain, opening_cash >= penalty, gross == penalty - bounty),
    z.And(opening_cash - penalty + funded == opening - bounty,
          holder + staker + treasury + bounty == penalty, bounty >= 0),
    z.And(example, opening_example, penalty == 13, principal == 37, z.Not(holders), stakers),
)

impaired = z.Bool("impaired")
outstanding, selected, sibling, entitlement = z.Ints("outstanding selected sibling entitlement")
healthy_payment = z.If(impaired, 0, repayment)
written_off = z.If(impaired, selected, 0)
after_outstanding = outstanding - healthy_payment - written_off
for label, impaired_case in (("Healthy", False), ("Impaired", True)):
    obligation(
        f"creditRevenue{label}RepaymentFrame",
        z.And(book_domain, impaired == impaired_case, gross == 0, selected > 0, sibling > 0,
              outstanding == selected + sibling, repayment > 0, repayment <= selected, entitlement >= 0),
        z.And(holder == 0, staker == 0, treasury == 0,
              opening_cash + healthy_payment + funded == opening + healthy_payment,
              after_outstanding >= sibling,
              z.If(impaired,
                   z.And(healthy_payment == 0, after_outstanding == sibling,
                         z.If(entitlement > after_outstanding + written_off,
                              entitlement - after_outstanding - written_off, 0)
                         == z.If(entitlement > outstanding, entitlement - outstanding, 0)),
                   z.And(after_outstanding == sibling + selected - repayment, written_off == 0))),
        z.And(opening_example, selected == 29, sibling == 44, repayment == 17, entitlement == 92),
    )
finish()
