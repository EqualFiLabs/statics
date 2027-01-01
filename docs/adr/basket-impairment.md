# Basket impairment and healthy-asset exits

## Decision

A Diamond owner may permanently mark a launched basket constituent impaired.
The basket becomes `ExitOnly`: issuance, new borrowing, extensions, collateral
ingress, and basket flash exposure remain disabled through existing active-status
checks. Impairment is basket-specific and does not change swap-pause policy.
There is no flag-clearing or reactivation endpoint.

`IStaticsBasketImpairment` exposes an explicit healthy-only exit for spendable
wallet shares, plus a quote and asset-status getter. Ordinary redemption and its
quote reject impaired baskets. Holders must select the healthy-only exit even
if the impaired token resumes operation.

## Redemption and custody

Burning returns the existing per-share healthy backing, less the configured
redemption fee. It never substitutes another asset for impaired backing. Output
arrays preserve constituent order. Impaired outputs are zero and their entries
in the [packed minimums](../integration.md#packed-basket-amounts) must be zero.
If all constituents are impaired, an explicit zero-output burn is allowed.
Skipped constituents receive no external token calls, including balance queries.

Redemption permanently forfeits the burned shares' redemption rights in the
impaired constituent. Its residual backing stays in the basket vault and
custody reservation.

The burn applies wallet credit locks and checkpoints the holder's reward balance.
Earned rewards remain claimable after the exit. The exit uses healthy vault
backing without requiring external markets to unwind.

## Earned rewards

Impairment stops new holder reward funding and indexing in the affected asset
for that basket. Existing credit remains reserved by basket and asset. A holder
can select healthy assets through the `claimBasketHolderRewards` bitmap.
Each transfer must exactly debit its reserve and credit the receiver. A failed
transfer or custody shortfall rolls back the entire claim. Omitting a frozen
asset keeps its existing credit available for a later claim.

## Existing obligations and protocol liquidity

Impairment immediately excludes the marked constituent from credit requirements
and freezes the wallet's recovery reserve still held for it. Repayment and
offsets continue against healthy principal. Impaired debt is written off once
when its loan closes, and anyone can close an impaired-only loan immediately.
Healthy recovery applies the ordinary maturity and grace conditions, any
increment burn, and the per-asset penalty. Claims remain available for free
backing in healthy assets. A permitted debit can refresh stale wallet locks,
and anyone can synchronize a lock explicitly. Protocol-owned BasketToken burns
consume healthy backing.
External Morpho obligations retain upstream health and withdrawal restrictions.
