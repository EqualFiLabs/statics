# Statics integration guide

## Address model

Most applications need:

- the Doppler-created STATICS token, `StaticsGenesis`, and
  `StaticsGenesisVault` for the standalone token/NFT conversion lifecycle;
- `StaticsFeeReceiver`, `GenesisActivationRegistry`, and
  `GenesisLaunchDistributor` for permanent launch-fee ingress, activation, and
  temporary Genesis rewards;
- `IStaticsGenesisIntegration` at `StaticsDiamond` only after its later-phase
  selectors are installed for permanent Genesis rewards, Position linkage, and
  recovery;
- `StaticsDiamond` as the Phase 1 PositionNFT, global-reward, general-pool, and
  protocol-revenue address, with basket and Dollar surfaces added later;
- `StaticsDollarCoreDiamond` for Phase 3 Dollar state and direct operations;
- the Phase 3 `StaticsDollar` and `StaticsDollarRiskShares` tokens;
- WETH and the configured Dollar oracle;
- the configured global staking token;
- one `StaticsBasketToken` address per discovered basket after Phase 2; and
- the installed `StaticsSwapFeeHook` for Phase 1 general pools, plus
  the installed Phase 1 `StaticsLiquidityManager` for managed public-pool
  PositionNFT range-gauge positions.

Do not configure a separate user router, periphery, or PositionNFT address.

## Canonical ABIs

Use compiled ABIs from these sources:

| Surface | Canonical source | Main use |
| --- | --- | --- |
| Genesis NFT | `src/interfaces/IStaticsGenesis.sol`, `IERC5192.sol`, and `ICreatorToken.sol` | Ownership, metadata, link locks, optional transfer validation, future protocol binding, and transfer-tier reset callback |
| Genesis vault | `src/interfaces/IStaticsGenesisVault.sol` | Quote epoch/reserve pricing, buy, redeem, donate native reserve, inspect inventory, and verify dual backing |
| Genesis activation | `src/interfaces/IGenesisActivationRegistry.sol` | Permanent tiers, treasury-paid activation costs, multipliers, transfer reset, and consumer handoff |
| Genesis launch fees | `src/interfaces/IStaticsFeeReceiver.sol` and `IGenesisLaunchDistributor.sol` | Authenticated Doppler harvests, permanent WETH reserve funding, reward indexes, claims, and distributor handoff |
| Full Genesis integration | `src/interfaces/IStaticsGenesisIntegration.sol` | Register, link/unlink, inspect direct and Position weights, claim permanent rewards, and inspect recovery readiness |
| Static baskets | `src/interfaces/IStaticsBasket.sol` | Create, quote, mint, redeem, and discover |
| Basket shares | `src/interfaces/IStaticsBasketToken.sol` | Inspect credit locks, spendable balances, and the basket's reward ledger |
| Basket holder rewards | `src/interfaces/IStaticsBasketHolderRewards.sol` and `IStaticsBasketRewardLedger.sol` | Inspect eligibility, fund and claim rewards, and read custody reserves |
| Global rewards | `src/interfaces/IStaticsGlobalRewards.sol` | Stake, select reward assets, claim, distribute treasury fees, and inspect asset books |
| Basket lending | `src/interfaces/IStaticsLending.sol` | Quote draws and recovery, inspect loans and wallet credit, and settle credit |
| Canonical liquidity | `src/interfaces/IStaticsBasketLiquidity.sol` | Pool lifecycle, fee configuration, and ExitOnly unwind |
| Public hook fees | `src/interfaces/IStaticsSwapFeeHook.sol` for General pools and `src/interfaces/IStaticsBasketHook.sol` for Basket pending fees and settlement | Inspect claim-backed fee inventory and decode the correct pool-class distribution |
| Public range gauges | `src/interfaces/IStaticsRangeGauge.sol` | Configure direct-slot allocator shares, fund continuous LP and allocator streams with funder-side share protection, inspect reserved protocol slot 0 and lifetime index-capacity usage, manage PositionNFT-owned v4 range positions, claim or forfeit LP rewards, exit principal, and inspect position state |
| Protocol gauge incentives | `src/interfaces/IStaticsGaugeIncentives.sol` | Fund and activate the STATICS reserve schedule, set persistent PositionNFT PoolId allocations, checkpoint bounded weekly reserve rollover and continuous pool routing, configure the allocation cooldown, claim or explicitly forfeit creator-funded allocator rewards, and inspect reserve, allocation, pool-weight, and index state |
| Canonical market tape | `src/interfaces/IStaticsMarketTape.sol` | Read gapless external and internal volume, Statics fees, swap counts, tick cumulative, current native LP fee rate, and the canonical sequence |
| Market observations | `src/interfaces/IStaticsMarketObservations.sol` | Configure bounded observation cadence and capacity, read retained snapshots, query snapshots at or before lookback timestamps, and inspect failed best-effort writes |
| Borrow-to-liquidity | `src/interfaces/IStaticsBorrowLiquidity.sol` | Atomic wallet borrow, mint, and delivery of v4 positions to the chosen recipient |
| Flash loans | `src/interfaces/IStaticsFlashLoan.sol` | Quote and execute basket-vector or single-asset flash loans |
| Flash receiver | `src/interfaces/IStaticsFlashBorrower.sol` | Required callback interface and return hash |
| PositionNFT | `src/interfaces/IStaticsPosition.sol` plus OpenZeppelin `IERC721` | Create, transfer, approve, inspect metadata, and close positions |
| Basket and emergency lifecycle | `src/interfaces/IStaticsGovernance.sol` | Read action pauses, basket status, global swap stops, and PoolId quarantine; governance lifecycle operations |
| Custody | `src/interfaces/IStaticsCustody.sol` | Inspect global and account reservation coverage |
| Dollar gateway | `src/dollar/interfaces/IStaticsDollarGateway.sol` | ETH/WETH series operations and pegged wrappers |
| Dollar Risk liquidity | `src/dollar/interfaces/IStaticsDollarRiskLiquidity.sol` | Stake consumable Risk Shares, inspect liquidity, withdraw unconsumed shares, and claim fill proceeds |
| Dollar Risk Shares | `src/dollar/interfaces/IStaticsDollarRiskShares.sol` | ERC-1155 balances, approvals, transfer-freeze state, and Core-only mint, burn, and freeze calls |
| Dollar series migration | `src/dollar/interfaces/IStaticsDollarSeriesMigration.sol` | Aggregate transition processing, PositionNFT settlement, and migration state |
| Dollar Core | `src/dollar/core/interfaces/IStaticsDollarCore.sol` | Direct issuance, recombination, health, and recovery |
| Statics Dollar | `src/dollar/interfaces/IStaticsDollar.sol` | ERC-20 transfers, allowances, and EIP-2612 permit |
| Morpho integration | `src/interfaces/IStaticsMorpho.sol` | Market configuration, staked-STATICS collateral, borrowing, repayment, synchronization, and account recovery |

All 5,555 Genesis NFTs exist from deployment. Integrators call
`quoteGenesisPurchase()` immediately before acquiring a selected vault-owned
token, approve the returned 180,000-STATICS price, and send at least the
returned `requiredNative` with payable `buyGenesis(tokenId, receiver)`. During
the immutable Genesis Epoch `requiredNative` is the native acquisition fee and
the reserve buy-in is waived. After the epoch `requiredNative` is the reserve
buy-in `ceil(reserveETH / 5,554)` plus that fee. The fee always enters the
reserve, and the post-epoch buy-in joins it. The native `value` is a maximum:
any excess is refunded on-chain, and insufficient native reverts atomically.
`quoteGenesisRedemption()` reports the fixed 180,000-STATICS payout and, after
the epoch, the additional `floor(reserveETH / 5,555)` native reserve payout;
`redeemGenesis(tokenId, receiver)` returns both. `donate()` permissionlessly and
irreversibly capitalizes the reserve. A redeemed token becomes ordinary vault inventory
and may be purchased again.

Native acquisition fees are not withdrawable revenue. Each fee increases
accounted `reserveETH` in both epoch states; after the Genesis Epoch, each reserve
buy-in does too. Integrators must use `reserveETH`, not the vault's raw native
balance, for reserve NAV because forced or accidental ETH does not enter protocol
accounting. No governance, treasury, or recipient claim function can withdraw the
accounted reserve.

