# Statics: Unified Protocol Design Document

## Static Multi-Asset Baskets, Statics Dollar, Position-Owned Finance, and Permanent Liquidity

**Status:** Living implementation design; current Solidity and deployment
manifests remain authoritative. The standalone Genesis production deployment is
recorded in `deployments/robinhood-mainnet-genesis.json`; the broader
multi-asset and Statics Dollar protocol remains a pre-production surface.

---

## Table of Contents

1. [Overview](#overview)
2. [Design Principles and Boundaries](#design-principles-and-boundaries)
3. [System Topology](#system-topology)
4. [Tokens and Ownership Objects](#tokens-and-ownership-objects)
5. [Shared PositionNFT](#shared-positionnft)
6. [Static Basket Model](#static-basket-model)
7. [Basket Minting and Redemption](#basket-minting-and-redemption)
8. [Basket Holder Rewards](#basket-holder-rewards)
9. [Global Staking and Rewards](#global-staking-and-rewards)
10. [Wallet-Owned Basket Lending](#wallet-owned-basket-lending)
11. [Diamond-Wide Flash Loans](#diamond-wide-flash-loans)
12. [Protocol Uniswap v4 Liquidity](#protocol-uniswap-v4-liquidity)
13. [Borrow-to-Liquidity](#borrow-to-liquidity)
14. [Statics Dollar](#statics-dollar)
15. [Custody, Reservations, and Accounting Isolation](#custody-reservations-and-accounting-isolation)
16. [Lifecycle, Pauses, and Recovery](#lifecycle-pauses-and-recovery)
17. [Governance and Upgradeability](#governance-and-upgradeability)
18. [Integration Surfaces](#integration-surfaces)
19. [Deployment Model](#deployment-model)
20. [Security and Trust Assumptions](#security-and-trust-assumptions)
21. [Testing and Assurance](#testing-and-assurance)
22. [Implemented, Production Readiness, and Excluded](#implemented-production-readiness-and-excluded)
23. [Appendix A: Formula Reference](#appendix-a-formula-reference)
24. [Appendix B: Correctness Properties](#appendix-b-correctness-properties)
25. [Appendix C: Terminology](#appendix-c-terminology)

---

## Overview

Statics is a standalone protocol for fixed-composition multi-asset baskets, a
collateralized Statics Dollar system, wallet-owned basket lending, global
multi-asset fee rewards, basket-vector flash loans, and canonical Uniswap v4
liquidity. Basket definitions are immutable after creation; the current
testnet Diamonds remain upgradeable under timelock governance.

Most user actions and shared custody live behind one upgradeable
`StaticsDiamond`. Statics Dollar collateral, issuance, health, insurance, and
recovery remain behind a separate `StaticsDollarCoreDiamond`. Every basket has
its own ERC-20 BasketToken with distributor and protocol settlement rules.
Basket actions and backing custody use the common Diamond address.

Basket backing, debt, recovery, Dollar books, global fees, staking custody, and
canonical liquidity are separately accounted. Fee sources may intentionally
aggregate by asset in the global reward ledger; this does not merge basket
backing or let one basket consume another basket's assets.

### Key characteristics

| Property | Design |
| --- | --- |
| Basket composition | One to sixteen unique ERC-20 constituents with immutable bundle amounts |
| Basket share token | Separate 18-decimal ERC-20 Permit token for each basket |
| Basket launch | Token deployment, every canonical pool, ordinary-fee backing, and creator-funded managed POL positions launch atomically |
| Basket accounting | Static aggregate-supply backing; no NAV or price oracle |
| Position ownership | One shared ERC-721 at `StaticsDiamond` |
| Basket collateral | BasketTokens stay in the borrower's wallet, and locked shares keep their holder-reward eligibility |
| Global rewards | Unlimited global assets; each PositionNFT initially selects up to 12 reward assets under a governance-raiseable 64-asset hard ceiling |
| Global non-swap fee split | Default 90% to matured selected global stake and 10% to treasury; unavailable staker allocation goes to treasury |
| Basket credit fee split | Default 45% to eligible basket holders, 45% to eligible STATICS stakers, and 10% to treasury; treasury receives unavailable shares and rounding remainders |
| Canonical swap fees | Separate input and output hook fees; global default is 5 BPS on each realized leg, with bounded creator selection at general-pool creation and admin PoolId overrides |
| Swap-fee split | Basket default 15% POL, 30% basket holders, 30% Statics stakers, 5% creator, 20% treasury. General default 40% POL, 35% Statics stakers, 5% creator, 20% treasury. |
| Protocol-pool native LP fee | Creator-selected static fee per pool, from 0 through 999,999 pips |
| Protocol-owned liquidity | PoolId-bound PositionManager NFT portfolios funded from settled swap-fee inventory and managed through custody-constrained explicit actions |
| Dollar Risk incentives | Permissionless series funding in collateral, Statics Dollar, or configured STATICS; released only when supplied Risk liquidity is consumed |
| Flash callbacks | Dedicated basket-vector and single-asset callbacks may compose with ordinary Statics actions when physical liquidity remains; all nested flash modes are blocked |
| Upgradeability | Pre-release EIP-2535 Diamonds owned by one timelock; intended final release removes Diamond-cut authority after governance review |

### Fee-source routing summary

| Source | Initial routing | Fallback or secondary routing |
| --- | --- | --- |
| Basket creation fee | Native asset sent directly to configured treasury | Creation reverts if the exact fee cannot be forwarded |
| Basket mint and redemption fees | Constituent assets fund the originating basket's holder reward index and treasury | Governance configures one split per basket, defaulting to 100% to eligible basket holders. Treasury gets the remainder and the full fee when the holder allocation is unavailable. |
| Basket-loan origination fee | The in-kind fee withheld from the gross draw enters the basket credit fee split | Treasury receives each unavailable reward share |
| Basket-loan extension fee | Full measured constituent receipt enters the basket credit fee split | Treasury receives each unavailable reward share |
| Quoted flash fee | The fee receipt enters global non-swap rewards | Configured global share or treasury-only rule |
| Canonical swap hook fee | Effective global or pool-specific rates and five-way split | Disabled POL and unavailable Statics-staker shares redirect to treasury. Unavailable basket-holder shares redirect to active POL or treasury. |
| Mature basket-loan recovery penalty | 20% to the caller, rounded down, and the remainder to the basket credit fee split for each healthy constituent | Treasury receives each unavailable reward share of the protocol amount |
| Pegged-profile mint and redemption fee | Entire collateral-token fee enters global non-swap rewards | Same global 90/10 or treasury-only rule |
| Active volatile-series fee | Configured insurance share to insurance; complete remaining reward share enters global non-swap rewards | Ineligible series or profile mode sends the complete would-be reward share to insurance |
| Pairing-vault redemption economics | Fixed senior collateral to redeemer; junior residual plus 80% of the pairing fee to consumed Risk liquidity | Remaining 20% of the pairing fee tops up profile insurance |
| Permissionless Dollar Risk incentives | Series-isolated collateral, Statics Dollar, or configured staking-token reserves | Pairing fills release reserves pro rata; unused reserves roll to a healthy successor series or enter global non-swap rewards after profile retirement |
| ExitOnly managed-POL unwind | Explicitly closed positions return principal to PoolId-bound POL custody; final released inventory accrues to global treasury | No position, LP, or staker claim is created |

### Release qualification

This document describes the current implementation model, not an audit,
immutable release record, or production qualification. The source-controlled
Robinhood Chain testnet manifest records a public test deployment, governed
upgrades, verified sources, fixtures, and a genesis basket. It is useful
integration evidence, but its mock collateral,
faucet, two-minute timelock, and test parameters are deliberately not
production defaults. Production value requires independent contract and
governance review, target-chain rehearsal, verified contract publication,
explicit governance and economic configuration, and successful validation
against one exact release commit.

A release qualification record must bind one source commit and design version
to compiler settings, constructor and governance inputs, dependency and
selector manifests, runtime-code hashes, test profiles and timestamps, deployed
addresses, and explorer verification. Checked-in chain-31337 rehearsal
manifests remain local test artifacts. The separate chain-46630 deployment
manifest is public testnet evidence, but it does not qualify a later production
binary or configuration.

## Design Principles and Boundaries

### Principles

- Preserve fixed basket quantities rather than converting baskets into
  ERC-4626 vaults or price-based funds.
- Keep one user-facing Diamond and one shared PositionNFT while retaining
  module-local and basket-local accounting.
- Measure real token balance deltas at every custody boundary.
- Use typed public entrypoints; do not add arbitrary target-and-calldata
  execution.
- Keep ordinary fees, approvals, slippage checks, and lifecycle restrictions
  active during composed operations.
- Make risk-reducing maintenance permissionless where the recipient and
  accounting result are fixed.

### Explicit boundaries

Statics does not provide:

- an asset allowlist or compatibility certification;
- NAV accounting, oracle-priced basket minting, or ERC-4626 semantics;
- cross-basket backing, debt netting, or cross-product collateralization;
- privileged flash-loan callbacks or fee exemptions;
- a generic arbitrage router, receiver registry, or arbitrary executor;
- a guarantee that arbitrary ERC-20 behavior is compatible;
- automatic background execution;
- arbitrary withdrawal authority over protocol-owned liquidity; or
- live in-place replacement of immutable V1 hook, PoolManager, or manager
  dependencies after final immutability.

## System Topology

```text
Users and integrators
        |
        v
StaticsDiamond
├── EIP-2535 dispatch and governance
├── PositionNFT ERC-721
├── basket creation, mint, redeem, collateral, lending, and flash loans
├── global staking, reward claims, and treasury fee distribution
├── Statics Dollar typed gateway, Risk liquidity, and funded incentives
├── shared custody reservations
└── canonical pool lifecycle and borrow-to-liquidity
        |
        +-------------------------> StaticsDollarCoreDiamond
        |                           ├── collateral and issuance
        |                           ├── health and transitions
        |                           ├── insurance and recovery
        |                           └── risk-series state
        |
        +-------------------------> StaticsSwapFeeHook
        |                           ├── bilateral swap fees
        |                           └── PoolManager-claim fee inventory
        |
        +-------------------------> StaticsLiquidityManager
                                    ├── typed user PositionManager NFT creation
                                    └── PoolId-bound protocol POL positions
```

### Fresh-deployment shape

The current launcher and deployment tests expect:

- **35 facets / 229 selectors** on the staged Phase 1 `StaticsDiamond`;
- **51 facets / 361 selectors** after base Phase 2;
- **56 facets / 419 selectors** after base Phase 3;
- **61 facets / 446 selectors** on the full-stack `StaticsDiamond`; and
- **11 facets / 95 selectors** on `StaticsDollarCoreDiamond`.

These source expectations come from one canonical four-phase plan and are
verified through deployment-test loupe enumeration plus final staged-to-fresh
runtime parity for both Diamonds. The combined public-hook and conversion cut
installs 54 facets and 371 selectors on the Phase 1 deployment. Governed upgrades can change the live
selector set without changing either Diamond address, so current deployed
state belongs in the deployment manifest rather than this design document.
Structural Position changes require an explicit storage-compatibility and
migration design; they must not be inferred safe from the fresh-launch
selector manifest.

Checked-in Core rehearsal snapshots record the selector shape before and after
the rehearsed terminal governance cut. That rehearsal deliberately removes
`diamondCut` and `transferOwnership` while proving the remaining value paths
still execute; it is separate from Core bootstrap finalization, which validates
wiring and clears bootstrap authority without removing selectors. Regenerate
rehearsal snapshots from the exact release commit before treating them as
release evidence.

`StaticsDiamond` is simultaneously the basket action address, PositionNFT
address, Statics Dollar gateway, Core periphery, Core fee receiver, and managed
recovery holder. There is no separate user router or PositionNFT proxy.

### Economic isolation

For every asset, the Diamond distinguishes:

- each basket's backing, debt, and recovery accounting;
- each basket's holder reward reservation;
- Statics Dollar periphery reservations;
- global fee liabilities and treasury accrual;
- configured staking-token custody; and
- unreserved donations.

Global rewards intentionally aggregate eligible fees from multiple baskets and
Dollar profiles by reward asset. That aggregation is confined to the fee
account and never increases BasketToken redemption backing.

## Tokens and Ownership Objects

| Object | Standard | Owner or holder | Purpose |
| --- | --- | --- | --- |
| Genesis NFT | ERC-721 | Users or Genesis Vault inventory | Scarce onchain identity and fixed claim on 180,000 vault-backed STATICS plus a post-epoch 1/5,555 native ETH reserve share |
| BasketToken | ERC-20 Permit | Wallets and external venues | Claim on a fixed constituent bundle, with transfers subject to distributor approval or protocol settlement rules |
| PositionNFT | ERC-721 | User-selected owner | Owns staking, gauge allocations, Dollar legs, and tracked Morpho positions |
| Staking token | Configured ERC-20; testnet `STATICS` also supports Permit | Reserved by `StaticsDiamond` per position | Stake weight; each reward asset uses only opted-in eligible stake as its denominator |
| Statics Dollar (`USDstx`) | ERC-20 Permit | Users and integrations | Senior Dollar claim |
| Risk Shares (`ethLEV`) | ERC-1155 | Users or PositionNFT legs | Series-specific residual Dollar risk |
| User v4 LP NFT | Uniswap PositionManager ERC-721 | User-selected recipient | Ordinary Uniswap v4 liquidity earning the pool's native LP fee |

Every protocol pool uses its creator-selected static native LP fee. User v4
positions earn that fee through ordinary PositionManager accounting while
swaps separately pay the Statics hook's configured bilateral fees.

The standalone release creates exactly 1,000,000,000 STATICS through
`DopplerERC20V1`, with no discretionary post-deployment mint authority. It
allocates 200,000,000 STATICS to treasury and 800,000,000 STATICS to the
Doppler public inventory market. All 5,555 Genesis NFTs begin in Genesis Vault
inventory and enter circulation only when a buyer supplies the fixed
180,000-STATICS backing amount. During the immutable Genesis Epoch acquisition
and redemption move STATICS only; after the epoch each Genesis additionally
carries a 1/5,555 share of a permanent, never-withdrawable native ETH reserve.

## Shared PositionNFT

One PositionNFT can own several independent legs:

- a global staking balance and accrued multi-asset claims;
- range-gauge allocations and accrued allocator rewards;
- tracked Morpho collateral and debt;
- immediately consumable Statics Dollar Risk Share liquidity, funded
  incentives, fill proceeds, and series-migration credits;
- pairing-vault state; and
- one optional linked Genesis NFT that supplies the Position's global STATICS
  reward multiplier without entering Diamond custody.

ERC-721 ownership and approvals authorize attached legs. Transferring the NFT
transfers its staking balance, reward claims, collateral, and obligations.
User-owned v4 LP NFTs are not PositionNFT legs and do not transfer with it.
Integrators must inspect every active leg before accepting a transfer.

Genesis linkage is stricter than ordinary leg authority: only the actual owner
of both NFTs may link or unlink. While linked, owner-changing transfer of either
NFT is blocked and both expose ERC-5192 lock state. Recovery severs the link,
returns the Position multiplier to 1.00x, and leaves Position ownership and all
unrelated Position ledger state unchanged.

The Diamond implements the pre-ERC Modular Position NFT reporting interface
(`0x212b8e93`). `positionState` reports current existence, a structural nonce,
active-leg count, and unresolved-loan-obligation count. `isLegActive` provides
constant-time membership and `isPositionClosable` applies every aggregate, the
mint-initialization guard, and the bounded historically tracked Morpho-account
emptiness check used by `closePosition`. The nonce starts at one on mint and
increments for Leg attachment, Leg detachment, loan-obligation changes, and
Closure. It does not change for transfer, approval, reward settlement, or loan
extension.
Position identity remains the qualified `(chain ID, Diamond, token ID)` tuple;
Statics does not expose a redundant Position Key hash.

Opening a Position NFT requires the exact native amount returned by
`positionCreationFee()`. The initial deployment target is `0.001 ETH`; the
Diamond owner may change the raw amount without an artificial cap, and zero
means free Position creation. Direct creation and every atomic create-and-use
path enforce the same fee and forward it immediately, in full, to the canonical
treasury. The Diamond does not retain or internally accrue this native value.
Adding legs, collateral, stake, liquidity, or debt to an existing Position does
not pay the fee again. Closing a Position and opening another creates a new NFT
and pays the then-current fee.

Each valid PositionNFT exposes Base64 JSON through `tokenURI`. It names the
token, describes it as a transferable financial account, and embeds a stable
logo-and-ID SVG assembled internally without a mutable renderer. It includes no
live status, achievement, yield, debt, health, or rarity semantics. Generative
and tier-aware onchain SVG identity belongs to the scarce Genesis collection.

`closePosition` succeeds only after the Position's enumerable balances,
claims, Dollar legs, and historically tracked Morpho collateral and debt
positions are empty. Basket balances, holder claims, and loans belong to the
wallet and are independent of PositionNFT transfer and closure. Morpho loan-token
`supplyShares` are not a supported PNFT-account asset, are not checked at close,
and have no Statics withdrawal path in this release; lenders must supply under
an address they control rather than on behalf of a PNFT account. Native assets,
NFTs, arbitrary raw tokens, and surplus deposited directly into a registered but
never-tracked Morpho market likewise cannot all be enumerated. If the Morpho
account was already deployed, closure therefore preserves the actual final owner
as its permanent recovery beneficiary. That beneficiary retains only raw ERC-20
token and registered-market untracked-collateral withdrawal authority; NFT
approvals and all operating authority end on burn. Externally held Uniswap v4
NFTs are not PositionNFT legs and do not move with a PositionNFT transfer.

### Reward eligibility comparison

| Reward rail | Weight | Eligibility | Exit behavior |
| --- | --- | --- | --- |
| Basket holder rewards | Eligible wallet-held BasketTokens in one basket, including locked shares | A new balance matures at the first hourly boundary at least 24 hours after receipt. Further receipts use the pending balance's weighted start time. | Transfers and burns consume pending shares first. The wallet keeps accrued claims after exit. |
| Global Statics rewards | Configured ERC-20 stake selected into one reward asset | Initial stake, new selections, and top-up deltas mature at an hourly boundary 24–25 hours later; each positive stake ingress separately starts or extends the governed gauge-allocation cooldown | Undeployed stake has no withdrawal cooldown and withdrawal consumes pending first; Morpho collateral must be recalled before withdrawal |
| Uniswap v4 LP fees | Liquidity in a user-owned PositionManager NFT | Ordinary pool-native accounting | The NFT remains under its recipient's control and is not a PositionNFT leg |
| Dollar Risk liquidity | Supplied series Risk Shares | No passive eligibility: staking makes shares immediately consumable | Unconsumed effective shares remain withdrawable; pairing consumption creates junior, fee, and proportional funded-incentive proceeds; recovery may create migration credits |

## Static Basket Model

A basket definition contains:

- one to sixteen unique, nonzero ERC-20 asset addresses;
- a nonzero static bundle amount for each asset;
- independent flat mint and redemption fee-tier arrays;
- flash, origination, and extension percentage fees;
- LTV at or below 9,500 BPS;
- a debt-proportional recovery penalty whose maximum rounded charge still fits
  inside the remaining collateral; and
- a loan duration.

The percentage fees are capped at 10,000 BPS. Flat fee-tier values are
BasketToken-denominated quantities, not percentages. Tier arrays may be empty,
unordered, or contain duplicate thresholds. Selection scans all entries and
uses the greatest threshold not exceeding the action size; a later entry wins
when thresholds are equal. Clients should not assume sorted or unique tiers.

When `creationFee()` is zero, public creation is closed and only the Diamond
owner may create a basket with zero native value. A positive fee opens creation
to any caller that pays the exact amount. The fee is therefore both the public
admission switch and the required payment; zero never means free public
creation. Creation records the creator for discovery but gives that address no
administrative authority. This switch does not approve or certify constituent
tokens.

Creation requires one launch-price and paired-asset budget per constituent.
The price is expressed semantically as the square root of constituent units per
BasketToken, independent of Uniswap currency ordering. The aligned
`maxAmountsIn` value caps the creator's complete debit for that constituent:
the paired-asset amount plus the backing and ordinary mint fee required for the
aggregate BasketTokens placed across all canonical pools.

The single creation call deploys the permit-enabled BasketToken, registers and
initializes every canonical PoolKey, registers every pool with the installed
liquidity manager, mints the aggregate pool BasketTokens through ordinary
backing and fee accounting, and seeds managed POL positions through the
protocol's custody-constrained manager. The owner uses exactly the same funded
path for a controlled genesis
basket. If any constituent fails, the native creation fee, token deployment,
pool state, backing, reservations, and managed POL positions all roll back.
There is no valid unseeded or partially launched basket state.

`launchBasketPools` and `mintBasketLaunch` are Diamond-self-only implementation
helpers used by `createBasket`; they are not alternative public launch routes.
The creator must approve and fund each constituent for both the paired pool
side and the ordinary mint backing plus fee. Launch requires the hook and
liquidity manager to be installed, exact minimum receipts for every seed, a
fresh deadline, and aggregate per-asset debit caps.

### Aggregate-supply backing

For constituent bundle amount `b[i]` and BasketToken supply `S`, required
backing is:

```text
backing[i](S) = ceil(b[i] * S / 1e18)
```

Mint and redemption use differences between aggregate backing values. This
prevents per-action rounding from accumulating an accounting deficit.

Only basket vault balances back BasketToken supply. Global fees, basket and LP
reward reserves, staking custody, Dollar books, and hook liquidity are
separate.

## Basket Minting and Redemption

### Minting

`quoteMint` returns each asset's backing increase plus the selected flat fee.
The caller supplies per-asset maximums. The Diamond measures inbound receipts,
credits the backing increase to the basket vault, allocates the fee between the
basket holder reward reservation and treasury, and mints the requested BasketTokens.

`mint` issues the shares to the specified receiver. An eligible receiver's
new shares enter holder-reward maturity tracking.

### Redemption

`quoteRedeem` returns each asset's backing reduction less the selected flat
fee. The Diamond burns BasketTokens, reduces basket backing, transfers the
receiver's net assets subject to per-asset minimums, and allocates the retained
fee between the basket holder reward reservation and treasury.

`redeem` burns the caller's spendable shares. A credit lock excludes shares
from transfers and redemption. The wallet's locked balance can secure
multiple loans subject to the remaining capacity of each constituent.
Governance can change `basketMintRedemptionStakerShareBps` for future holder
allocations without changing user fee tiers or accrued rewards.

## Basket Holder Rewards

Each BasketToken has a `rewardLedger()` with a wallet-based denominator and a
fixed reward set consisting of the BasketToken and its constituents. Minting
and transfers to included wallets start pending eligibility automatically.
The ledger excludes the Diamond, PoolManager, BasketToken, ledger, zero address,
and conversion custody addresses committed at basket creation.

A new pending balance matures at the first hourly boundary at least 24 hours
after receipt. Further receipts recompute the pending balance's weighted start
and maturity. Mature shares retain eligibility through top-ups. Transfers and
burns consume pending shares first and preserve the sending wallet's accrued
credit. Borrowing and repayment change the credit lock without moving shares.
Recovery burns follow the same pending-first accounting as other burns.

Eligible balances receive the holder share of canonical swap fees, primary
mint and redemption fees, credit fees, and permissionless reward funding.
Each basket-and-asset index distributes that asset pro rata at 1e27 precision.
Mint fees enter the index before minting and redemption fees after burning.
When the holder allocation is unavailable, primary and credit fees route that
share to treasury. The swap hook redirects an unavailable share to active POL
with positive effective funding, or to treasury. The Diamond routes a redeemed
swap share to treasury if it cannot allocate it when payment arrives.
`fundBasketHolderRewards` reserves measured receipts and requires eligible
supply and a supported, fundable asset. Whole-token rounding dust that has
been assigned to treasury can be swept with `syncBasketHolderRewardDust`.

`walletEligibility(wallet)` on the ledger shows eligible and pending balances
and their timing. `basketHolderEarned(basketId, wallet, asset)` reports accrued
credit, including after exit. `claimBasketHolderRewards(basketId, assetMask)`
pays the caller from the basket's separate holder reward reservation. Bit 0
selects the BasketToken and bits 1 through N select constituents in basket
order. The result contains one entry per bit position, with zeros for
unselected assets. `claimBasketHolderRewardFor` and `claimForMany` pay the
beneficiaries directly in one asset. A wallet can disable third-party claims
with `setBasketHolderThirdPartyClaimsAllowed(false)`.

## Global Staking and Rewards

Statics has one immutable-at-initialization staking-token address. The token
must be a deployed contract and staking transfers must be exact: taxed or
otherwise balance-changing staking tokens are rejected.

Raw stake is always tracked separately from effective reward weight. Base
positions use 10,000 BPS; a linked Genesis supplies the registry's current
10,000-to-12,500 BPS multiplier. Each reward denominator and position
settlement uses `floor(raw stake * multiplierBps / 10,000)`, while custody,
withdrawals, `totalStaked()`, collateral, governance, and every non-global
reward rail continue using unmultiplied principal. A multiplier transition
settles the completed interval before replacing weight and never resets a
pending stake bucket's maturity.

`createAndStake` creates a PositionNFT, selects its initial reward assets, and
stakes in one call. `stake` increases an existing authorized position.
`optInRewardAssets` and `optOutRewardAssets` manage that position's selections.
Undeployed stake has no withdrawal cooldown; stake supplied to Morpho must first
be recalled. Each positive stake ingress separately starts or extends the
PositionNFT's governed gauge-allocation cooldown without interrupting existing
allocations or locking unallocated principal. Initial stake, new selections, and top-ups enter a per-asset pending
tranche that matures at the next hourly boundary at least 24 hours later. Mature
stake remains eligible when a position is increased.
Fee accrual and position interactions roll the affected asset's bounded
maturity ring before updating its index. Each matured bucket records its
activation index so pending stake cannot capture historical fees. `unstake`
removes pending stake before eligible stake and requires an exact outbound
transfer. A full unstake clears the selection list while preserving already
settled claims.

### Non-swap fee routing

Repayment excess, exact quoted flash fees, pegged-profile fees, and the
global share of eligible volatile-series fees enter the global non-swap fee
ledger. If the asset has nonzero matured eligible selected stake:

```text
staker amount  = floor(gross fee * non-swap staker bps / 10,000)
treasury amount = gross fee - staker amount
```

If the asset has no eligible selected stake, no new staker liability is created
and the entire fee accrues to treasury. The default staker share is 9,000
basis points. The allocation remainder belongs to treasury. Index division floors `staker amount * 1e27 / eligibleWeight`, while
`indexedAmount` records the complete staker allocation. Before the denominator
or multiplier cohort changes, whole-token value still held in numerator carry
is routed to treasury and the remaining numerator residue is cleared. Indexed
whole-token value that never crystallizes to a position is also routed to
treasury when that asset's eligible weight returns to zero.

### Reward indexes and claims

The ledger can create a reward book for any asset and uses 1e27 index
precision. Each PositionNFT initially may select up to 12 assets. Timelock
governance may raise that active limit to any strictly greater value through
the immutable 64-asset hard ceiling, but it cannot lower the limit. The hard
ceiling keeps every position-owned action bounded without imposing a
protocol-wide asset cap. Each asset's index denominator is the matured eligible
stake of positions currently selected into that asset. A new selection enters
pending state; its maturity bucket records the then-current index, and the
position accrues only from that activation index. Opt-out settles earned value
before removing both eligible and pending stake.

The active limit applies when adding a selection. Historical claimables do not
consume selection capacity.

Claims are pull-based, require PositionNFT authorization, and accept a
per-asset minimum received amount. Claim settlement transfers from the global
fee reservation and never reduces basket backing.

`pendingRewards`, `stakePosition`, `positionRewardAssets`,
`isRewardAssetOptedIn`, and `rewardSelection` are public reads for existing
PositionNFTs. `rewardSelection` reports selected,
eligible, pending, and exact maturity state. `rewardAsset`,
`maxRewardAssetsPerPosition`, `hardMaxRewardAssetsPerPosition`,
`rewardEligibilityDelay`,
`rewardEligibilityBucketSize`, `stakingToken`, `totalStaked`,
`treasuryAccrued`, and `canAccrueStakerRewards` expose global configuration or
state. `increaseMaxRewardAssetsPerPosition` is owner-only and emits
`MaxRewardAssetsPerPositionIncreased` after a successful raise.

Anyone may call `distributeTreasuryFees(asset)`, but the destination is always
the configured treasury. The caller cannot choose a recipient.

## Wallet-Owned Basket Lending

A borrower draws selected gross constituent amounts. An open assigns an
independent loan ID and maturity. A borrower can increase any unexpired loan
in the same basket, adding to an existing debt or selecting a new asset.
Origination fees are withheld from the new gross amounts in kind. The Diamond
records gross principal and preserves the complete BasketToken balance.

Each healthy loan leg requires enough backing to cover its remaining principal
plus penalty and its principal at the configured LTV. The wallet adds these
requirements by constituent, subtracts matching released entitlement, and
locks enough full credit increments to meet the highest remaining requirement.
The borrower caps the resulting total wallet lock and the decrease in free
released backing for each constituent. Locked shares stay in the wallet and
keep their reward eligibility.

Anyone can pay a packed vector of healthy principal against one ID. Repayment
credits the exact requested amounts and rejects an overpayment. The borrower
can offset debt with matching released entitlement or withdraw free released
backing by asset. Paying or offsetting an ID can reduce the shared lock while
the other IDs keep their terms. The borrower can extend an active basket's
loan at or before maturity by paying the exact fees quoted on outstanding
principal. The configured duration is added to that ID.

Recovery becomes permissionless strictly after maturity plus one hour. It
applies matching released backing to that loan's healthy principal and
explicit penalty. It burns only the additional BasketToken increments needed
to cover the shortfall. The resulting entitlement protects surviving
requirements and leaves any free backing claimable by the borrower. The caller
gets 20% of the actual penalty in each healthy asset, rounded down. The fee
allocation receives the remaining penalty. The burn consumes pending shares
before eligible shares and preserves accrued rewards.

Impairment permanently excludes the marked constituent from active credit
requirements and freezes the remaining recovery reserve already held for it.
Impaired principal is written off when the corresponding ID closes, without
releasing frozen cash. Healthy repayment, recovery, and claims remain usable.
Anyone may synchronize a stale recorded lock, and a permitted BasketToken
debit can refresh it as needed.

Governance sets the protocol-wide holder and STATICS staker shares with
`setBasketCreditFeeAllocation(uint16,uint16)`. Both default to 4,500 basis
points, and their sum is at most 10,000. For each constituent fee, multiply the
gross amount by each configured share and round down. Basket rewards accrue
against eligible wallet shares after any burn. STATICS rewards accrue against
matured, selected stake for that constituent. Treasury receives the residual
after eligible allocations. An unavailable leg contributes its full nominal
share to treasury independently of the other leg.

At 95% LTV, an ideal zero-fee full-vector remint sequence stays below 20 times
the initial shares and 19 times the initial share-equivalent debt.
Routers must impose their own depth, quote-freshness, approval, and slippage
limits.

## Diamond-Wide Flash Loans

Basket flash loans borrow the basket's configured constituent vector for a
BasketToken-equivalent share amount. `quoteFlashLoan` returns principal and a
basket-specific quoted fee for every constituent. The basket defines the
vector, but every principal amount is sourced from the Diamond's raw physical
ERC-20 balance rather than that basket's vault or custody reservation.

`flashLoanAsset` provides a separate single-asset path with
`quoteFlashLoanAsset` and `maxFlashLoan`. It uses a protocol-wide,
timelock-governed `singleAssetFlashFeeBps`, initialized from the required
deployment input at 5 BPS, and a dedicated
`IStaticsFlashAssetBorrower.onStaticsFlashLoanAsset` callback. It does not use
a sentinel basket ID or expose arbitrary public multi-asset requests.

`FlashLoanFacet` uses OpenZeppelin `ReentrancyGuardTransient`. Short persistent
guard phases protect disbursement and repayment accounting, while the selected
typed receiver callback runs outside the common persistent guard. Therefore a
callback may call ordinary public entrypoints when the remaining physical
liquidity can satisfy their checks. Those calls receive no privilege and pay
all normal fees. The transient guard rejects nested basket, asset, and
cross-mode flash calls.

Outbound disbursement must debit the Diamond and credit the receiver by exactly
the quoted principal. Outbound-tax and sender-extra-tax assets are incompatible
and revert atomically.

For each asset, the Diamond snapshots its starting balance before disbursement.
Flash principal does not change basket vaults, account reservations, or global
reservations. After the callback returns the mode-specific hash, the Diamond
collects exact principal plus quoted fee using measured sender and receiver
deltas. Success requires:

```text
ending Diamond balance >= starting Diamond balance + quoted fee
```

Only the quoted fee is newly reserved and enters the global non-swap fee
ledger. An inexact repayment token, callback revert, invalid return hash,
nested flash attempt, or insufficient ending balance reverts the entire
transaction.

### Arbitrage composition

An overpriced multi-asset route can borrow the constituent vector, pay the
ordinary mint fee, mint BasketTokens, divide them among canonical pools, sell
them, and retain profit only after every constituent repayment and minimum
profit is covered.

An underpriced multi-asset route can borrow the complete constituent vector,
use caller-bounded amounts of each constituent to buy discounted BasketTokens
through the corresponding canonical pools, redeem the acquired BasketTokens,
and retain profit only after every constituent repayment and minimum profit is
covered.

Statics ships a narrow optional `StaticsFlashArbitrageReceiver` for the
overpriced mint-and-sell and underpriced buy-and-redeem directions. Each route
requires the complete canonical pool vector, per-asset net profit floors, and a
deadline. Mint-and-sell pulls only static-mint top-ups. Buy-and-redeem caps each
exact constituent input at that asset's flash principal, buys through at most
one canonical pool per constituent, and redeems only the BasketTokens acquired
by the route. Both paths use ordinary fee-paying entrypoints, approve exact
repayment, return every net profit asset to the caller, preserve pre-existing
route balances, and retain no route balances. The receiver has no owner,
arbitrary calls, external venues, venue discovery, top-ups for buy-and-redeem,
or privileged fee path. Searchers remain responsible for executable quotes,
gas, allocations, and minimums. Statics provides no receiver allowlist,
generic router, callback privilege, or fee exemption. Cancun transient storage
(EIP-1153) is a deployment prerequisite.

## Protocol Uniswap v4 Liquidity

There is at most one canonical hooked pool per basket constituent. Its
currencies are the BasketToken and constituent, with:

| Parameter | Current value |
| --- | --- |
| Native v4 LP fee | Creator-selected static fee from 0 through 999,999 pips |
| Tick spacing | Creator-selected integer from 1 through 32,767 |

Initialization is atomic with basket creation and uses the creator-supplied
price and asset budget. A successful creation makes the pool immediately
swappable and available to the typed borrow-to-liquidity path. There is no
standalone initialization, activation, checkpoint,
or manager-sync action. Liquidity entry uses current pool state and remains
bounded by caller-supplied token caps and deadlines.

The installed hook rejects native currency, dynamic-fee PoolKeys, and the
1,000,000-pip fee boundary. Unregistered pools are not protocol pools.

Anyone may also create a **general pool** between any two compatible ERC-20
assets once permissionless creation is enabled. The creator selects the pair,
raw-unit initial price, a valid tick spacing (1 through 32,767), a static
native LP fee (0 through 999,999 pips), and an initial bilateral hook-fee rate.
Each hook-fee leg must be at least the live governed default at execution and
both legs together cannot exceed 200 BPS. Statics fixes the installed hook.
`createPool(params, creatorAuthorization)` registers the pool with the hook and
initializes it in PoolManager atomically. Unlike basket launch, general-pool
creation does not require an initial managed-POL position. General POL is
disabled by default, so its would-be share routes to treasury and creates no
dormant inventory or management obligation. The creator may permanently
activate managed POL by paying the exact governed native activation fee at
creation or later. Activation affects future swaps only. The pool is active
immediately, with no TWAP, oracle, warmup, or activation dependency.

General pools have an independent `poolCreationFeeAmount`, separate from the
basket and PositionNFT creation fees, that doubles as the permissionless-
creation switch. When it is zero, only the Diamond owner may create a pool
(with `msg.value == 0`); when it is nonzero, every caller, including the owner,
must pay the exact fee, which is forwarded atomically to treasury. Creator
attribution uses EIP-712 authorization (domain `name = "Statics Protocol
Pools"`, `version = "4"`, current chain, `verifyingContract = StaticsDiamond`)
validated for EOA and ERC-1271 creators through `SignatureChecker`. The signed
digest binds the PoolId, normalized price, both initial hook-fee legs, creator,
the managed-POL activation choice,
unordered nonce, and deadline. PoolId binds the pair, native LP fee, tick
spacing, and mandatory hook. When the creation fee is nonzero, a direct
creator (`creator == msg.sender`) may pass empty authorization and consumes no
nonce; while creation is disabled the owner may designate any nonzero creator
without a signature; otherwise the named creator must supply a valid
authorization whose nonce is consumed. A creator can cancel
an unused authorization with `invalidatePoolCreationNonce`. Relayed
authorization does not bind `msg.sender`, so a copied transaction can pay the
fee and initialize the pool first but cannot change the creator named in the
authorization, PoolId, price, or initial hook fees.
Distinct native LP fees or tick spacings for the same pair are distinct PoolIds;
a different initial price or hook fee alone cannot create a new PoolId, and an
exact PoolKey duplicate reverts. Selecting the exact live hook default leaves
the pool inheriting future default changes. Selecting either leg above the
default stores both selected legs as a fixed PoolId override. Governance may
replace or clear that override; the creator has no post-creation fee setter.

`protocolPool(poolId)` normalizes registered pool records, and
`protocolPoolCreator(poolId)` returns the current creator. Canonical basket
pools retain their recorded creator. In `General` and `PermissionedGeneral`
pools, the current creator proposes a successor with `proposePoolCreator`, and
the successor takes control through `acceptPoolCreator`. Acceptance resets the
revenue recipient to the new creator. The current creator can designate a
different recipient with `setCreatorRevenueRecipient`. Acceptance also
invalidates prior configuration authorizations for permissioned pools. General
registration is market configuration only: it does not admit assets as basket
backing, Dollar collateral, lending assets, or basket rewards, and a pool's
spot price, TWAP, or liquidity is never a Statics solvency input. Discovery is
event-indexed through `ProtocolPoolCreated`, `CanonicalPoolInitialized`,
`ProtocolPoolFeeRateSet`, `PoolCreationFeeSet`, creator credit and claim
events, and staged `GeneralPoolDecommissionStarted` and
`GeneralPoolDecommissionFinalized` events rather than stored in an unbounded
array.

### Bilateral hook fees

The hook charges separately against realized input and output legs. The launch
manifest configures the global default at 5 BPS on each leg. Basket pools
inherit the live default. A general-pool creator may select a higher initial
rate when each leg is at least the live default and their sum does not exceed
200 BPS. An exact-default selection continues to inherit; a higher selection
stores both legs as a PoolId override. Clearing an override restores
inheritance. Fee **allocation** is set by two global profiles. Governance may
adjust the default, PoolId overrides, and allocation profiles, but the combined
input-plus-output fee cannot exceed 200 BPS. Creators have no post-creation rate
setter. The creator share is permanently fixed at 500 BPS,
and each configurable profile must total exactly 9,500 BPS so that the profile
plus the fixed creator share sums to 10,000 BPS.

For each charged leg, the launch basket-pool split is:

```text
15% managed POL funding
30% eligible basket holders
30% global Statics stakers
5% creator (fixed)
20% treasury
```

The launch general-pool split omits the basket-holder share:

```text
40% managed POL funding when activated
35% global Statics stakers
5% creator (fixed)
20% treasury
```

Treasury receives split dust. If the basket has no eligible wallet supply, the
hook redirects the basket-holder share to managed POL with positive effective
funding, or to treasury. If global Statics staking cannot accept the reward
asset, that share redirects to treasury. The fixed creator share accrues to
the PoolId and asset.

Basket-holder fees enter the basket-specific holder reward reservation once
routed by the Diamond. Statics-staker, creator, and treasury shares use the
Diamond's fee account. The recorded creator of a canonical basket pool submits
its claims and chooses the receiver. Anyone can submit a general or
permissioned-pool claim to the pool's current configured recipient. Pending
credits stay with the PoolId through creator and recipient changes, so a claim
pays according to the configuration at the time of payout.
The managed-POL share remains as PoolManager claims in the hook until a
permissionless settlement moves an explicit amount into the PoolId-specific
POL custody account. An authorized POL operator may then open, increase,
decrease, harvest, or close explicit positions through the liquidity manager.
The operator chooses strategy parameters but cannot choose recipients:
principal, refunds, and position NFTs remain protocol-owned. Native LP fees
are harvested separately into treasury accounting and never become POL
principal automatically.

Governance may set a PoolId-specific POL funding share from zero through the
current class POL-plus-treasury bucket. A stale override is capped if a later
global allocation shrinks that bucket, so it cannot underflow fee accounting
or stop swaps. Setting funding to zero stops future POL accrual but does not
close or disable the existing portfolio.

Fee rate and fee allocation are separate policy dimensions. Timelocked Diamond
governance may set a PoolId's `PoolSwapFeeRate` with `setProtocolPoolFeeRate`
(combined at most 200 BPS) and may reconfigure the independent basket and
general allocation profiles with `setBasketFeeAllocation` and
`setGeneralFeeAllocation`. Each configurable profile must total 9,500 BPS
beside the fixed 500-BPS creator share. Changing a rate does not change the
applicable profile, and changing a profile does not change any PoolId's rate.

Profile and rate changes affect only future charges and allocation: settled or
pending POL is not released or reclassified, and existing positions remain
actively manageable. The fallback rules still apply to future charges. No
threshold, volume, liquidity, or oracle rule changes a rate or profile
automatically.

The hook checks basket eligibility at allocation and again before redeeming any
pending share. After redemption, the Diamond checks that the ledger can accept
the asset and amount. If eligibility disappears or the ledger cannot allocate
the redeemed amount, it accrues to treasury.

General pools encode a zero basket-holder share. The Statics-staker, creator,
and treasury routes behave as they do for canonical basket pools.

Managed POL uses ordinary PositionManager NFTs with typed protocol bindings.
There is no protocol-wide position limit or transaction that scans every
position. Actions target explicit position IDs. Native fees are collected
separately, routed exclusively to treasury, and never compounded automatically.

### Exit-only unwind

After a basket enters `ExitOnly`, its managed POL positions must be decreased
and closed through explicit bounded operator transactions. Anyone may then call
`unwindBasketLiquidity` once per constituent. The flow marks the pool
decommissioned, settles remaining hook claims and undeployed POL inventory,
burns returned BasketTokens, reduces their represented backing, and accrues the
released constituent and backing reclassification to global treasury fees.
User-owned PositionManager NFTs are untouched.

### User-owned protocol-pool liquidity

Users may provide liquidity through ordinary PositionManager NFTs and receive
the configured native Uniswap v4 LP fee without entering Statics custody.
Public protocol pools additionally expose an opt-in range-gauge path. That path
binds one concentrated-liquidity NFT per PoolId to a transferable Statics
PositionNFT, places the underlying NFT in the immutable liquidity manager, and
maintains a separate Diamond reward index for explicitly funded incentives.
The gauge does not replace or duplicate native LP-fee accounting and does not
require full-range liquidity.

The immutable liquidity manager validates the supplied PoolKey by PoolId
against the Diamond's normalized registry and mints each requested position to
the user-selected recipient. It has no basket-specific pool cache. Governance
may replace the manager only with one immutably bound to the same Diamond,
PoolManager, PositionManager, and Permit2. The Diamond does not grant either
manager a PositionManager operator approval.

General pools have a staged owner-only irreversible decommission path.
`beginGeneralPoolDecommission` stops swaps and the gauge. Operators then close
managed POL positions in explicit bounded transactions.
`finalizeGeneralPoolDecommission` requires zero active POL positions and moves
remaining hook claims and undeployed inventory into treasury accounting. It
does not touch user LP NFTs. The creator cannot decommission a pool. Accrued
creator credits and claims remain available after decommissioning.

## Borrow-to-Liquidity

`borrowAndProvideLiquidity` applies the ordinary selective draw authorization.
It uses net proceeds from that draw to pay for the basket mint and every
liquidity leg, then creates one user-owned PositionManager NFT per supplied
canonical pool.

The caller supplies one aligned entry per constituent with its
tick range, exact liquidity, per-currency maximums, and deadline. Every pool
must be active, unique, and associated with the basket
constituent. Any stale price, bad pool, cap, deadline, range, approval, or
principal requirement reverts the loan, mint, and every LP creation.

`borrowAndProvideLiquidity` accepts `lpRecipient`; that address
receives the external NFTs, unused net proceeds, and PositionManager refunds.
The manager's transaction-scoped inventory cannot enter basket backing, global staking,
managed POL, or another user's accounting. Externally delivered v4
NFTs remain independent of later loan repayment, extension, recovery, or
basket decommissioning.

## Statics Dollar

Statics Dollar is a collateralized system with:

- a fungible, permit-enabled senior ERC-20;
- ERC-1155 Risk Shares for volatile collateral series;
- optional pegged profiles that mint no Risk Shares; and
- a typed Diamond gateway over a separate Core Diamond.

The initial volatile profile uses configured WETH and a Chainlink-compatible
ETH/USD adapter with explicit staleness, range, and sequencer checks. Volatile
profiles issue equal nominal amounts of Statics Dollar and series Risk Shares.
Recombination burns matching claims and returns collateral when the health
state permits.

Expired volatile-series risk recovery is separately permissionless. It burns
the required senior and Risk Share claims, settles the expired recovery book,
and may issue successor pairs according to the selected recovery mode. Unlike
basket-loan recovery, this Dollar path includes a positive quoted keeper bounty
in the collateral paid to its caller; the managed periphery path forwards the
same caller amount. Minimum keeper output remains caller-bounded.

Pegged profiles are direct collateral wrappers. Minting pulls nominal
collateral plus a configured fee; redemption burns Statics Dollar and returns
proportional collateral less its configured fee. Pegged fees route entirely to
the global non-swap fee ledger.

### Health, profile, and series lifecycle

Dollar profile modes are `Inactive`, `Active`, `ReduceOnly`, and `Retired`.
Governance activates configured profiles, may move an active profile into
reduce-only runoff, and may permanently retire it only from `ReduceOnly`.
Retirement is irreversible. Volatile profiles additionally manage series
states `Active`, `RecoveryPending`, `Recoverable`, `Retired`, and `Closed`;
successor creation and old-series recovery never make the claims of two series
interchangeable.

Core evaluates every configured profile independently and reports global health
as `Healthy`, `Impaired`, `Recovering`, or `Unavailable`. A bad or unavailable
profile cannot be masked by surplus in another profile. Global collateral exits
remain latched after impairment and require 48 continuous healthy hours,
advanced by explicit checkpoints, before ordinary exits become available
again.

Pegged redemption has an additional global quarantine. Any unresolved downside
series transition, unavailable health, or impaired profile blocks every pegged
profile from becoming an alternate exit around the unhealthy collateral.
Resolving the old transition does not reopen pegged redemption immediately: a
checkpoint starts its own 48-hour continuous-health delay, and any renewed
failure resets that delay. `peggedRedemptionStatus` is the read surface;
`checkpointPeggedRedemption` advances the latch. No background process advances
either health machine.

### Typed gateway permits

`recombineToWETHWithPermit`, `recombineToETHWithPermit`,
`mintPeggedWithPermit`, and `redeemPeggedWithPermit` bind permit owner to
`msg.sender` and spender to `StaticsDiamond`. The permit tuple carries its
signed allowance value independently from the amount consumed by the action.
An integration may therefore authorize the exact quoted input or a reusable
allowance, including a maximum allowance; the gateway pulls only the action's
validated input. A permit authorizes allowance only and does not bind the
series, profile, receiver, minimum output, or other economic parameters.
Recombination and redemption perform their availability checks before
attempting permit, so a deferred exit does not consume the signature in that
transaction.

EIP-2612 submission is permissionless. The gateway therefore tolerates a failed
permit attempt and continues into the ordinary caller-funded allowance pull.
Prior submission of the same signature cannot brick the typed action; an
invalid, expired, or replayed signature still fails unless `msg.sender` already
granted sufficient allowance. This fallback cannot consume another owner's
allowance because every pull remains bound to `msg.sender`. Volatile
recombination additionally requires the caller's ERC-1155 Risk Share operator
approval. Non-permit entrypoints remain available for prior approvals and
contract wallets.

### Atomic pegged mint and ordinary recombination

A Risk Share holder may exit an active volatile series without first sourcing
Statics Dollar externally. Call
`quoteMintPeggedAndRecombine(peggedProfileId, volatileProfileId, seriesId,
riskAmount)`. An executable quote has `eligible == true` and `exitStatus ==
Available`; it identifies both collateral tokens and returns the exact temporary
Dollar amount, pegged principal and mint fee, total pegged input, volatile
output, and recombination fee.

Before allowance-backed execution:

1. approve `StaticsDiamond` for at least `totalPeggedCollateralIn` of the quoted
   pegged token;
2. call `setApprovalForAll(StaticsDiamond, true)` on Statics Dollar Risk Shares;
   and
3. call `mintPeggedAndRecombine` with a fresh maximum pegged input, minimum
   volatile output, and receiver.

No Statics Dollar approval is required. The gateway mints the exact Dollar
amount directly to the Diamond, pulls the caller's matching Risk Shares, and
burns both claims through ordinary Core recombination in the same transaction.
The caller never receives the temporary Dollar. Any mint, transfer, health,
series, slippage, output-measurement, or residual-custody failure reverts the
complete operation.

`mintPeggedAndRecombineWithPermit` replaces only the pegged-token approval and
requires that collateral token to implement EIP-2612. The signed allowance
must cover the quoted total pegged input but may be larger and reusable. As
with the other gateway permit paths, a failed permit attempt may fall back to
an existing sufficient caller allowance; the ERC-1155 operator approval is
still required.

The selected series must be `Active` and belong to `volatileProfileId`.
Recoverable and retired series are deliberately excluded: this typed route uses
ordinary recombination only and never enters managed or expired-risk recovery.
Both execution variants return `(status, peggedCollateralIn,
volatileCollateralOut)`. After validating the request's non-health-sensitive
shape, execution checkpoints global health before any pegged mint preview,
permit, or custody. A non-`Available` checkpoint emits
`PeggedMintAndRecombineDeferred` and returns its status with both amounts zero.
That non-reverting deferral preserves the impairment latch and full recovery
delay while consuming neither a permit nor user tokens. A matured recovery quote
reports `Available` because the next execution checkpoint will clear the latch
at the same boundary.

Available execution continues through the ordinary atomic lifecycle, and
`minimumVolatileCollateralOut` is enforced against the receiver's observed
token-balance increase. Index `PeggedMintAndRecombineDeferred` and
`PeggedMintedAndRecombined` for discovery, then reconcile balances and current
Core state.

### Dollar reward and insurance routing

For an active volatile series in an eligible profile mode, the configured
insurance portion routes to insurance and the complete remaining reward share
enters the global Statics non-swap fee ledger. Risk Share positions receive no
mint-fee, ordinary-recombination-fee, donation, or passive allocation. When a
non-retired series or profile mode is ineligible, the would-be global reward
share routes to insurance instead. Fees received after permanent retirement
enter the global non-swap ledger directly.

The current launcher initializes this active-series split to 70% global
non-swap rewards and 30% insurance. It separately initializes pairing
redemption to a 50-BPS fee with 80% of that fee assigned to consumed Risk
suppliers and 20% to insurance. Both configurations remain timelock-controlled
while the Diamonds are upgradeable.

Insurance top-ups accept non-retired profiles. Volatile top-ups remain in the
profile-level reserve while the profile is `Inactive`, `Active`, or
`ReduceOnly`; pegged top-ups immediately increase its proportional redemption
collateral. Unassigned volatile reserve is contingent transition capital: it is
excluded from present solvency backing and projected issuance until assigned by
a transition or retirement. Retirement first flushes pending periphery
insurance. It allocates reserve to the current live paired series only when that
series is the profile's sole senior generation; otherwise the non-claimant
reserve enters the global non-swap reward ledger. Fixed historical recovery
books never gain later reserve. An empty pegged profile routes its terminal
surplus globally. Retirement never depends on a claimant clearing reserve
first, and later top-ups are rejected.

Transition finalization freezes ordinary transfers of the predecessor's
freeze-capable `STATICS_DOLLAR_RISK_V1` ID while preserving Core mint and burn
for runoff and successor rollover. Deployment creates the Risk Shares token,
Core, and `StaticsDiamond` together as one coordinated stack. This does not
change the later one-shot binding of a separately deployed Genesis contract.

This coexistence does not merge Dollar collateral held by Core with Diamond
custody. Only fees explicitly transferred to the periphery enter shared
reservations.

### Risk Share positions and pairing liquidity

`createAndStakeRiskShares` and `stakeRiskShares` place Risk Shares into
immediately consumable pairing liquidity owned by a PositionNFT. There is no
pending tranche, reward gate, passive tier, or separate opt-in action.
`unstakeRiskShares` returns unconsumed effective principal at any time.

`PairingVaultFacet.redeem` and `redeemToETH` let a Statics Dollar holder
recombine against available supplied Risk Shares. The flow may fill partially,
uses the explicit managed Core path, and enforces caller-supplied minimum fill,
minimum collateral-per-Dollar rate, and deadline. The fixed senior allocation
goes to the redeemer. Consumed suppliers receive their complete junior
collateral residual plus 80% of the pairing fee; the remaining 20% tops up
insurance. A series-and-epoch index records only proceeds created by an actual
fill. New suppliers checkpoint at the current index and therefore cannot claim
already indexed proceeds without looping over PositionNFTs. Numerator carry
remains strictly below the current denominator and may cross a liquidity-cohort
change; exact terminal accounting assigns every still-uncrystallized raw-token
unit to the final stored leg settled for that closed epoch.

Anyone may fund a currently active series under an `Active` or `ReduceOnly`
volatile profile through one of three typed entrypoints:

- `fundRiskCollateralIncentives` pulls the series collateral token;
- `fundRiskDollarIncentives` pulls Statics Dollar; and
- `fundRiskStaticsIncentives` pulls the configured global staking token.

There is no arbitrary reward-token registry on this rail. Each entrypoint
derives its token from protocol configuration, measures the actual receipt, and
adds it to that series's isolated incentive reserve. Funding creates no passive
claim. On each pairing fill, the same suppliers whose Risk liquidity is
consumed receive the corresponding pro-rata fraction of all three reserves;
a complete fill drains the remaining rounding residue. `claimRiskProceeds`
returns collateral, Statics Dollar, and STATICS independently and aggregates
transfers safely if configured token roles coincide.

Every proceeds index records total funding and crystallized claims. When an
epoch closes, the final stored leg receives every raw-token unit not already
crystallized, so rounding residue cannot remain stranded in protocol custody.

Unused incentives do not become stranded historical rewards.
`finalizeRiskIncentives` is permissionless and idempotent after a series is
recoverable, closed, or otherwise eligible for finalization. If the profile
continues with a healthy active successor, the reserves roll into that series.
If the profile is permanently retired, they enter the ordinary global non-swap
fee ledger. `processSeriesTransition` performs the same finalization before its
aggregate migration; the standalone finalizer also supports a funded series
with no supplied Risk liquidity to migrate.

Series transitions are processed once at aggregate Diamond custody and settled
per position lazily. Successor Risk Shares corresponding to supplied
predecessor liquidity remain supplied, while recovery-created Dollar and
collateral credits remain claimable from the predecessor leg. A Dollar leg
cannot be closed while Risk liquidity, fill or incentive proceeds, or migration
value remains.

## Custody, Reservations, and Accounting Isolation

For each ERC-20 at `StaticsDiamond`:

```text
globalReserved(token)
  = dollarAccount(token)
  + feeAccount(token)
  + stakingAccount(token)
  + sum over all protocolPolAccount(poolId, token)
  + sum over all basketAccount(basketId, token)
  + sum over all basketHolderRewardAccount(basketId, token)

physical balance(token) >= globalReserved(token)
```

Each basket account covers that basket's vault backing, outstanding debt
accounting, and recovery state according to the module's equations. Moving a
reservation between accounts does not change the global total.

Every inbound transfer measures the Diamond's actual balance increase. Every
outbound transfer caps the Diamond's debit and, when the public function offers
a minimum, separately checks the receiver's observed increase. These rules
support some fee-on-transfer assets without claiming universal compatibility.

Other physical locations are intentionally outside the Diamond equation:

- `StaticsDollarCoreDiamond` holds Core collateral and insurance;
- `StaticsSwapFeeHook` holds PoolManager claims backing unsettled fee
  distributions, staker ownership, and POL inventory;
- `StaticsLiquidityManager` owns bound user and protocol PositionManager NFTs
  and may hold only transaction-scoped token inputs; and
- Uniswap v4 `PoolManager` holds pool liquidity under v4 accounting.

Direct donations are unreserved and do not inflate backing, fee claims, or
stake. Normal protocol operations, including unpaid self-backed loans, preserve
full physical reservation backing and define no socialized-loss waterfall.
Negative rebases, arbitrary burns, deceptive `balanceOf`, blocklists, external
custody failures, or compromised code or governance can nevertheless create a
black-swan physical deficit or halt baskets sharing a token.

A deficit is an invariant violation and security incident, not an expected
credit outcome. Custody checks fail closed where observed backing is
insufficient. Offchain monitoring can compare token balances with
`globalReservedByToken`; the guardian can pause exposure-increasing actions and
manually quarantine every affected basket that remains `Active`. Quarantine is
containment, not recapitalization or claim adjudication: only timelocked
governance can release it or enter `ExitOnly`, and no claimant class is intended
to absorb another class's loss during ordinary operation.

## Lifecycle, Pauses, and Recovery

Basket states are `Active`, `Quarantined`, and `ExitOnly`.

| Action | Active | Quarantined | ExitOnly |
| --- | --- | --- | --- |
| Mint, borrow, extend, flash | Subject to action pause | No | No |
| Redeem | Yes | Yes | Yes |
| Repay | Yes | Yes | Yes |
| Mature-loan recovery | Permissionless | Permissionless | Permissionless |
| Hook swap fee accrual | Until pool decommission | Until pool decommission | Until unwind decommissions pool |
| User-owned PositionManager liquidity | Ordinary Uniswap lifecycle | Ordinary Uniswap lifecycle | Ordinary Uniswap lifecycle |
| Managed-POL decrease, harvest, or close | Operator controlled | Operator controlled | Required before final unwind |
| Treasury fee distribution | Permissionless trigger | Permissionless trigger | Permissionless trigger |

The guardian may pause exposure-increasing action groups and quarantine an
active basket. Governance releases quarantine, unpauses, or enters the
`ExitOnly` state, which is terminal under the currently installed facets.
Redemption is not guardian-pausable.

No keeper runs automatically and no maintenance caller is guaranteed. Claims,
basket-loan recovery,
POL settlement and management, treasury distribution, and ExitOnly unwind can remain
pending indefinitely until someone submits a transaction. Basket-loan recovery
pays its caller 20% of the configured penalty backing; Dollar expired-risk
recovery includes its separate quoted keeper bounty. Claims,
POL settlement and management, treasury distribution, and ExitOnly unwind pay
no protocol bounty, so their liveness depends on users, governance, integrators,
or externally motivated keepers. Swap execution itself fixes reward ownership
and POL funding allocation atomically but never performs LP strategy.
Production operations must define monitoring, acceptable
delays, escalation ownership, and guardian/governance fallbacks for inactive
keepers and failed unwind attempts.

## Governance and Upgradeability

Restricted BasketTokens share an owner-governed distributor registry in the
Diamond. Ordinary transfers require an approved endpoint or an exact protocol
ticket; spender approval alone does not authorize the endpoints. PoolManager
settlement checks run before distributor approval. Phase 2 installs the registry
empty. The later Morpho configuration batch explicitly approves Morpho, replacing
per-token bindings and ingress tickets without adding special revocation guards.
Direct Morpho top-ups count toward Morpho health without increasing tracked
collateral or Statics stake. Only collateral above the tracked amount is untracked
surplus. Loss recognition compares the current balance with tracked collateral,
so replenishment before synchronization can offset a deficit and its reward
forfeiture. Existing authorized surplus recovery and empty-account closure
requirements remain unchanged.

Phase 1 uses one `StaticsTimelock` to own `StaticsDiamond`; later phases retain
that Diamond and add selectors through reviewed timelocked cuts. The fresh full
stack reference uses the same timelock ownership model for both Diamonds. The
four production phases are: arbitrary Statics-hooked pairs plus global STATICS
staking; baskets plus self-secured credit and related composition; Statics
Dollar; then Morpho. The already deployed standalone Genesis launch is outside
this selector sequence and is not modified by a phased-launch ceremony.

The timelock constructor
selects two minutes for Robinhood testnet and local development, while Robinhood
mainnet and other chains default to 24 hours. The configured multisig is
proposer and canceller, execution is open after delay, and the emergency
guardian is an additional canceller without proposal authority. The two roles
may share one Safe at the cost of independent veto separation.

The timelock currently controls Diamond cuts, economic configuration, lifecycle
release and decommissioning, hook fee configuration,
and treasury or guardian changes. Reward-asset selection is a PositionNFT owner
action and requires no governance admission or retirement.

Diamond cuts are the sole implementation upgrade mechanism. Facets share the
common OpenZeppelin persistent reentrancy slot under delegatecall. Both flash
modes add a separate transient guard domain and acquire the persistent slot
only for their transfer/accounting phases. Cuts automatically synchronize the
selector-derived IERC-165, DiamondCut, DiamondLoupe, and ownership interface
IDs; protocol-specific interface declarations remain governed metadata. Dollar
Core bootstrap finalization validates wiring, pins the periphery as the initial
managed recovery holder, and clears bootstrap authority. The Core owner may
explicitly add or revoke other managed recovery
holders; revocation returns the holder's expired positions to ordinary
permissionless recovery. Finalization does not make either Diamond immutable.

The intended release lifecycle is upgradeable development followed by an
independent contract and governance audit, reduction of retained powers,
transfer to final governance, and a final reviewed cut that removes Diamond-cut
authority from both Diamonds. Final qualification must prove that no retained
selector, initializer, ownership path, or storage mutation can recreate
implementation-upgrade authority. "Immutable" then means facet routing and
implementation code are fixed; any deliberately retained parameter or emergency
powers must be enumerated separately.

The hook, PoolManager, PositionManager, Permit2, and liquidity-manager bindings
are version-level dependencies. V1 does not implement live in-place replacement
of those immutable integrations. Before final immutability, an audited Diamond
upgrade may correct integration logic. Afterward, a critical dependency failure
is handled by guardian containment, terminal V1 `ExitOnly` wind-down and
liability settlement where executable, followed by a separately deployed and
governed V2. Users and external LPs are not force-migrated, and V1 assets or
liabilities do not silently move to V2.

Runtime code hashes in deployment manifests are offchain release evidence; the
Diamond does not enforce facet bytecode hashes during dispatch.

## Integration Surfaces

### Primary addresses

- `StaticsDiamond`: baskets, PositionNFT, global rewards, custody views,
  lending, flash loans, canonical liquidity, borrow-to-liquidity, and Dollar
  gateway;
- `StaticsDollarCoreDiamond`: advanced Dollar state and operations;
- `StaticsDollar` and `StaticsDollarRiskShares`;
- one BasketToken address per basket;
- immutable `StaticsSwapFeeHook`; and
- immutable `StaticsLiquidityManager`.

### Canonical interfaces

| Surface | Interface |
| --- | --- |
| Baskets | `IStaticsBasket` |
| Basket administration | `IStaticsBasketAdmin` |
| Wallet-held basket collateral | `IStaticsBasketToken` |
| Basket holder rewards | `IStaticsBasketHolderRewards` and `IStaticsBasketRewardLedger` |
| Global staking and rewards | `IStaticsGlobalRewards` |
| Full Genesis integration | `IStaticsGenesisIntegration` |
| Basket lending | `IStaticsLending` |
| Diamond-wide flash loans | `IStaticsFlashLoan`, `IStaticsFlashBorrower`, and `IStaticsFlashAssetBorrower` |
| PositionNFT | `IStaticsPosition` plus ERC-721 interfaces; onchain financial-account metadata with an internal logo-and-ID SVG and no mutable renderer |
| Genesis NFT and vault | `IStaticsGenesis` and `IStaticsGenesisVault` |
| Standalone Genesis market | `IStaticsV4Hook` and `IStaticsHookController` |
| Basket governance | `IStaticsGovernance` |
| Custody views | `IStaticsCustody` |
| Canonical liquidity | `IStaticsBasketLiquidity` |
| Borrow-to-liquidity | `IStaticsBorrowLiquidity` |
| Hook reads | `IStaticsSwapFeeHook` |
| Manager reads | `IStaticsLiquidityManager` |
| Dollar gateway | `IStaticsDollarGateway` |
| Dollar Risk liquidity | `IStaticsDollarRiskLiquidity` |
| Dollar Risk incentives | `IStaticsDollarRiskIncentives` |
| Dollar Risk Shares | `IStaticsDollarRiskShares` |
| Dollar series migration | `IStaticsDollarSeriesMigration` |
| Dollar Core | `IStaticsDollarCore` |
| Morpho integration | `IStaticsMorpho` |

Integrators should quote immediately before submission, provide explicit
maximum inputs and minimum outputs, scope approvals to the typed next action,
and reconcile indexed events against current views after reorgs.

`IStaticsBasketLaunchModule` is an internal composition boundary between the
basket facets (`BasketCreationFacet`, `BasketMintFacet`, `BasketRedemptionFacet`,
`BasketViewFacet`) and `BasketLiquidityFacet`. Its selectors reject every caller
except the Diamond itself and should not be exposed as user launch actions.

## Deployment Model

`script/DeployStatics.s.sol:DeployStatics` is the canonical full-stack
launcher. It deploys the timelock, Dollar oracle adapter, Core facets and
Diamond, Dollar tokens, the unified facets and `StaticsDiamond`, and the
immutable v4 hook and manager. A separate timelock ceremony installs the hook
and manager into the Diamond. Basket creation is valid only after that
installation because every basket must launch all of its canonical pools and
initial managed POL positions atomically.

Production inputs include:

- broadcaster authorization and RPC;
- multisig, guardian, and treasury;
- a verified deployed `STAKING_TOKEN` contract;
- basket creation fee;
- WETH, ETH/USD feed, sequencer feed, and oracle bounds;
- Dollar collateral ratio, price band, debt ceiling, and metadata URI; and
- the pinned chain manifest's PoolManager, PositionManager, Permit2, hook
  calibration, and runtime hashes.

The target chain must support Cancun/EIP-1153. The launcher selects
`deployments/robinhood-chain-4663.json` on Robinhood mainnet or
`deployments/robinhood-chain-testnet-46630.json` on testnet from
`block.chainid`, and rejects other chains. These files pin external dependency,
runtime-hash, and calibration evidence; neither is a Statics address manifest.
Mainnet fork tests read `ROBINHOOD_MAINNET`, while the dependency-only testnet fork reads
`ROBINHOOD_TESTNET_RPC_URL`. Checked-in chain-31337 broadcasts are local
rehearsal records. The standalone Genesis deployment is recorded in
`deployments/robinhood-mainnet-genesis.json`; no full-stack Robinhood mainnet
Statics address manifest is recorded.

### Recorded Robinhood Chain testnet deployment

The human-readable [`deployment.md`](deployment.md) summarizes the current
Robinhood Chain testnet integration beta. The machine-readable
[`deployments/robinhood-testnet-46630-statics.json`](deployments/robinhood-testnet-46630-statics.json)
is the canonical address, configuration, operation, source-verification, and
upgrade record. Mutable deployment facts are intentionally not duplicated in
this design document.

The testnet release uses explicit fixtures and test parameters and is not a
production qualification. Production must replace mock collateral and oracle
fixtures, choose a reviewed staking-token policy, verify the intended
governance delay and roles, select economic parameters, and qualify one exact
release revision.

## Security and Trust Assumptions

- Basket creation is owner-only while `creationFee()` is zero and exact-fee
  permissionless while it is positive. Neither state constitutes token
  certification.
- Shared custody increases the importance of exact reservations and hostile
  token analysis; a physical reservation deficit is a black-swan incident,
  contained through fail-closed checks and guardian quarantine rather than a
  routine socialized-loss waterfall.
- PositionNFT transfer moves all attached protocol rights and obligations.
- Dollar safety depends on configured oracle, sequencer, collateral, health,
  and governance parameters.
- Canonical liquidity inherits Uniswap v4, immutable-dependency,
  price-manipulation, inventory, and impermanent-loss risk.
- Protocol-owned position principal, refunds, and NFTs have fixed protocol
  recipients; strategy authority does not confer withdrawal authority.
- Flash callbacks expand atomic composition but not authority; receivers must
  defend their own pools, approvals, slippage, and minimum profit.
- Timelocked Diamond upgradeability can change protocol behavior after delay
  until final upgrade authority is deliberately removed.
- Permit signatures authorize caller allowances, not a complete economic
  intent. Their signed value may exceed the current action input and remain
  reusable; the gateway's tolerant fallback may use an already sufficient
  caller allowance.
- Permissionless Risk incentive funding is restricted to the series collateral,
  Statics Dollar, and configured staking token, but funders still bear series,
  profile, consumption, rollover, and retirement timing risk.
- The public testnet's mock USDG and oracles, faucet, and two-minute timelock
  are fixtures and must not be treated as production trust assumptions.
- Basket-loan recovery and Dollar expired-risk recovery have distinct
  caller-incentive formulas; other basket and liquidity maintenance has no
  guaranteed caller or protocol bounty.
- Repository tests and local analysis are not independent production assurance.

## Testing and Assurance

The test pyramid includes focused unit and harness proofs, live value-moving
integration flows, fuzz tests, stateful invariants, deployment rehearsals,
canonical Uniswap v4 tests, and a pinned Robinhood Chain fork shape.

The repository contains focused source coverage for custody, rewards, lending,
recovery, Dollar profiles, canonical and general pools, permits, deployment,
selector routing, and testnet fixtures. Test counts and pass totals are release
evidence rather than protocol design and are intentionally not frozen here.

Before production approval, execute and preserve the complete default and
security profiles, focused deployment proofs, local canonical-pool integration
flows, every required pinned Robinhood fork suite, SDK tests, and SDK build
against the exact release commit. Record the timestamp, environment, commands,
outcomes, skips, and commit in the release qualification artifact. A focused
test, skipped environment-gated fork, or successful public testnet transaction
does not substitute for that complete qualification.

## Implemented, Production Readiness, and Excluded

### Implemented

- fixed multi-asset BasketTokens and aggregate backing;
- shared PositionNFT and wallet-held basket collateral;
- position-selected global multi-asset indexes and treasury fees;
- wallet-owned self-backed vector lending and debt-proportional recovery;
- Diamond-wide basket-vector and dedicated single-asset flash loans;
- atomic creator-funded launch of every basket and canonical constituent pool;
- creator-configured static native-fee v4 pools with bilateral hook fees, a
  governed global rate plus PoolId overrides, and global allocation shares;
- custody-constrained, multi-position managed POL portfolios and incremental
  ExitOnly unwind;
- isolated wallet holder reward indexes, canonical LP NFT reward custody, and
  typed borrow-to-external liquidity;
- volatile and pegged Statics Dollar profiles with frontrun-tolerant exact or
  reusable typed permit allowances;
- consumption-only Dollar Risk liquidity with permissionless
  collateral/Statics Dollar/STATICS incentive reserves and deterministic
  successor or retirement handling;
- shared custody reservations, measured transfers, and guardian quarantine;
- timelocked EIP-2535 upgradeability; and
- SDK quote, calldata, permit, canonical-swap, faucet, and
  position-management helpers.

### Production readiness boundaries

- independent contract and governance review;
- final governance powers and the ceremony that removes Diamond-cut authority;
- production staking-token design, timelock verification, collateral profiles,
  and economic parameters;
- a revision-pinned release qualification artifact; and
- production deployment addresses and explorer verification.

### Intentionally excluded

- an asset registry or allowlist;
- ERC-4626 basket conversion;
- price-based basket accounting;
- cross-basket or cross-product collateralization;
- a routine socialized-loan-loss waterfall;
- fee-free or privileged flash receivers;
- a generic arbitrage/execution router;
- arbitrary manager withdrawal of protocol-owned liquidity;
- automatic background execution;
- live in-place V1 migration of immutable v4 dependencies after finality; and
- silent compatibility branches for nonconforming tokens.

## Appendix A: Formula Reference

Let `D = 10,000`, `Q = 1e18`, and `RAY = 1e27`.

### Static backing

```text
B_i(S) = ceil(bundle_i * S / Q)
mint base_i   = B_i(S + shares) - B_i(S)
redeem base_i = B_i(S) - B_i(S - shares)
```

### Flat action fee

For selected tier value `feeShares`:

```text
fee_i = ceil(bundle_i * feeShares / Q)
mint input_i = mint base_i + fee_i
redeem output_i = redeem base_i - fee_i
```

### Global non-swap fee

For reward asset `a`, when `eligibleWeight[a] > 0`:

```text
staker = floor(grossFee * 9,000 / D)
treasury = grossFee - staker
numerator[a] = staker * RAY + priorIndexRemainder[a]
indexDelta[a] = floor(numerator[a] / eligibleWeight[a])
indexRemainder[a] = numerator[a] mod eligibleWeight[a]
indexRay[a] += indexDelta[a]
indexedAmount[a] += staker
position accrual = floor(positionEligibleWeight * indexDelta / RAY)
```

Otherwise `staker = 0` and `treasury = grossFee`. Accruals carry their division
remainder while the denominator is unchanged. Before an eligibility or weight
change, whole raw-token value in that carry is removed from indexed liability
and routed to treasury; the remaining numerator residue is cleared so a new
cohort cannot inherit it. If eligible weight later reaches zero, indexed whole-token value that never
crystallized to positions is also routed to treasury. Pending selection stake is
excluded. When its hourly bucket matures, the bucket's then-current index becomes
its activation checkpoint, and that stake accrues only from later index growth.

### Basket holder rewards

For basket `k`, reward asset `a`, and a funded holder allocation:

```text
basketNumerator[k][a]
    = holderAmount * RAY + priorBasketIndexRemainder[k][a]
basketIndexDelta[k][a]
    = floor(basketNumerator[k][a] / totalEligibleShares[k])
basketIndexRemainder[k][a]
    = basketNumerator[k][a] mod totalEligibleShares[k]
basketIndexRay[k][a] += basketIndexDelta[k][a]
wallet accrual
    = floor((walletEligibleShares[k] * indexGrowth + walletFraction) / RAY)
```

`indexGrowth` starts at the wallet's last checkpoint, or the activation index
for a newly matured balance. Fractional accrual carries within the current
eligible-supply period. Changes to eligible supply flush the index's numerator
remainder and assign its whole-token value to treasury. When eligible supply
falls to zero, the ledger also assigns the remaining uncredited whole-token
value to treasury and preserves wallets' settled credits. A loan lock leaves
the wallet's eligible weight unchanged. The index excludes pending balances.

### Borrow, extension, and recovery

Let `Q` be 1e18 BasketToken atoms, `D` be 10,000 basis points, and
`bundle_i` be the raw amount of constituent `i` represented by one whole
BasketToken. Use the full original bundle to calculate the increment.

```text
creditIncrement = Q / gcd(Q, bundle_1, ..., bundle_n)
unitsPerIncrement_i = bundle_i * creditIncrement / Q
loanCost_i(p) = p + ceil(p * recoveryPenaltyBps / D)
loanRequirement_i(p) = max(loanCost_i(p), ceil(p * D / ltvBps))
walletRequirement_i = sum of loanRequirement_i(p) across live loans
walletLock = creditIncrement * max over healthy i of
    ceil(max(walletRequirement_i - releasedEntitlement_i, 0) / unitsPerIncrement_i)
```

A zero LTV disables draws. A selected asset's origination fee is the increase
in the rounded fee computed on that ID's cumulative gross draws. Payments
reduce outstanding principal while preserving the origination rounding
remainder. Extension charges `ceil(principal_i * extensionFeeBps / D)` on
each outstanding leg.

After maturity and grace, calculate the additional burn from the selected
loan's healthy obligations. Other loans' requirements remain in the wallet
book.

```text
burnIncrements = max over healthy i of
    ceil(max(loanCost_i(principal_i) - releasedEntitlement_i, 0) / unitsPerIncrement_i)
burnShares = creditIncrement * burnIncrements
nextEntitlement_i = releasedEntitlement_i + burnIncrements * unitsPerIncrement_i
    - loanCost_i(principal_i)
callerAmount_i = floor((loanCost_i(principal_i) - principal_i) * 2,000 / D)
```

Free backing is the positive difference between released entitlement and the
remaining wallet requirement. Recovery cash held for a wallet is the positive
difference between its entitlement and its active principal. These balances
are reconciled per wallet and asset before aggregation.

### Flash loan

```text
basket principal_i = floor(bundle_i * flashShares / Q)
basket fee_i = ceil(basket principal_i * basket flashFeeBps / D)
single-asset fee = ceil(asset amount * singleAssetFlashFeeBps / D)
requested repayment = principal + quoted fee
success requires ending Diamond balance >= starting Diamond balance + quoted fee
```

### Dollar Risk liquidity and incentives

For a pairing fill `F` against effective Risk liquidity `A` immediately before
the fill:

```text
fixedSeniorWad = floor(F * seniorCollateralPerUnitWad / WAD)
fixedSenior = fromWad(collateralDecimals, fixedSeniorWad)
redeemer = floor(fixedSenior * (D - redemptionFeeBps) / D)
pairingFee = fixedSenior - redeemer
insurance = floor(
    pairingFee * (D - redemptionSupplierShareBps) / D
)
risk-supplier collateral = grossCollateral - redeemer - insurance
```

The supplier amount contains the complete junior residual plus the supplier
share of the pairing fee. It is indexed over the pre-fill stored units in that
series epoch.

For each isolated incentive reserve `R` in collateral, Statics Dollar, or
STATICS:

```text
released = R                              if F == A
released = floor(R * F / A)               otherwise
remaining reserve = R - released
```

The full-fill branch drains rounding residue. Released incentives use the same
pre-fill stored-unit denominator as pairing proceeds, so only liquidity exposed
to that consumption receives them. Supplying Risk Shares without a fill creates
no passive reward.

### Bilateral hook fees

For a realized exact-input leg `x`, an exact-output amount `y`, and its
configured rate `f`:

```text
exact-input charged = ceil(x * f / D) for a nonzero charge
exact-output charged = ceil(y * f / (D - f)) for a nonzero charge
POL = floor(charged * polShareBps / D)
basket holder = floor(charged * basketStakerShareBps / D)
Statics staker = floor(charged * staticsStakerShareBps / D)
creator = floor(charged * 500 / D)
treasury = charged - POL - basket holder - Statics staker - creator
```

At launch, the global default input and output rates are each 5 BPS. Basket pools split
1,500/3,000/3,000/500/2,000 across POL, basket holders, Statics stakers,
creator, and treasury. General pools split 4,000/3,500/500/2,000 across POL,
Statics stakers, creator, and treasury. If the basket has no eligible wallet
supply, its share redirects to active POL with positive effective funding or
to treasury. An unavailable Statics-staker allocation redirects to
treasury. Exact-output settlement requires the specified leg to fill completely
and gross-ups the requested net amount rather than charging on top of it.

For an active pool override `(f_in, f_out)` and allocation profile
`(p, b, s, c, t)`:

```text
f_in + f_out <= 200
p + b + s + c + t = D
```

The same equations apply using the PoolId-local rate selected for the realized
leg and the pool-kind allocation profile. Treasury still receives all rounding
remainder. Clearing the rate override restores the latest global rates.

## Appendix B: Correctness Properties

1. `StaticsDiamond` remains the single basket, PositionNFT, and Dollar gateway address.
2. Each BasketToken has one immutable constituent vector and static bundle.
3. Required basket backing is derived from aggregate supply.
4. Only the basket vault contributes to BasketToken redemption backing.
5. One basket cannot debit another basket's local reservation.
6. Every successful checked custody operation enforces that global reservations do not exceed the Diamond's observed physical token balance.
7. Global reservations include each basket's separate backing and holder reward reservations alongside the other custody accounts.
8. Inbound accounting credits measured receipts, not requested amounts.
9. Outbound accounting never exceeds its named reservation and authorized debit.
10. Flat fee tiers select the greatest qualifying threshold; later duplicates win.
11. Primary mint and redemption fees conserve across the originating basket's holder reward book and treasury. Basket credit fees conserve across the originating basket's holder reward book, the global STATICS reward book, and treasury. Quoted flash fees use the global non-swap ledger.
12. Non-swap fees conserve across global staker and treasury books.
13. No staker liability is created unless that asset has nonzero matured eligible stake.
14. Reward opt-in and top-ups wait until an hourly boundary at least 24 hours later.
15. Every matured bucket records its activation index and cannot receive historical accrual.
16. Undeployed global stake has no withdrawal cooldown and pending stake is removed before eligible stake; every positive stake ingress starts or extends the PositionNFT gauge-allocation deadline without interrupting active allocations or locking unallocated principal, and Morpho-deployed stake must first be recalled.
17. Treasury distribution has a fixed configured recipient even though triggering is permissionless.
18. Locked BasketTokens remain in the borrower's wallet. The same lock covers the largest constituent requirement across all of that wallet's loans.
19. Every loan retains an independent principal vector and maturity.
20. Partial and full repayment recompute the wallet's required lock while preserving other loans.
21. Extension advances only the selected loan's maturity and charges fees on its outstanding principal.
22. Flash disbursement is exact and bounded by the Diamond's starting physical ERC-20 balance.
23. A flash callback may enter ordinary actions when physical liquidity permits but cannot nest either flash mode.
24. Flash principal never changes basket vault or custody reservation accounting.
25. Successful flash settlement restores the starting physical balance and reserves only the exact quoted fee for non-swap routing.
26. Failed callbacks or repayment checks leave no partial protocol or pool state.
27. Canonical pools use the installed hook and creator-selected valid static native LP fee and tick spacing.
28. Basket creation registers, initializes, and seeds one initial managed POL position in exactly one canonical pool per constituent or reverts without creating the basket.
29. Canonical pools are immediately swappable and available to typed liquidity paths after atomic creation and seeding.
30. Hook input and output fees apply without caller or flash-receiver exemption.
31. Every swap-fee leg conserves across POL, basket holders, global Statics stakers, creator, and treasury routing.
32. POL principal can move only among PoolId-bound custody and bound protocol positions; the operator cannot choose a recipient.
33. Every active POL PositionManager NFT has a typed protocol binding and cannot use orphan recovery.
34. ExitOnly unwind cannot decrease, burn, or seize user-owned PositionManager NFTs.
35. Borrow-to-liquidity inventory cannot enter managed-POL or global-staking books.
36. Pegged profile fees route through the global non-swap ledger.
37. Volatile Dollar insurance and reward routing remain profile- and series-state aware.
38. Dollar Core collateral remains outside Diamond custody reservations.
39. PositionNFT transfer moves control of attached protocol legs. Basket balances, holder claims, loan tranches, and user-owned v4 NFTs retain their existing owners.
40. Diamond cuts synchronize selector-derived standard ERC-165 declarations; protocol-specific interface IDs remain governed metadata.
41. User-owned liquidity earns the configured native v4 LP fee through ordinary PositionManager accounting.
42. Native fees earned by managed POL positions route only to treasury and are never compounded automatically.
43. Exact-output hook fees gross up the requested net amount and reject an incomplete specified-leg fill.
44. The liquidity manager mints user-owned and protocol-owned positions; protocol actions use fixed Diamond recipients and typed bindings.
45. Mature-loan recovery applies released backing and burns any additional increments required for that loan. Other loans keep their terms, unused healthy backing remains with the borrower, and the caller receives 20% of each actual penalty, rounded down.
46. A failed gateway permit never substitutes another owner: the typed action still pulls only from `msg.sender` under ordinary allowance rules, while a successful permit may deliberately preserve allowance above the current action input.
47. PoolId-local canonical fee overrides change future input/output rates and preserve the 200-BPS combined-rate cap. The hook routes an unavailable basket-holder share to active POL with positive effective funding or to treasury, and an unavailable Statics-staker share to treasury.
48. Guardian quarantine contains an active basket but neither releases quarantine nor adjudicates a black-swan physical deficit.
49. Core bootstrap finalization clears bootstrap authority but does not remove Diamond-cut authority.
50. Final V1 immutability requires explicit removal of implementation-upgrade authority; later dependency replacement uses terminal V1 wind-down and a separate V2 rather than live migration.
51. Borrow-to-liquidity sends each PositionManager NFT, unused principal, and refunds to the selected non-Diamond recipient.
52. Dollar expired-risk recovery includes its quoted keeper bounty; basket-loan recovery pays its own fixed 20% share of configured penalty backing.
53. Borrow-to-liquidity supports valid aligned ranges without requiring a full-range position.
54. Newly received BasketTokens enter the wallet's weighted pending balance and mature at its rounded hourly boundary. Transfers and burns consume pending shares first and preserve accrued claims.
55. Basket holder reward assets are bounded to the BasketToken plus its constituents. Only eligible wallet shares contribute to the index, including eligible shares locked by credit.
56. Public-swap STATICS-staker ownership is crystallized against eligible weight when the fee is generated; later claim settlement changes funding time, not ownership.
56. User-owned LP NFTs are not PositionNFT legs and do not block PositionNFT closure.
57. Supplied Dollar Risk Shares are immediately consumable; unconsumed effective principal remains withdrawable, no passive reward exists, and only pairing consumption releases junior, fee, and funded-incentive proceeds.
58. Pegged redemption cannot bypass a pending downside transition or impaired profile and reopens only after the dedicated 48-hour continuous-health delay is checkpointed.
59. Owner-created genesis baskets and public exact-fee baskets use the same creator-funded atomic launch path.
60. Basket launch helpers accept calls only from the Diamond itself; every user or owner launch enters through `createBasket`.
61. Dollar Risk incentives accept only the series collateral, Statics Dollar, or configured staking token and reserve measured receipts within the funded series.
62. Partial Risk-liquidity consumption releases each funded reserve pro rata against pre-fill effective liquidity, while a complete fill drains its rounding remainder.
63. Genesis SVG metadata is fully onchain and keeps redemption backing separate from activation-tier presentation.
64. PositionNFT metadata is fully onchain, includes a stable logo-and-ID SVG assembled internally without a mutable renderer, and contains no live financial or achievement claims.
65. Unused Risk incentives roll into an eligible active successor series or enter global non-swap rewards after permanent profile retirement.
66. The public chain-46630 faucet, mock USDG and oracles, and two-minute timelock are testnet fixtures rather than production defaults.
67. Native PoolManager donations to protocol pools always revert; POL inventory enters only through protocol seeding and swap-fee allocation, while native fees earned by POL route to treasury.

## Appendix C: Terminology

| Term | Meaning |
| --- | --- |
| **BasketToken** | ERC-20 claim on one basket's fixed constituent bundle, with distributor and protocol settlement rules for transfers |
| **Bundle amount** | Constituent quantity represented by 1e18 BasketToken shares |
| **Basket collateral** | BasketTokens locked in a wallet against its aggregate per-constituent requirements |
| **Basket holder reward** | Basket-and-asset claim indexed over eligible wallet balances, including locked shares |
| **Global staking token** | Deployment-configured ERC-20 providing position stake weight; each reward asset's denominator includes only positions opted into that asset |
| **Reward book** | Per-asset 1e27 index state for eligible global stake or eligible wallet-held BasketTokens |
| **Risk liquidity** | Series Risk Shares supplied to a PositionNFT for immediate proportional consumption by pairing exits |
| **Risk incentive reserve** | Permissionlessly funded series-isolated collateral, Statics Dollar, or STATICS released only as Risk liquidity is consumed |
| **Fee account** | Diamond reservation holding global staker claims and treasury accruals |
| **Staking account** | Diamond reservation holding the configured staking token |
| **Permanent liquidity (POL)** | Hook-owned full-range protocol-pool liquidity seeded at pool creation and expanded from swap-fee allocations |
| **Canonical pool** | BasketToken/constituent v4 pool atomically registered, initialized, seeded, and made usable during basket creation |
| **Bilateral hook fee** | Separate fee applied to realized input and output swap legs |
| **PositionNFT** | Shared ERC-721 that owns Statics staking, gauge allocations, Dollar legs, and tracked Morpho positions |
| **ExitOnly** | Basket state that is terminal under installed facets, blocking new exposure while preserving exits and risk reduction |
| **Flash fee** | Exact quoted repayment above principal; basket-specific for basket vectors and protocol-wide for single-asset loans |
| **Quarantine** | Guardian containment state blocking new basket exposure while preserving installed-facet exits and risk reduction |
| **Final V1 immutability** | Deliberate removal of Diamond implementation-upgrade authority after final governance review; retained parameter powers remain separately enumerated |
| **Terminal treasury fee** | Global fee-account amount distributable only to the configured treasury |
