# Statics Worked Examples

These examples explain how the Statics products fit together. Values are
illustrative, omit token-decimal rounding, and are not promises of liquidity,
profit, yield, or production configuration. Onchain quotes and current
deployment manifests remain authoritative.

## Launching a token and stablecoin basket

Assume a launchpad project has earned 2,000 USDG and also controls project-token
inventory. It defines a basket containing its token and USDG at fixed raw bundle
amounts chosen from the intended initial market ratio.

If governance targets a basket-creation charge near $300, the creator pays the
equivalent configured amount in the network's native asset. That comparison is
economic only: the contract charges an exact native amount and does not use a
dollar oracle for basket creation.

In this example the creator activates managed POL for both pools and supplies
the quoted assets for fee-paying mint and seed liquidity. One atomic creation
transaction:

1. deploys the BasketToken and records its immutable bundle and lending parameters;
2. initializes a BasketToken/project-token pool and a BasketToken/USDG pool using
   `StaticsBasketHook`;
3. mints the seed BasketTokens with ordinary redemption backing and fees; and
4. opens creator-funded protocol-owned positions in both pools.

A creator can also launch either pool with a zero seed and fund it later.

The result is more than a listing. The project now has a redeemable composite
asset, two canonical markets, mint and redemption paths, arbitrage connections,
basket rewards, self-backed lending, flash liquidity, and a route for future
third-party LPs. Nothing guarantees demand or earnings; activity must occur.

The creator can deliberately start small. For example, it might seed roughly
$2,000 of full-range liquidity in each canonical pool. That will be shallow for
large trades, but it is enough to make both markets executable and expose them
to arbitrage. Under the launch-default split, an activated pool earmarks 15%
of each charged hook fee leg for managed POL. After settlement, an authorized
operator can deploy the inventory in that pool. Native LP fees earned by those
positions go to treasury.

The shared USDG constituent also connects this basket to every other Statics
basket and external venue using USDG. If another project launches `BASKET-B`
against USDG, searchers gain routes such as:

```text
BASKET-A -> USDG -> BASKET-B
BASKET-A -> PROJECT-A -> external venue -> USDG -> BASKET-B
flash-borrow basket A vector -> mint/redeem -> several canonical pools -> repay
```

Adding WETH as another common constituent introduces another shared settlement
route. Across many baskets, these links form a multi-pool, multi-asset arbitrage
graph. A new basket can therefore benefit from existing network liquidity and
price discovery rather than depending only on its own direct project-token
pool.

## Borrowing against wallet-held BasketTokens

Suppose Alice holds 100 eligible BasketTokens in her wallet. The basket's loan
configuration is:

```text
LTV:                    95%
Origination fee:         1%
Recovery penalty:        5% of debt shares
```

Alice asks to borrow against 20 shares:

```text
Input shares:                 20.00
Origination fee shares:        0.20
Locked collateral shares:     19.80
Debt shares at 95% LTV:        18.81
```

The fee shares are burned. In each constituent, 45% of their represented
backing accrues to eligible basket holders and 45% to eligible STATICS stakers
under the default allocation. Treasury receives the remainder and any
unavailable reward share. The loan transfers the constituent vector represented
by 18.81 basket shares to Alice and records an independent maturity.

After origination, Alice's wallet holds 99.80 shares. Of these, 19.80 are locked
and 80 are spendable. All 99.80 shares retain their reward eligibility. The
0.20 burned fee shares stop earning, and any accrued rewards stay with Alice.

Repayment requires the stored constituent principal vector and unlocks the
19.80 collateral shares. After maturity and the recovery grace period,
permissionless recovery burns the debt shares plus the configured debt-relative
penalty and makes surplus collateral spendable again in Alice's wallet.

## Recursively increasing basket exposure

Alice can use borrowed constituents to mint more BasketTokens to her wallet
and borrow against the new spendable shares:

```text
lock spendable BasketTokens to borrow proportional constituents
    -> supply any required mint-fee top-ups
    -> mint additional BasketTokens to the wallet
    -> repeat using the new spendable shares
```

Each iteration creates a separate loan and pays a new origination fee. Each
remint pays the applicable static basket mint fee. The next borrowing base is
therefore smaller than the prior base even before operational slippage. At 95%
LTV, a finite zero-fee loop stays below 20 times the initial collateral shares
and 19 times the initial collateral expressed as debt shares. Fees, rounding,
liquidity, and user-selected depth reduce those totals.

New shares increase basket reward weight when their pending balance matures.
Each loan creates its own repayment obligation and maturity, which the interface
can show alongside the wallet's total and spendable balances.

## Finishing the loop with canonical liquidity

On the final leg, Alice calls `borrowAndProvideLiquidity` with one liquidity
request for every constituent and selects her wallet as `lpRecipient`. The loan
locks spendable shares in her borrowing wallet.

The atomic call:

1. opens an ordinary fee-paying constituent loan;
2. uses part of the retained principal, plus caller-funded mint-fee top-ups, to
   mint BasketTokens;
3. pairs those BasketTokens with the remaining borrowed constituents;
4. creates one v4 LP NFT per canonical pool; and
5. transfers the LP NFTs, unused principal, and PositionManager refunds to
   Alice's selected recipient.

Alice's locked BasketTokens keep their existing reward eligibility. The v4 LP
NFTs stay under Alice's direct control and earn the pool's configured native
Uniswap v4 LP fee through ordinary PositionManager accounting.

## Splitting canonical swap fees

Assume a canonical pool collects 100 units of one currency as a charged hook
fee leg under the current launch-default allocation:

```text
Managed protocol-owned liquidity:    15
Eligible BasketToken holders:         30
Eligible STATICS stakers:             30
Creator:                               5
Treasury:                             20
```