`getTransferValidator() == address(0)` means ordinary unrestricted ERC-721
transfers. If governance later configures a validator, marketplaces must satisfy
that policy; the vault has no bypass. After the full protocol is bound,
`locked(tokenId)` reflects its Genesis-to-Position registry. A locked Genesis
must be unlinked before either an ordinary transfer or vault redemption.
The collection uses two ERC-2309 consecutive construction batches: IDs 1..5,000
begin in the Genesis Vault, while treasury-reserve IDs 5,001..5,555 begin in the
immutable treasury vesting contract. It therefore does not emit 5,555
individual initial `Unlocked` events; integrators should read
`locked(tokenId)`. The treasury IDs release in ascending order under the same
60-day linear schedule as the treasury STATICS principal. Later link-state
changes emit the standard ERC-5192 `Locked` or `Unlocked` event.

Pairing-vault and advanced Dollar position functions are exposed by the live
facet ABIs under `src/dollar/periphery/facets`. The TypeScript package in
`sdk/` provides common quote helpers and calldata builders. Onchain quotes
remain authoritative.

The staged Phase 1 deployment installs parallel public and permissioned
Statics-hooked pools, their separate fee paths, PositionNFT, and global STATICS
staking/reward opt-ins. Public pools retain bilateral hook fees and POL.
Permissioned pools use a separate hook address, exact-input trusted router,
non-transferable LP positions, creator-selected controller and native v4 fee,
and one PoolId-local output venue fee with no POL. Phase 2 adds baskets, credit,
flash composition, and basket liquidity; Phase 3 adds Dollar; Phase 4 adds
Morpho. The Basket hook queries currency reward eligibility directly, without
loading full pool or basket views. The cumulative selector counts are 229, 361,
419, and 446. The combined Phase 2 conversion cut installs 371 selectors across
54 facets.
Integrators can discover ERC-165 interfaces and individual selector routes on
the live Diamond.

Phase 2 also installs `setBasketDistributor(uint256,address,bool)` and
`isBasketDistributor(uint256,address)`, with the `BasketDistributorSet` event. The Diamond
owner approves endpoints separately for each basket. Either endpoint must be
approved for the token’s basket unless an exact protocol ticket authorizes the transfer. ERC-20
allowances remain independent and PoolManager settlement restrictions take
precedence. Approval of a caller alone does not approve the transfer endpoints.
The basket-admin ERC-165 interface includes the distributor selectors.

For an existing General pool, read `protocolPool(poolId).key.hooks`. The Phase 2
upgrade leaves V1 pools on `StaticsSwapFeeHook` and selects
`StaticsSwapFeeHookV2` for new General pools. The hook returned by
`liquidityIntegration()` is the current creation default. Basket pools use
the separate `StaticsBasketHook` returned by `basketHookConfiguration()`.

Cache markets by PoolId or the complete PoolKey. Two pools can share a pair,
LP fee and tick spacing across different hook generations. Requote any
unsubmitted General pool creation after the cut. Its hook, PoolId and
authorization digest change, so relayers need a new creator signature.

The later Morpho configuration registers staked-STATICS markets.
Users may call Morpho's `supplyCollateral` with the Statics position's Morpho
account as `onBehalf`. These top-ups improve Morpho health without increasing
tracked collateral or Statics stake. Only collateral above the tracked amount is
untracked surplus. Synchronization measures the current net deficit; replenishment
before synchronization can offset a loss and its reward forfeiture. Use
`withdrawUntrackedMorphoCollateral` for authorized surplus withdrawals, subject
to Morpho health checks. An account must be empty before position closure, so
third-party donations to historical markets can require surplus recovery first.
Direct top-ups are not plain token transfers to Morpho.

PositionNFT financial views are intentionally public so a prospective buyer can
value the live account immediately before transfer. `IStaticsPositionMarket`
provides bounded reward-asset discovery, allocator-pool discovery, and native LP
fee previews; the existing Global Rewards and Range Gauge ABIs expose the
corresponding detailed state. ERC-2981 royalty information is marketplace
signaling only and is not enforced by `transferFrom` or `safeTransferFrom`.

Read effective public hook fee configuration through the Diamond's protocol
pool views. Use the deployed pool's hook address to inspect claim-backed pending
fee inventory. `IStaticsSwapFeeHook` covers both General generations and
`IStaticsBasketHook` describes the Basket-specific pending and settlement results.
The Basket `pendingFeeDistribution` returns one tuple with five fields. In
order, they are `basketStaker`, `staticsStaker`, `creator`, `treasury`, and
`holderTreasuryFallback`. Basket `settleFeeDistribution` returns the first four
fields as a tuple followed by a separate `holderTreasuryFallback` result. In
both reads, the fallback is already included in `treasury` and excluded from
the maintenance tip base. The General pending and settlement methods each return
only the four-field tuple. The ABI keeps the `basketStaker` label for the Basket
wallet-holder share.

Ordinary user LP positions remain available through Uniswap v4 periphery. Phase 1 additionally installs a
Statics liquidity manager for opt-in PositionNFT range-gauge positions; the
manager immutably binds the Diamond, canonical PoolManager, PositionManager,
and Permit2. Managed POL uses ordinary PositionManager NFTs held by the same
manager and typed as protocol-owned so orphan recovery cannot move them.

Both hook paths send a compact permanent swap envelope to the Diamond. Canonical market counters are
gapless and swap-critical. Historical observation commits are bounded, best-effort, and replaceable;
their failures do not revert trading and are visible through failure counters and canonical sequence
comparison. Permissioned fee normalization is recorded separately from external venue volume, with
both records using the final post-normalization tick for the atomic venue operation. The tape exposes
the current native LP fee rate in pips, not an exact cumulative native LP fee amount; Uniswap position
accounting remains authoritative for native fee revenue.

`IStaticsPermissionedPools` exposes permissioned pool creation quotes,
creator-authorized economics and controller replacement, and PoolId-local
views. Controller replacement requires the creator's exact authorization and
timelock execution, installs only a compatible controller that already reports
the pool halted, and preserves the PoolId and current liquidity. A trusted periphery
reports the real user through `IMsgSender`; direct or untrusted wrappers are
rejected. External permissioned swaps are exact-input only. The default general
allocation is 80% creator, 10% treasury, and 10% global STATICS stakers. If the
output is reward-restricted, only the staker share may be normalized through
the paired currency. If both currencies are restricted, no conversion or
reward liability is created: 80% remains creator revenue and 20% accrues to
treasury. Creator revenue is claimed by PoolId and currency.

Permissioned asset admission must treat ERC-20 behavior as part of the venue
support agreement. PoolManager, the permissioned hook, router, position
manager, and claims companion must be permitted counterparties wherever the
asset enforces transfer policy. Guaranteed operation requires exact debits and
credits with stable `balanceOf` behavior; fee-on-transfer, negative-rebasing,
externally burning, deceptive, or callback-gas-hostile assets are not supported
as exact-settlement assets. An issuer freeze can still block operations for
that asset, including owner withdrawal, and a Statics controller cannot
override the issuer contract. Operators should halt or replace a controller
before decommissioning its pool, and replaced public liquidity managers must
remain deployed until every position recorded against them has exited.

The standalone STATICS/WETH market is the Doppler pool recorded by the launch
manifest. Applications should use Doppler/Uniswap v4 quoting and routing for
swaps. Registered Genesis rewards are indexed only after the permanent receiver
collects its authenticated 95% beneficiary share from the standard Doppler
initializer; raw receiver balances are not protocol revenue.

After `genesisIntegrationReady()` becomes true, an actual Genesis owner may
call `registerGenesis(genesisId)` once for the permanent reward interval.
Registration does not require Position linkage and follows the token across
later transfers. On an owner-changing transfer, already attributed rewards
settle to `genesisOwnerClaimable(previousOwner, asset)`, activation resets to
Tier 0, and future direct weight follows the new owner. Use
`claimGenesisRewards` for rewards still attached to a held token and
`claimGenesisOwnerRewards` for crystallized prior-owner credits.
`claimAllGenesisRewards` accepts the caller's currently owned Genesis IDs and
claims both categories across STATICS and WETH in one transaction. It may be
called with an empty ID list to claim only prior-owner credits. Every claim
path lazily harvests before settlement while its distributor is active.

`linkGenesis(positionId, genesisId)` requires the same actual owner for both
NFTs; approvals do not authorize linking or unlinking. While linked,
`locked()` is true for both NFTs and owner-changing transfer is prohibited.
The activation multiplier applies only to global STATICS reward weight. It
does not change raw stake, withdrawable principal, collateral, external LP fees, or
direct Genesis rewards. Recovery clears the link and boost but preserves the
PositionNFT, raw stake, pending maturity, claims, and unrelated legs.

## Basket creation and discovery

Read `creationFee()` immediately before `createBasket`. A zero value means
public creation is closed: only the Diamond owner may create a genesis basket,
and that call must send zero native value. A positive value opens creation to
all callers that send the exact amount. Public clients should disable the
creation transaction when the value is zero unless the connected account is
the Diamond owner.

