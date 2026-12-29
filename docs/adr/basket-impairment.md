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

Burning permanently forfeits all rights to the impaired backing. No recovery
claims are created. Residual impaired backing stays in its existing per-basket
vault ledger and custody reservation; it is not reclassified as fees or treasury
revenue and cannot be claimed through ordinary redemption later.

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

Native loans repay only healthy principal after impairment. Impaired principal
is written off when the loan closes, reducing outstanding principal without
crediting vault backing or transferring the impaired token. Recovery preserves
maturity, grace, share burns, and healthy penalty rules; impaired penalties are
zero. Protocol-owned basket-token burns likewise consume healthy backing only.
External Morpho obligations retain upstream health and withdrawal restrictions.