Each currency is accounted independently. The unavailable wallet-holder share
and the unavailable global STATICS-staker share both go to treasury. An inactive
POL allocation also goes to treasury. The wallet-holder fallback is excluded
from the maintenance tip.

The current global hook-fee default is 5 basis points on realized input and
5 basis points on realized output. Basket pools inherit their hook's current
default. A General pool creator may select an initial rate of at least 10 pips
per leg and at most 20,000 pips (200 BPS) combined. Selecting the exact General
default retains inheritance. A different selection stores both legs as a
PoolId override. Governance may update the global default, replace or clear
PoolId-specific overrides, and configure the global allocation profiles, so
integrators must read effective onchain configuration rather than hardcode this
example.

## Earning selected assets with STATICS

Alice stakes 1,000 STATICS and selects TSLA, PLTR, AMD, WETH, and USDG. Bob
stakes 9,000 STATICS but selects only WETH and USDG.

After Alice's stake becomes eligible:

- Alice represents 100% of eligible selected STATICS stake for TSLA, PLTR, and
  AMD if nobody else selected them.
- Alice represents 10% of eligible selected STATICS stake for WETH and USDG.
- Bob does not dilute the reward assets he did not select.

If 100 TSLA enters the non-swap fee ledger while eligible TSLA stake exists,
the current global rule routes 90 TSLA to the selected-staker index and 10 TSLA
to treasury. At a 10% eligible TSLA weight, Alice would accrue 9 TSLA. If no
eligible position selected TSLA, the complete 100 TSLA would accrue to treasury
instead of becoming a historical claim for a later staker.

New stake and new selections wait until the next hourly boundary at least 24
hours later. Existing mature stake remains eligible when Alice opts into
another asset or adds stake. Undeployed STATICS remains withdrawable during the
eligibility wait; any stake supplied to Morpho must first be recalled.

## Arbitraging an overpriced BasketToken

Suppose a BasketToken trades above the total executable cost of its fixed
constituent bundle.

An arbitrageur can:

1. flash-borrow the complete constituent vector;
2. supply any static-mint-fee top-ups;
3. mint BasketTokens through the ordinary public entrypoint;
4. sell a complete BasketToken allocation across canonical or external pools;
5. repay every constituent principal plus its exact quoted flash fee; and
6. keep only the per-asset remainder above configured minimum profit.

The route must cover mint fees, both applicable hook fee legs, flash fees,
rounding, price impact, and gas. Statics' optional
`StaticsFlashArbitrageReceiver.executeMintAndSell` implements this typed route
and retains no route balances or arbitrary call authority.

## Arbitraging an underpriced BasketToken

If a BasketToken trades below executable redemption value, an arbitrageur can:

1. flash-borrow the complete constituent vector for a chosen basket share
   amount;
2. spend a caller-capped amount of one or more constituents in that asset's
   canonical pool to buy BasketTokens;
3. redeem only the BasketTokens acquired by those swaps through the ordinary
   public entrypoint;
4. repay every constituent principal plus its exact quoted flash fee; and
5. keep only the per-asset remainder above configured minimum profit.

`StaticsFlashArbitrageReceiver.executeBuyAndRedeem` implements this bounded
canonical-pool route. The caller supplies the complete canonical pool vector,
one exact-input amount per constituent, a deadline, and a minimum profit for
every constituent. Each input is capped by its corresponding flash principal;
the receiver accepts no route top-up, preserves any pre-existing balances, and
returns every profit asset to the caller.

The helper is not a generic underpriced-route executor. It does not use external
venues, trade constituent proceeds after redemption, or discover profitable
allocations. Searchers source executable quotes and choose inputs and minimums
that cover redemption fees, bilateral hook fees, flash fees, rounding, price
impact, and gas.

## Using pegged Statics Dollar collateral

In a pegged USDG profile, a user deposits the quoted USDG principal plus the
configured mint fee and receives the corresponding senior `USDstx`. The profile
creates no junior Risk Shares. Redemption burns `USDstx` and returns
proportional USDG less its configured fee when global health and the pegged-exit
quarantine permit it.

Pegged-profile fees enter the global non-swap fee ledger. A pegged profile is
not allowed to become an alternate exit around an impaired volatile profile;
ordinary pegged redemption reopens only after unresolved transitions are
settled and the configured continuous-health delay completes.

## Using a volatile Statics Dollar profile

In a WETH-backed volatile profile, collateral enters an active series and
issues equal nominal senior `USDstx` and series-specific junior `ethLEV` Risk
Shares. Matching senior and junior claims can ordinarily recombine for
collateral while health permits.

The junior claim absorbs first loss before the senior claim. Supplying
`ethLEV` to a PositionNFT makes it immediately available for pairing-vault
consumption rather than earning a passive reward merely for waiting. When a
Dollar holder exits through supplied Risk liquidity, the consumed supplier
receives the junior collateral residual plus the configured consumption fee
share. Permissionlessly funded series incentives are also released only in
proportion to actual Risk liquidity consumption.

Insurance remains economically relevant when junior value is insufficient to
keep senior claims whole. Profile and series lifecycle rules prevent a healthy
profile from silently masking another profile's impairment.

## Transferring a PositionNFT

If Alice transfers PositionNFT 42 to Bob, Bob receives control over its attached
protocol legs, including STATICS stake and selected rewards, Morpho positions,
and Dollar legs. Alice retains her wallet's BasketTokens, holder reward claims, basket loans, and
externally held v4 LP NFTs.

The PositionNFT metadata identifies the account but does not visualize its
contents. Bob must inspect `positionState` and the module-specific views before
accepting the NFT; metadata is not a solvency or achievement statement.