A basket has one to sixteen unique ERC-20 assets, nonzero bundle amounts,
independent flat mint and redemption fee tiers, percentage flash, origination,
and extension fees, LTV at or below 9,500 BPS, a recovery penalty, and a loan
duration. The creator-selected penalty must fit inside collateral at the
selected LTV:

```text
ltvBps + ceil(ltvBps * recoveryPenaltyBps / 10_000) <= 10_000
```

Creation also launches one canonical pool for every constituent. Supply
aligned `PoolLaunchParams[]` and `maxAmountsIn[]` arrays in basket-asset order,
plus a `launchDeadline` after which the complete transaction must revert:

- `sqrtPriceAssetPerBasketX96` is always the semantic square-root price of raw
  constituent units per raw BasketToken unit, independent of token decimals
  and Uniswap currency ordering. Use
  `encodeSqrtPriceAssetPerBasketX96(assetAmountRaw, basketAmountRaw)` from the
  SDK instead of applying decimal normalization;
- `pairedAssetAmount` is the optional creator-funded POL seed budget for that pool;
  zero initializes without a seed;
- `activateManagedPol` opts that PoolId into managed POL and adds the governed
  `protocolPolActivationFee()` to the native payment. It may be true with a zero
  seed. A positive seed requires it to be true;
- `maxAmountsIn[i]` caps the creator's measured aggregate constituent debit:
  paired liquidity plus the backing and ordinary mint fee for the aggregate
  BasketTokens seeded across every pool; and
- `launchDeadline` bounds how long the signed price and input limits remain
  executable.

The single `createBasket` transaction deploys the permit-enabled BasketToken,
registers and initializes all PoolKeys, registers them with the installed
manager, and optionally mints fully backed seed BasketTokens through the ordinary
fee path and opens managed POL positions in explicitly activated pools. Without
seeds, no constituent approval or contribution is required and supply starts at zero. Any failure rolls back the
fee transfer, token deployment, pool initialization, backing, and custody.
There is no separate pool-initialization or manager-sync transaction.
Canonical v4 launch requires exact-transfer-compatible constituents: a taxed
or otherwise nonstandard constituent that changes the requested PoolManager
settlement amount causes the complete creation transaction to revert.

The owner uses this same calldata and funding flow for a zero-fee genesis
basket; there is no privileged bootstrap path. The zero creation-fee owner rule
still applies when POL activation has a nonzero fee. A pool accepts ordinary
liquidity without POL; swaps require funded liquidity. The creator can activate
POL later with `activateProtocolPoolPol(poolId)` and exact native payment.

Atomic creation pays the basket creation fee plus one activation fee per selected
pool. Staged creation pays the basket fee once, plus activation fees for its first
batch; each payable `continueBasketLaunch` pays the live activation fee only for
selected pools in that batch. Prepared and staged terms bind every activation
choice. Cancellation does not refund paid fees or contributed POL seeds.

While POL is inactive, its allocation remains Treasury revenue. Unavailable
basket holder allocations also route to Treasury. Activation affects later
fees.

Index `BasketCreated`, `BasketConfigured`, `BasketFeeTiersConfigured`,
`CanonicalPoolInitialized`, `ProtocolPolPositionOpened`, and `BasketLaunched`,
then reconcile with `basketCount`, `basket`, `basketIdOf`, `basketStatus`,
`canonicalPool`, `protocolPool`, and `protocolPolPosition`. Creator identity is discovery metadata, not
administration.

Each flat tier is `(minActionShares, feeShares)`. The protocol scans the whole
array and selects the greatest qualifying threshold; a later duplicate wins.
Arrays may be empty, unordered, or contain duplicate thresholds. `feeShares`
is converted through each constituent's static bundle and is not a percentage
of the requested action.

## Wallet mint and redemption

1. Call `quoteMint(basketId, shares)` and approve each constituent for at least
   its quoted amount.
2. Pack the maximum amounts and call `mint`. The protocol measures actual
   receipts and requires enough backing and fee for every asset.
3. Call `quoteRedeem`, pack the minimum amounts, and call `redeem`. The minimums
   apply to the receiver's observed increases.
4. No constituent approval is needed for redemption; the Diamond burns the
   caller's BasketTokens through the token's protocol authority.

The same basket-specific split applies to mint and redemption fees in each
constituent. Use `basketMintRedemptionStakerShareBps(basketId)` to read it.
Governance sets the holder share with
`setBasketMintRedemptionStakerShareBps(basketId, shareBps)` for later accruals.
It defaults to 10,000 bps. Treasury receives the remainder and the full fee
when the basket has no eligible shares or the constituent is reward restricted.

### Packed basket amounts

The Diamond accepts packed `bytes` on `mint(uint256,uint256,address,bytes)`,
`redeem(uint256,uint256,address,bytes)`, `redeemImpaired(uint256,uint256,address,bytes)`,
and `extend(uint256,bytes)`. The quote and settlement return values use
`uint256[]`. Basket creation and internal launch inputs still use arrays.

Pack every raw amount in the order of `basket(basketId).assets`. Use one width
byte from 1 through 32, followed by each amount as an unsigned big-endian
integer of that same width. Choose the smallest width that fits the largest
amount. Left-pad individual amounts with zero bytes to fill the common width.
An all-zero vector uses width 1. The payload must contain exactly
`1 + width * constituentCount` bytes for the basket's 1 to 16 constituents.
Malformed lengths, widths, and nonminimal encodings revert with
`InvalidPackedAmounts()`.

| Amounts in constituent order | Packed bytes |
| --- | --- |
| `[0, 0]` | `0x010000` |
| `[255, 0, 1]` | `0x01ff0001` |
| `[255, 0, 256]` | `0x0200ff00000100` |

Solidity callers can use `LibPackedAmounts.pack(amounts)`. Encode the payload as
the ABI `bytes` argument of the selected method.
A mint with sixteen amounts of `10**18` uses 324 bytes of calldata, versus 676
with an array. When the vector uses width 32, the width byte rounds the payload up by one
ABI word, bringing the sixteen-constituent mint to 708 bytes.

## Basket holder rewards

A new pending BasketToken balance matures at the first hourly boundary at least
24 hours after receipt. Further receipts recompute the pending balance's weighted
start and maturity. Existing mature shares retain their eligibility. Outgoing
movement consumes pending shares first. Transfers, redemptions, and recoveries
checkpoint earnings before reducing wallet weight. A credit lock keeps the
shares in the wallet and preserves their eligibility until a burn or transfer. A basket's reward asset set consists of
its constituents and its BasketToken.

Use the token's `rewardLedger()` with `walletEligibility(wallet)` to show
pending and eligible shares. Use `basketHolderEarned(basketId, wallet, asset)`
to read claimable credit, including after exit. `claimBasketHolderRewards(basketId, assetMask)`
pays the caller for each selected asset. Bit 0 selects the BasketToken and bits
1 through N select the constituents in basket order. Bit 16 selects the last
constituent of a 16-asset basket. The returned `uint256[]` has N+1 entries
indexed by bit position, with zeros for unselected assets. An empty mask or
bits above N revert before payout. If a selected payout fails, the whole claim
reverts. A caller can omit a frozen asset and claim the others.
`claimBasketHolderRewardFor` and `claimForMany` retain their single-asset
inputs and pay each beneficiary directly. Wallets can disable third-party submissions with
`setBasketHolderThirdPartyClaimsAllowed(false)`. Use the token's
`spendableBalanceOf(wallet)` to cap redemptions, transfers, and additional
borrowing.

## Global STATICS staking

To earn global Statics-staker fees, approve the configured `stakingToken()` and
use `createAndStake(amount,
receiver, rewardAssets)` or `stake(positionId, amount)`. A position initially
selects up to 12 reward assets, while the protocol supports any number globally.
Read `maxRewardAssetsPerPosition()` for the current active limit and
`hardMaxRewardAssetsPerPosition()` for the immutable ceiling of 64; do not
hard-code either value in clients. Use `optInRewardAssets` and
`optOutRewardAssets` to change the selection. A new selection and every top-up
enter a pending tranche that matures at the next hourly boundary at least 24
hours later. Existing mature stake remains eligible and undeployed stake has no
withdrawal cooldown. Separately, each positive stake ingress starts or extends
the PositionNFT's governed gauge-allocation deadline. Until that deadline,
existing PoolId allocations remain active and may be reduced or removed, but
they cannot be increased or redirected and a new destination cannot be added.
Unallocated principal remains withdrawable. Stake supplied to Morpho must first
be recalled. Withdrawals consume pending stake first. A full unstake clears
selections but preserves settled claims.

Timelock governance may only raise the active selection limit. Index
`MaxRewardAssetsPerPositionIncreased` and refresh client-side capacity when it
appears.

Read `stakePosition`, `positionRewardAssets`, `rewardSelection`, `rewardAsset`,
and `pendingRewards`, then call `claimRewards` with aligned assets and
per-asset minimum outputs. `rewardSelection` reports the exact `eligibleAt`,
raw pending/eligible stake, and pending/eligible effective weight.
`IStaticsRewardSelectionTiming.rewardSelectionWithTiming(positionId, asset)`
returns that same effective selection plus `pendingStartTime` in one read.
The start is the stored weighted effective start after pending top-ups, not
necessarily the first deposit timestamp. It is zero when no stake is effectively
pending, including maturity before a state-changing bucket roll. For a top-up,
cap elapsed credit at `rewardEligibilityDelay()`, weight that credit by existing
pending stake over total pending stake, then round the new start plus the delay
up to `rewardEligibilityBucketSize()`. Use a single block for the read and its
chain timestamp. The preview remains conditional on state at execution.

The timing selector has its own ERC-165 interface; existing `rewardSelection`
calldata, return data and interface IDs are unchanged. Fresh Phase 1 and
cumulative deployments install it. Existing diamonds require replacing the
PositionMarketFacet's existing selector set, adding `rewardSelectionWithTiming`,
and registering `IStaticsRewardSelectionTiming` using `StaticsInterfaceInit` in
the governed diamond cut. No reward-state migration is needed. Clients should
check support before selecting this ABI on older deployments.

`stakePosition` reports the current `rewardMultiplierBps`; `totalStaked()`
remains raw principal. Fee accrual or the next position action
rolls due maturity buckets; no separate activation transaction is required.
Position-specific views are public and require an existing NFT. Actions require
ERC-721 ownership or approval.
Anyone may call `distributeTreasuryFees(asset)`, but funds always go to the
configured treasury.

Before accepting a PositionNFT transfer, call `positionState(positionId)` and
inspect protocol-specific economics for each discovered Leg. The standardized
state reports the structural nonce, active-Leg count, and unresolved obligation
count; it does not report valuation or solvency. `isPositionClosable` is true
only for an existing, fully initialized Position with both counts at zero and
no collateral or debt in any historically tracked Morpho market. Structural
membership is available through `isLegActive`; events
`PositionLegAttached`, `PositionLegDetached`, and `PositionStateChanged` support
indexer reconstruction. Position identity is `(chain ID, StaticsDiamond,
positionId)`, with no separate Position Key getter.

Raw tokens and collateral deposited directly into a registered Morpho market
that the Position never tracked are not enumerable close blockers. When an
already deployed Morpho account's Position closes, its actual final owner keeps
permanent authority only for `recoverMorphoAccountToken` and
`withdrawUntrackedMorphoCollateral`; prior NFT approvals and all borrowing or
collateral-deployment authority end at burn. Transfers to a predicted but
undeployed account remain unsupported. Do not use a PNFT Morpho account as the
`onBehalf` lender for loan-token supply: Morpho `supplyShares` are not checked by
the Statics close predicate and cannot be withdrawn through Statics in this
release. Native assets and NFTs sent to that account are likewise unsupported
and unrecoverable through the current interface.

`tokenURI(positionId)` returns fully onchain Base64 JSON with a Base64 SVG
showing the Statics logo and `POSITION #<positionId>`. The stable image contains
no balance, achievement, yield, debt, health, risk, ownership, or live position
state. Generative onchain SVG identity remains reserved for
`StaticsGenesis.tokenURI`.

## Basket lending and looping

Build a `Draw` with the basket ID, the open or increase flag, the loan ID,
packed gross amounts, the maximum total wallet lock in BasketToken atoms,
and packed caps on newly committed released backing. Pack constituent
amounts in immutable basket order using raw token units. A zero amount
skips the constituent. Open with `increase = false` and a zero placeholder.
`increase = true` selects an existing ID, including ID zero, and preserves
its maturity. An increase must execute before that maturity.

Call `quoteBorrow(borrower, draw)` before obtaining the borrower's execution
limits. The quote returns assets, gross amounts, fees, net proceeds, resulting
principal, maturity, credit increment, current and resulting lock, per-asset
released backing use, estimated burn, and the burn ceiling at the quoted
debt. Call `borrow(draw, receiver)` as the borrower. The Diamond recomputes
the quote and enforces both caps. Empty backing consent authorizes zero for
every asset. Origination fees are withheld in kind from the added gross
principal.

A wallet adds required backing across its loans separately for each asset.
Released backing in that asset reduces the remaining requirement. The
largest remaining requirement sets the wallet lock, rounded up to the
credit increment. Read `walletCredit(basketId, borrower)` for recorded and
required locks, spendable shares, active principal, and required, committed,
free, and frozen backing. Read `requiredCreditLock(basketId, borrower)`
for the effective requirement alone. The BasketToken can refresh a stale
recorded lock during a debit, and anyone can call `syncCreditLock`.

Anyone can approve healthy constituent amounts and call
`repay(loanId, amounts)` for a partial or full payment. Repayment remains
available after maturity until the loan closes. For full repayment, pack the
current healthy principal from `loan(loanId)`. An overpayment to a stale
quote reverts. Only the borrower can call `offset(loanId, amounts)`
to reduce local debt and matching released entitlement together, or call
`claimReleased(basketId, asset, amount)` to collect free backing, including
after exiting the basket or when BasketToken supply is zero.

The borrower can extend an active basket's loan at or before maturity. Read
`quoteExtension(loanId)` and approve the exact healthy fees in raw units
before calling `extend(loanId, grossFees)` with the packed vector. The
extension advances that ID by one configured term. USDG conversions use the
same accounting. `borrowToQuote(poolId, draw, request)` sells the net draw.
`repayWithQuote(poolId, loanId, amounts, request)` buys the requested principal,
and `extendWithQuote(poolId, loanId, request)` buys the extension fees. Each
request carries a deadline, an aggregate USDG limit, and per-asset route limits.
For skipped legs, use a zero limit and an empty inline route. A selected USDG
constituent uses a zero-hop path.

After maturity plus one hour, anyone can call `recover(loanId)`. Recovery
applies matching released backing before burning any additional full credit
increments. It leaves other IDs active and keeps all unused healthy backing
available to the borrower when free. `quoteRecovery(loanId)` reports the
boundary, impairment mask, burn, resulting lock, unlocked unburned shares,
penalty splits, and resulting free backing. The caller receives 20% of each
actual penalty, rounded down. If governance impairs a constituent, its
principal drops out of active requirements and its remaining recovery cash
freezes. Anyone can close an impaired-only ID with `closeImpaired(loanId)`.
See the [Basket Impairment ADR](adr/basket-impairment.md).

Read the protocol-wide shares with `basketCreditFeeAllocation()`. Governance
can set the two shares independently with
`setBasketCreditFeeAllocation(uint16,uint16)` on the lending interface. The
default is 4,500 basis points each for eligible basket holders and eligible
STATICS stakers. The sum must be at most 10,000. Each eligible share is rounded
down per constituent, and treasury receives the remainder plus any unavailable
share. A 0/0 setting sends the entire fee to treasury.

`BasketCreditFeeDistributed` reports the realized allocation per nonzero fee
and constituent, including the loan, basket and fee kind. For aggregate credit
revenue, count the gross amount in this event once. `GlobalFeeAccrued` also
reports the STATICS and treasury portions entering the global ledger, and the
basket ledger reports the holder portion.

For a full-vector remint strategy at 95% LTV, a finite zero-fee loop stays
below 20 times the initial collateral and 19 times that collateral in
share-equivalent debt. External looping helpers need depth, approval,
quote-freshness, and slippage limits.

## Protocol pools and managed POL

There is one canonical hooked pool per basket constituent. Read
`canonicalPool(basketId, asset)` for its PoolId, currencies, hook, configured
native LP fee, creator-selected tick spacing, and current spot tick.

The Diamond also supports permissionless **general pools** between two
compatible ERC-20 assets with no basket association. Read
`protocolPool(poolId)` to resolve either class (`BasketCanonical` or
`General`) and `isProtocolPool(poolId)` for a bounded registration check.
`protocolPoolCreator(poolId)` returns the current creator. Index
`CanonicalPoolInitialized` and `ProtocolPoolCreated` for discovery; the
Diamond deliberately provides no unbounded pool array.

Public and permissioned general pools expose `poolCreatorConfiguration(poolId)` for
the current creator, proposed successor and effective fee recipient. The creator
proposes a successor with `proposePoolCreator`; only that successor can accept with
`acceptPoolCreator`. Zero cancels a proposal. Acceptance clears custom recipients and
invalidates outstanding permissioned configuration signatures. Index
`PoolCreatorProposed`, `PoolCreatorProposalCancelled`, `PoolCreatorTransferred`, and
`CreatorRevenueRecipientSet` alongside creation events.

The creator may independently configure a fee recipient; zero restores the current
creator. Anyone can call `claimCreatorRevenue` for a general pool, but `receiver` must
match the effective recipient. A contract can collect and fund direct gauge incentives
atomically without acquiring creator authority. Read the recipient immediately before
constructing a claim; a stale receiver reverts without consuming credit. Outstanding
credits and unsettled fees follow accepted creator transfers. These controls remain
available after decommissioning. Basket canonical claims keep their existing behavior.

The `ProtocolPoolCreated` event carries the creator, sorted currencies, native
LP fee, tick spacing, normalized initial price, and initial tick. Indexers
reconstruct and rank markets from `ProtocolPoolCreated`,
`CanonicalPoolInitialized`, `ProtocolPoolFeeRateSet`, `PoolCreationFeeSet`,
`PoolCreationCommitted`, `PoolCreationNonceInvalidated`, creator credit and claim events,
the staged decommission events, managed-POL position and fee events, and
PoolManager state. A first-party frontend may
maintain curated token lists and hide spam without changing contract-level
permissionlessness.

Pool initialization and the initial managed position are inseparable from basket creation.
The creator supplies every starting price and paired-asset budget. A successful
creation makes every canonical pool immediately swappable and available to the
typed liquidity paths; no post-launch activation transaction is required.

Display input and output hook fees separately from native v4 LP fees:

```text
native v4 LP fee: creator selected per pool (static, 0 through 999,999 pips)
default input hook fee:   500 pips (5 BPS) on the realized input leg
default output hook fee:  500 pips (5 BPS) on the realized output leg
launch split: 15% managed POL / 30% eligible BasketToken holders /
              30% global Statics stakers /
              5% creator (fixed) / 20% treasury
```

Governance may update each hook's bilateral default, set or clear PoolId-specific
overrides, and update the configurable allocation shares. The combined
input/output rate is capped at 20,000 pips (200 BPS) and the
configurable shares always total 9,500 BPS beside the fixed 500-BPS creator
share. Hook fees apply to every canonical swap without caller,
router, flash-receiver, or LP-owner exemption. Treasury receives split dust.
An unavailable basket holder allocation goes to Treasury. An unavailable
global Statics reward allocation also goes to Treasury.

Anyone may create a general pool with
`createPool(params, creatorAuthorization)` once permissionless creation is
enabled. Call `quotePool(params)` first to derive the sorted PoolKey, PoolId,
normalized sorted price, exact creation, POL activation, and total native fees, and EIP-712
`authorizationDigest`. The creator supplies two token addresses, a static
`lpFee` from 0 through 999,999 pips, a valid `tickSpacing` from 1 through
32,767, the initial price as `sqrtPriceBPerAX96` in raw-unit B-per-A
orientation, a nested `initialFeeRate`, the creator identity, an unordered
managed-POL activation choice, `nonce`, and a `deadline`.
Statics sorts the currencies and always installs the mandatory Statics hook.
Dynamic-fee pools and the 1,000,000-pip boundary are rejected.

General-pool creation is separate from liquidity provision. A successful
`createPool` establishes the PoolId, price, native LP fee, tick spacing,
creator, initial hook-fee policy, hook registration, and protocol registration;
it does not require an initial protocol-liquidity seed and the market may begin with zero liquidity.
Managed POL is disabled by default. Its would-be share routes to Treasury until
the creator pays the governed activation fee at creation or later.
Basket canonical launch retains its own mandatory creator-funded seed.

The `poolCreationFeeAmount` is independent from the basket and PositionNFT
creation fees and doubles as the permissionless-creation switch. When it is
zero, only the Diamond owner may create a pool and `msg.value` must be zero;
when it is nonzero, every caller, including the owner, must pay the exact
amount, which is forwarded atomically to treasury. Read it through
`poolCreationFee()` and configure it independently at deployment via
`POOL_CREATION_FEE_AMOUNT`.

Creator attribution uses EIP-712 authorization under the domain
`name = "Statics Protocol Pools"`, `version = "5"`, the current `chainId`, and
`verifyingContract = StaticsDiamond`. `SignatureChecker` validates both EOA and
ERC-1271 creators. The signed digest binds the PoolId, normalized price, input
hook fee, output hook fee, creator, managed-POL activation choice, nonce, and deadline. Because PoolId commits
to the currencies, native LP fee, tick spacing, and hook, those parameters
cannot be changed by a relayer.
Three paths apply:
when the creation fee is nonzero, a direct creator (`creator == msg.sender`) may
pass empty authorization and consumes no nonce;
while creation is disabled the
Diamond owner may designate any nonzero creator without a signature; otherwise
the named creator must supply a valid authorization and its unordered nonce is
consumed. Relayed authorizations
deliberately do not bind `msg.sender`. A copied signed creation may pay the fee and
initialize the exact committed pool first, but it can never replace the creator
or change the PoolId, price, or initial hook fees. Cancel an unused authorization with
`invalidatePoolCreationNonce(nonce)` and check state through
`isPoolCreationNonceUsed(creator, nonce)`.

Distinct native LP fees or tick spacings for the same pair produce distinct
PoolIds and independent markets. An initial-price change alone does not create
a new PoolId, so a second creation with the same currencies, native LP fee,
tick spacing, and Statics hook reverts as a duplicate.

Hook-fee **rate** and fee **allocation** are separate policy dimensions. New
basket pools inherit the Basket hook's default, initially 500 pips input plus 500 pips
output. A general-pool creator supplies `initialFeeRate`. Each selected leg must be at least 10 pips at transaction execution and the
combined rate must satisfy `inputFeePips + outputFeePips <= 20_000`. Selecting
the exact default stores no override, so the pool inherits future default
changes. Any other selection stores both selected legs as a fixed PoolId override.

The Diamond owner may update the current General default with
`setDefaultProtocolPoolFeeRate(feeRate)`. To target a particular hook, use
`setDefaultProtocolPoolFeeRate(hook, feeRate)`. Only pools that inherit that
hook's rate change immediately. The owner may replace a pool rate with
`setProtocolPoolFeeRate(poolId, feeRate)` and restore inheritance with
`clearProtocolPoolFeeRate(poolId)`. Creators have no post-creation rate setter.
Read the current General hook's default through
`defaultProtocolPoolFeeRate()` and the effective rate plus `overridden` flag
through `protocolPoolFeeRate(poolId)`.

Fee allocation is independent for each hook. The creator share is permanently fixed at 500 BPS and is not
part of any governance-mutable structure. Governance configures the remaining
9,500 BPS through `setBasketFeeAllocation(allocation)` and
`setGeneralFeeAllocation(allocation)`, readable through `basketFeeAllocation()`
and `generalFeeAllocation()`. These Basket selectors target the configured Basket
hook. The General selectors target V2 after the upgrade. Use hook-addressed
overloads to read or change V1 settings. A PoolId-specific override still targets
the hook in the registered key.
Each stored configurable profile must total
exactly 9,500 BPS so that the profile plus the fixed 500-BPS creator share sums
to 10,000 BPS. The initial launch-default profiles are:

```text
                        basket pool    general pool
managed POL             1,500 BPS      4,000 BPS
basket holders           3,000 BPS      0 BPS
global Statics stakers   3,000 BPS      3,500 BPS
creator, fixed             500 BPS        500 BPS
treasury                 2,000 BPS      2,000 BPS
total                   10,000 BPS     10,000 BPS
```

The General pool profile allocates zero to basket holders. Changing a global
allocation profile affects only subsequent accrual and never rewrites accrued creator credits,
basket rewards, Statics-staker rewards, treasury revenue, or POL
inventory. Governance may override only the effective POL share for a PoolId,
using the current POL-plus-Treasury bucket; the balance remains Treasury. A
later profile reduction caps an older override to that current bucket rather
than allowing fee accounting to fail. Changing a PoolId's fee rate does not
change the applicable allocation profile, and vice versa.

Public general-pool creator revenue equals exactly 500 BPS of the collected
Statics bilateral fee in both pool currencies. Permissioned pool creator shares
follow their governed venue terms. Revenue is pull-based: swap execution never
calls the creator. Claim it with
`claimCreatorRevenue(poolId, asset, receiver, minReceived)` and read pending
amounts through the creator-credit views. Creator credits never expire, cannot
be confiscated by governance, and survive decommissioning.

Additional basket markets record the caller of `createBasketMarket` as the pool
creator, independently of either basket's creator and token address ordering.
That account receives creator revenue and controls paid POL activation. Canonical
launch pools retain their designated basket creator. Revenue claims remain
restricted to the recorded pool creator through `claimCreatorRevenue`.

In a basket A / basket B market, the holder allocation collected in A enters A's
wallet reward index. The allocation collected in B enters B's index. This also
applies when one basket holds the other as a constituent. Basket/non-basket
markets follow their registered basket beneficiary and reward asset eligibility
rules. The Basket hook checks eligibility separately for each collected currency
and sends any unavailable holder share to treasury. Global STATICS-staker
allocations follow each staker's currency opt-ins. Both swap legs continue to incur their
configured hook fees.

The hook records bilateral fees as PoolManager ERC-6909 claims without routing
or managing positions in the swap callback. Any caller may settle one pool
currency with `settleProtocolPoolRevenue(poolId, asset)`. The Diamond redeems
that currency's non-POL claims and records the holder, creator, and treasury
liabilities. It pays the configured maintenance tip from treasury after
excluding the Basket holder fallback from the tip base. STATICS-staker reward
ownership is determined by the eligible weight during the swap. Claim backing
can be settled later without changing ownership.

Any caller may separately settle activated POL claims with
`settleProtocolPoolPol(poolId, asset, maximumAmount)`. Settled amounts enter the
PoolId-specific POL custody account. The governed operator targets explicit
positions through `openProtocolPolPosition`, `increaseProtocolPolPosition`,
`decreaseProtocolPolPosition`, `collectProtocolPolFees`, and
`closeProtocolPolPosition`. Every principal output and refund returns to
protocol custody. Native LP fees are harvested before principal mutations and
reserved as Treasury revenue rather than POL.

Native PoolManager donations to a protocol pool always revert in
`beforeDonate`. Integrators must not use Uniswap donation routers with Statics
pools. Basket launch funding and activated swap-fee allocation are the supported sources of
pending POL.

There is no primary-fee POL reserve, epoch, ramp, minimum deployment size, or
protocol-wide position-count ceiling. Each managed NFT is bound to one protocol
position record and one originating manager. Manager replacement affects new
positions only; existing positions continue through their recorded manager.

Only a general pool may use the owner-only staged decommission path. The creator
cannot decommission a pool. `beginGeneralPoolDecommission` stops later swaps and
the range gauge. Operators then close protocol positions in bounded explicit
transactions. `finalizeGeneralPoolDecommission` requires zero active POL
positions, settles remaining hook inventory, and moves undeployed POL to
Treasury. User PositionManager NFTs and accrued creator credits remain untouched.

When a basket is `ExitOnly`, anyone may call `unwindBasketLiquidity` once per
constituent after every managed POL position for that PoolId has been closed. It
decommissions the pool, burns returned BasketTokens, and routes released value
to global treasury accrual. User-owned
PositionManager liquidity is never decreased or burned by unwind.

## Native LP fees

User-owned full-range or concentrated PositionManager NFTs earn the configured
native v4 LP fee through standard Uniswap accounting. They may remain entirely
external to Statics. A separate opt-in range-gauge path transfers an approved
PositionManager NFT to the immutable liquidity manager, binds it to a Statics
PositionNFT, and exposes managed increase, decrease, fee collection, exit,
rebalance, and separately funded reward-claim methods. The underlying NFT is
custodied only while that managed leg is active. Range rewards do not replace
or duplicate native LP fees.
Native fees earned by managed POL positions route only to Treasury; they never
enter the PoolId-specific POL principal account.

## Optional borrow-to-liquidity flow

Call `borrowAndProvideLiquidity(draw, pools, lpRecipient)` from the borrower
wallet. The combined call uses the same draw authorization and requires
one active registered canonical pool for each distinct constituent.
Each entry supplies an aligned tick range, exact liquidity, per-currency
maximums, and a deadline.

Net proceeds from that draw must cover the basket mint, its fees, and every
pool input. The call sends one PositionManager NFT per constituent directly to
`lpRecipient` along with any unused proceeds and liquidity refunds. An invalid
pool, stale price, exceeded cap or deadline, invalid range, or insufficient
proceeds reverts the entire flow.

Discover positions from `BorrowedLiquidityPositionMinted`,
`BorrowedLiquidityProvided`, manager `UserPositionMinted`, and ordinary
PositionManager `Transfer` events. They remain owned by `lpRecipient` and are
independent of PositionNFT transfer, repayment, extension, recovery, and pool
decommissioning.

## Flash loans and arbitrage routing

Statics exposes two typed flash-loan modes backed by the Diamond's physical
ERC-20 balances. Flash principal does not debit basket vaults or custody
reservations. Each requested amount must fit within its starting physical
balance. Successful repayment must preserve the Diamond's starting unreserved
balance, cover the reservations that exist after callback composition, and add
the quoted fee.

`quoteFlashLoan` returns principal and basket-specific fees for the basket's
complete constituent vector. The basket defines the vector, but does not limit
the physical liquidity source to its own vault. A receiver implements
`IStaticsFlashBorrower.onStaticsFlashLoan`, approves exact principal plus fees,
and returns `keccak256("IStaticsFlashBorrower.onStaticsFlashLoan")`.

`maxFlashLoan(asset)` returns the Diamond's full raw ERC-20 balance, including
balances represented by custody reservations. `quoteFlashLoanAsset` applies
the protocol-wide `singleAssetFlashFeeBps` with ceiling rounding.
`flashLoanAsset` invokes
`IStaticsFlashAssetBorrower.onStaticsFlashLoanAsset` and requires the distinct
`keccak256("IStaticsFlashAssetBorrower.onStaticsFlashLoanAsset")` success value.
It does not use a basket ID. Governance may update the single-asset fee through
the Diamond timelock.

The callback may call ordinary `mint` and `redeem`. Those paths retain all fees,
approvals, minimums, and lifecycle checks. Nested flash loans remain blocked.
Disbursement must debit the Diamond and credit the receiver by exactly the
quoted principal; outbound-tax and sender-extra-tax tokens are incompatible.

Repayment collects exact principal plus quoted fee using measured sender and
receiver deltas. Only that newly earned fee enters custody and the global
non-swap reward/treasury ledger. Callback failure, an invalid hash, a receiver
minimum-profit revert, an inexact token transfer, or insufficient repayment
reverts all protocol and external-pool changes atomically.

An overpriced route can borrow constituents, mint, sell BasketTokens across
canonical pools, repay every asset, and retain per-asset profit. An underpriced
route can borrow the complete constituent vector, use selected constituents to
buy discounted BasketTokens across their canonical pools, redeem the acquired
BasketTokens, repay every asset, and retain per-asset profit. Both routes must
account for basket fees, flash fees, rounding, price impact, and both hook fee
legs before enforcing minimum profit.

Statics ships the optional, narrowly typed
`StaticsFlashArbitrageReceiver` with two entrypoints:

- `executeMintAndSell` accepts a complete BasketToken allocation across the
  basket's canonical pools and pulls only the constituent top-ups required by
  the static mint fee.
- `executeBuyAndRedeem` accepts one exact constituent-input cap per canonical
  pool. Each nonzero input must fit within that asset's flash principal. The
  receiver redeems only the BasketTokens acquired by those swaps; it cannot use
  a caller top-up or a pre-existing BasketToken balance to complete the route.

Both entrypoints require a deadline and a net minimum profit for every
constituent. They use ordinary fee-paying basket entrypoints, settle swaps
directly with the configured v4 PoolManager, approve exact flash repayment,
return profits to the caller, preserve pre-existing balances, and retain no
route balances.

The receiver is permissionless but is not a generic router: it has no owner,
allowlist, arbitrary target-and-calldata execution, callback privilege, or fee
exemption. It does not route through external venues or search for profitable
allocations. Searchers remain responsible for fresh executable quotes, gas,
allocation selection, and minimums. Cancun/EIP-1153 is required.
Basket-to-basket, asset-to-asset, and cross-mode nested flash loans are all
blocked.
See `docs/adr/composable-flash-loan-callbacks.md`.

## Statics Dollar authorization

`StaticsDollar` implements EIP-2612 with name `Statics Dollar`, version `1`,
the current chain ID, and token address. A permit authorizes only an allowance;
it does not bind a series, receiver, output asset, or minimum.

Use `recombineToWETHWithPermit`, `recombineToETHWithPermit`,
`redeemPeggedWithPermit`, or `mintPeggedAndRecombineWithPermit` for an atomic
token authorization and exit. The permit payload carries the signed allowance
value independently from the amount consumed by the operation, so integrations
may authorize either the exact input or a reusable allowance. The atomic
mint-and-recombine variant permits the pegged collateral token rather than
Statics Dollar. `mintPeggedWithPermit` likewise requires the configured
collateral token to implement EIP-2612.
Matching Risk Shares remain ERC-1155 tokens and require
`setApprovalForAll(StaticsDiamond, true)` for gateway transfers. Successful
transition finalization freezes ordinary transfers for the predecessor's
recoverable series ID. The freeze also prevents gateway entrypoints from
pulling that expired ID, but a holder may still recombine directly through Core
because Core burns from that holder without an ERC-1155 transfer. The matching
Core recovery path can instead burn predecessor claims and mint successor
claims. A series retired directly with its profile remains unfrozen,
transferable, and ordinary-recombinable via Core (and the gateway for profile
1) during runoff.

Core binds to the freeze-capable `STATICS_DOLLAR_RISK_V1` token kind. Use the
canonical launcher to deploy the Risk Shares token, Core, and `StaticsDiamond`
as one coordinated stack. A separately deployed, unbound Genesis contract may
still perform its documented one-shot binding after the stack is handed off.

`topUpInsurance` accepts profiles that are not permanently retired. Volatile
top-ups credit profile-level reserve, including during `ReduceOnly`; pegged
top-ups immediately increase proportional redemption collateral. Permanent
volatile reserve is contingent transition capital, not present solvency backing,
and cannot authorize new issuance until assigned. Retirement atomically routes
pending periphery insurance into Core before deciding its disposition. Reserve
joins the current live paired series only when that series is the profile's sole
senior generation. If historical senior claims remain or no current paired claim
exists, the non-claimant reserve enters global non-swap rewards instead; fixed
historical recovery books never gain later reserve. An empty pegged profile
routes terminal surplus globally. Retirement does not wait for claims or reserve consumption. Later
volatile fees enter global rewards directly, and post-retirement top-ups revert.

Permit submission is permissionless. The gateway tolerates a pre-submitted
valid permit and still requires allowance-backed `transferFrom`. It checks exit
availability before permit execution; later failure rolls the permit back with
the transaction.

## Statics Dollar gateway

For volatile WETH profiles, use `depositETH` or `depositWETH` to mint Statics
Dollar and current-series Risk Shares to independently selected receivers. Use
`recombineToWETH` or `recombineToETH` to burn matching claims and exit when the
health state permits and the series ID remains transferable. After transition
finalization, the gateway cannot pull the frozen predecessor ID. A holder may
still use direct Core recombination for runoff, or Core recovery for successor
rollover. Respect maximum-share and minimum-output parameters.

For pegged profiles, `previewPeggedMint`, `mintPegged`, and
`mintPeggedWithPermit` pull nominal collateral plus the independent mint fee.
`previewPeggedRedemption`, `redeemPegged`, and `redeemPeggedWithPermit` burn
Statics Dollar and return proportional collateral less the redemption fee.
Pegged profiles create no Risk Shares or series reward denominator. Their fees
route through global rewards; inspect `treasuryAccrued` and global reward views,
not removed per-profile protocol-revenue getters.

### Atomic pegged mint-and-recombine exit

A holder of active volatile-series Risk Shares can source the matching senior
claim from any valid pegged profile and recombine both claims atomically:

1. Call `quoteMintPeggedAndRecombine(peggedProfileId, volatileProfileId,
   seriesId, riskAmount)` and require `eligible == true` and `exitStatus ==
   Available`.
2. Approve the quoted `totalPeggedCollateralIn` to `StaticsDiamond` and grant
   that address ERC-1155 operator approval for Risk Shares.
3. Call `mintPeggedAndRecombine` with `maximumPeggedCollateralIn`,
   `minimumVolatileCollateralOut`, and the intended receiver.

The quote also returns the pegged principal and fee, exact Statics Dollar amount,
volatile output and fee, and both collateral-token addresses. Refresh it before
submission because profile fees, oracle state, and series health may change.
Once a recorded recovery delay has matured, the quote reports the execution
that will clear that latch as available without requiring a separate checkpoint.

No Statics Dollar approval is needed: the gateway mints the exact senior amount
directly to the Diamond and immediately burns it with the caller's Risk Shares
through ordinary Core recombination. The selected series must be `Active` and
belong to `volatileProfileId`; recoverable and retired series are not routed
through this operation. The execution functions return `(status,
peggedCollateralIn, volatileCollateralOut)`. An unavailable execution returns
its non-`Available` status with zero amounts before permit or custody, emits
`PeggedMintAndRecombineDeferred`, and preserves the global impairment checkpoint
and recovery delay. Output slippage is checked against the receiver's observed
volatile-token balance increase.

`mintPeggedAndRecombineWithPermit` authorizes the signed pegged-collateral
allowance through that token's EIP-2612 permit and consumes only the quoted
input. It still requires ERC-1155 operator approval. A pre-submitted permit is
tolerated when the caller already has sufficient allowance, matching the
gateway's other permit variants.

Advanced integrations may call Core directly. Ordinary Core and gateway
recombination use the same economics. `recombineManaged` is reserved for the
configured Diamond's pairing and recovery machinery.

`createAndStakeRiskShares` and `stakeRiskShares` place Dollar Risk Shares into
immediately consumable pairing liquidity owned by a PositionNFT. There is no
passive tier, activation call, cooldown, or standing Risk reward. Pairing uses
`redeem` or `redeemToETH` and may fill partially against available liquidity.
Each fill proportionally consumes every supplier, credits the junior collateral
residual plus 80% of the pairing fee, and routes the remaining 20% to insurance.
`unstakeRiskShares` returns only unconsumed shares; `claimRiskProceeds` settles
fill proceeds, funded incentives, and series-recovery credits. The claim returns
separate collateral, Statics Dollar, and STATICS amounts even when two roles
resolve to the same physical token; the Diamond aggregates coincident-token
transfers internally.

When full consumption closes an epoch, the final stored leg settled from that
epoch receives every raw-token unit not already crystallized by the index;
settlement order therefore selects the terminal-residue recipient. Every index
tracks funded and crystallized amounts so terminal settlement is exact.

`fundRiskCollateralIncentives`, `fundRiskDollarIncentives`, and
`fundRiskStaticsIncentives` are permissionless and accept only the three
canonical assets inferred from protocol configuration. They may fund an Active
series under an Active or ReduceOnly profile even before Risk liquidity is
supplied. The measured receipt becomes a series-isolated reserve. Each pairing
fill releases `reserve * fill / liquidityBeforeFill`, with a complete fill
draining the rounding remainder. `riskIncentives` exposes current reserves and
their terminal disposition.

`finalizeRiskIncentives` is permissionless and idempotent. After a completed
series transition it rolls unused reserves into the profile's current healthy
active series. After permanent profile retirement it routes them through the
global non-swap reward ledger. Normal `processSeriesTransition` invokes the same
logic, while the standalone selector handles campaigns whose series has no
supplied Risk Shares to migrate.

## Custody checks

Use `globalReservedByToken` to compare each asset's total reservations with
its physical Diamond balance. Use `reservedByAccount` to inspect individual
accounts, including `dollarCustodyAccount`, `feeCustodyAccount`,
`stakingCustodyAccount`, and `basketCustodyAccount(basketId)`. Use
`basketHolderRewardReserve(basketId, asset)` for the separate basket reward
reserve. The physical balance must cover the global total.

Unsolicited token transfers are unreserved. Risk incentive funding through the
typed selectors is reserved under the Dollar account. Settled undeployed POL is
reserved under `protocolPolCustodyAccount(poolId)`. Unsettled hook claims,
PositionManager principal, and Core collateral live at separate physical
addresses and are not part of the Diamond balance equation.

## Event index

Index these event families, then reconcile with current views:

- baskets: `BasketCreated`, `BasketConfigured`, `BasketFeeTiersConfigured`,
  `BasketMinted`, and `BasketRedeemed`;
- wallet rewards: `BasketHolderRewardsFunded`, `BasketHolderRewardClaimed`,
  `BasketHolderRewardDustRouted`, and `BasketHolderThirdPartyClaimsPreferenceSet`;
- wallet credit: index `LoanDrawn`, `LoanPrincipalChanged`, `LoanExtended`,
  `LoanRecovered`, and `LoanClosed` by loan ID, borrower, and basket. Repayments
  and offsets can leave the loan open. Record `ReleasedBackingChanged` and
  `ReleasedBackingClaimed` by asset. Index `WalletCreditLockChanged` from both
  the Diamond and the BasketToken, and reconcile with `loan` and `walletCredit`;
- global rewards: `StakingPositionCreated`, `Staked`, `Unstaked`,
  `RewardStakeScheduled`, `RewardBucketMatured`,
  `PositionRewardEligibilityActivated`, `GlobalFeeAccrued`,
  `PositionRewardSettled`, `RewardClaimed`, `TreasuryFeesDistributed`,
  `RewardAssetOptedIn`, `RewardAssetOptedOut`, `RewardAssetDustRouted`, and
  `MaxRewardAssetsPerPositionIncreased`;
- lending extensions and flash: `LoanExtensionFeePaid`, `LoanExtended`, and
  `BasketFlashLoan`;
- Dollar Risk Shares token: `SeriesTransfersFrozen`;
- Dollar Risk incentives: `RiskIncentivesFunded`, `RiskIncentivesReleased`,
  `RiskIncentivesRolledOver`, `RiskIncentivesRoutedGlobal`,
  `RiskProceedsAccrued`, `RiskProceedsSettled`,
  `RiskProceedsResidueAssigned`, and `RiskProceedsClaimed`;
- Dollar series migration: `SeriesTransitionProcessed`,
  `PositionMigrationSettled`, and `MigrationRoundingWrittenOff`;
- Dollar Core transition and recovery: `Recombined`, `CollateralExitDeferred`,
  `SeriesTransitionStarted`, `SeriesTransitionCancelled`,
  `RiskSharesReturned`, `ReturnedRiskSharesReclaimed`,
  `SeriesTransitionFinalized`, `ReturnedRiskClaimed`,
  `RecoverySeniorRedeemed`, `ExpiredRiskRecovered`, and `SeriesClosed`;
- Morpho: `MorphoIntegrationInitialized`, `MorphoMarketRegistered`,
  `MorphoMarketModeChanged`, `MorphoAccountDeployed`,
  `MorphoCollateralDeployed`, `MorphoCollateralRecalled`,
  `MorphoSurplusWithdrawn`, `MorphoBorrowed`, `MorphoRepaid`,
  `MorphoSynchronized`, `MorphoLiquidatedAndSynchronized`,
  `MorphoSyncBountyClaimed`, `MorphoAccountTokenRecovered`, and
  `MorphoPerformanceFeeRouted`;
- canonical lifecycle: `LiquidityIntegrationInstalled`,
  `CanonicalPoolInitialized`, `ProtocolPolPositionOpened`,
  `ProtocolPolPositionClosed`, and `BasketLiquidityUnwound`;
- hook and POL inventory: `SwapLegFeeAccrued`, `ProtocolPolSettled`,
  `ProtocolPolInventorySettled`, `ProtocolPolFeesCollected`, and
  `PoolDecommissioned`;
- user v4 positions: `BorrowedLiquidityPositionMinted`,
  `BorrowedLiquidityProvided`, manager `UserPositionMinted`, and PositionManager
  `Transfer`;
- lifecycle: `BasketQuarantined`, `BasketQuarantineReleased`,
  `BasketDecommissioned`, `ActionsPaused`, `ActionsUnpaused`,
  `ProtocolSwapsPauseSet`, and `ProtocolPoolQuarantineSet`;
- shared positions: ERC-721 `Transfer` and `Approval`, `PositionCreated`,
  `PositionClosed`, `PositionLegAttached`, `PositionLegDetached`, and
  `PositionStateChanged`; and
- Dollar gateway and routing: `ETHDeposited`, `WETHDeposited`,
  `RecombinedToWETH`, `RecombinedToETH`, `RecombinationDeferred`,
  `PeggedMintedThroughGateway`, `PeggedMintedAndRecombined`,
  `PeggedMintAndRecombineDeferred`, `PeggedRedeemedThroughGateway`,
  `PeggedRedemptionDeferred`, `PoolFeeIndexed`, and `PeggedProfileFeeRouted`.

Events are discovery and history records, not substitutes for onchain state.
Reconcile after reorgs and immediately before value-moving actions.

## Atomic Phase 1 reward claims

`IStaticsBatchRewards.batchClaimRewards(globalClaims, lpClaims, allocatorClaims,
receiver)` delegates typed requests through the Diamond's installed
`claimRewards`, `claimLpRewards`, and `claimGaugeAllocatorRewards` routes. NFT
owners and approved operators retain the same authorization and payout behavior.
It executes global groups, LP groups, then allocator groups in submitted order
and returns three nested uint256 arrays in matching asset/slot order. Existing
claim events remain unchanged; identify individual claims by receipt log index.

`GlobalClaim` contains `positionId`, `assets`, and `minimumAmounts`. `PoolClaim`
contains `positionId`, bytes32 `poolId`, `slots`, and `minimumAmounts`. LP slots
are 0–4 (protocol gauge STATICS plus four direct-funded bribe assets); allocator
slots are 1–4. LP and allocator groups for the same NFT/pool may coexist. Groups
must be nonempty with matching minimum arrays and no duplicate assets/slots;
groups may not repeat an NFT (global) or NFT/pool (within either pool category).
The receiver must be nonzero and different from the Diamond.

`batchClaimLimits()` returns 16 groups and 64 requested assets/slots. These are
input bounds, not a gas guarantee. Simulate each complete batch using the
connected account, reviewed minimums and receiver before signing. A missing
claim route, stale minimum, failed token transfer, unauthorized NFT or required
bounded checkpoint reverts the whole transaction. Existing global `NoRewards`
still reverts if that group pays nothing; pool claims retain their zero-payout
behavior. Filter empty global groups during discovery and submit required
bounded reward/gauge checkpoints explicitly. The batch performs no discovery,
conversion, forfeiture or automatic additional catch-up.

The SDK package root exposes the typed builder/decoder, limit helpers and
`splitBatchRewardClaims`. Splitting preserves receiver, execution order and
asset/minimum pairs; each resulting transaction is independently atomic. Native
LP fee collection, Operator and basket rewards use their existing interfaces.
Installation on an existing Phase 1 Diamond uses the atomic timelock
preparation described in the staged deployment ADR; no reward-state migration
is required.


### Aggregated batch payouts

`IStaticsAggregatedBatchRewards.batchClaimRewardsAggregated` uses the same claim
structs, result arrays, limits and execution order, with a separately registered
interface ID. The original selectors and `IStaticsBatchRewards` ID are unchanged.
Select the new call explicitly to combine positive entitlements by token address
and transfer each token once, in first-positive-occurrence order.

Each entry retains its own reviewed minimum and settled entitlement. The exact
combined transfer must both debit the Diamond and increase the receiver balance
by the requested token total, or the complete batch reverts with
`IncompatibleAggregatedRewardTransfer(asset, expected, debited, received)`.
Taxed tokens continue to use the existing measured individual/batch calls. No
compatibility detection or fallback is performed. Simulate the complete batch
with the connected account and estimate gas before signing.

Existing global, LP and allocator claim events precede the final transfers.
Their position/pool attribution remains distinguishable by log index;
`AggregatedRewardPaid(receiver, asset, amount)` describes each combined payout.
Zero entries acknowledge the aggregation dispatch but generate no transfer.
Empty global rewards retain the existing `NoRewards` failure.

During settlement, positive reservations move from their source into a
namespaced transient batch account. Global reservations continue backing those
pending transfers. The shared claim guard remains in each delegated claim; the
batch lock spans the whole operation and the shared guard also protects the
final transfers. Route acknowledgements and returned amounts must match for
every entry, including zeros. Incompatible installed claim routes cause an
atomic revert rather than immediate/duplicate payouts. Successful batches clear
all transient records and reservations, so a second batch in the same transaction
has a fresh context.

The companion SDK exports `staticsAggregatedBatchRewardsAbi`,
`buildBatchClaimRewardsAggregatedCall` and
`decodeBatchClaimRewardsAggregatedResult` through the existing package root.
Reuse `splitBatchRewardClaims`; simulation, further gas-based splitting and
submission remain caller responsibilities. See the [validation evidence](aggregated-batch-claims-validation.md)
for transfer counts, gas comparisons and execution boundaries.

### Optional staged basket launch

`IStaticsBasketStaging.createBasketStaged` accepts the same full basket/pool terms
as atomic creation, an optional prepared-token ID and a positive pool count.
`continueBasketLaunch` advances sequentially by a caller-selected count; the last
batch emits `BasketLaunched` and changes `Pending` to `Active`. The caller must be
the original creator. Configuration, deadline, current creation admission and
aggregate asset limits are enforced across batches. A revert preserves previous
progress. Use `basketLaunchProgress` to inspect completed pools, issued shares and
actual asset debits. Public operations and distributor transfers are unavailable
while pending. Each batch applies existing mint fee tiers to its own mint action.

The creator or owner may `cancelBasketLaunch`, moving to exit-only even after
expiry. Funded positions remain protocol-owned: close them through the existing
POL administration and unwind each seeded pool to treasury. Cancellation does not
refund contributions or fees. Atomic creation remains available and does not
require staging. Prepared-token deployment can precede either path.
