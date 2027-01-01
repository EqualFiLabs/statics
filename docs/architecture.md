# Statics architecture

## Contract topology

The standalone Genesis release establishes the permanent token, collection,
backing, and market before either Diamond exists:

```text
DopplerERC20V1 (1,000,000,000 fixed STATICS)
├── Doppler Multicurve STATICS/WETH market (800,000,000 inventory)
│   └── launch-position LP fees: 5% Doppler/Airlock owner + 95% Statics fee ingress
├── Treasury (exactly 200,000,000 STATICS)
└── StaticsGenesisVault <──> StaticsGenesis (5,555 NFTs)
    ├── fixed 180,000-STATICS redemption backing per circulating NFT
    │   plus a post-epoch 1/5,555 permanent native ETH reserve share
    ├── GenesisActivationRegistry (permanent tiers and transfer reset)
    └── StaticsFeeReceiver -> GenesisLaunchDistributor (launch era reward/treasury split)
```

The later full protocol exposes one ordinary user address while preserving a
separate Statics Dollar solvency backend. It can accept control of the existing
standalone controller without replacing the Genesis market.

```text
StaticsTimelock
├── owns StaticsDiamond
└── owns StaticsDollarCoreDiamond

StaticsDiamond
├── EIP-2535 routing, ownership, governance, and custody views
├── PositionNFT ERC-721
├── Genesis direct rewards and optional Genesis-to-Position linkage
├── Statics Basket creation, mint, redeem, lending, and flash loans
├── global staking and checkpointed multi-asset rewards
└── Statics Dollar Risk liquidity, pairing, fee routing, recovery, and typed gateway

StaticsDollarCoreDiamond
├── volatile-series issuance and direct pegged wrappers
├── health, insurance, transitions, and recovery
├── authority for Statics Dollar ERC-20 Permit
└── authority for Statics Dollar Risk Shares ERC-1155

StaticsBasketToken (one address per basket)
├── ERC-20 Permit representation of one static bundle with restricted settlement
├── wallet balances and credit locks
└── one wallet reward ledger for eligibility and per-asset indexes

StaticsBasketHook / StaticsSwapFeeHook (V1) / StaticsSwapFeeHookV2
├── bilateral swap fees for Basket / General pools respectively
├── claim-backed managed-POL inventory
└── swap-time STATICS-staker reward classification

StaticsLiquidityManager
├── immutable Diamond, v4 PositionManager, PoolManager, and Permit2 bindings
├── registered PoolKey validation and token settlement
├── typed user and range-gauge position management
└── custody-constrained protocol POL position management

StaticsGenesisRenderer
├── deterministic Base64 JSON and SVG for the scarce Genesis collection
└── immutable StaticsAvatarSVG assembly helper with activation-tier input
```

Users continue to call `StaticsDiamond`. Uniswap v4 calls the hook encoded in
the canonical pool key, while only the Diamond can call the liquidity manager;
neither liquidity contract nor the metadata renderer is a second general
protocol entrypoint. The later Diamond reads the permanent activation registry
and accepts future revenue from the same fee receiver; historical launch claims
remain in the launch distributor.

The staged Phase 1 launcher installs 32 facets and 226 selectors for arbitrary
Statics-hooked pairs, permissioned venues, PositionNFT accounts, and global
STATICS staking on `StaticsDiamond`. It also installs public-pool PositionNFT
range gauges, weekly reserve-backed protocol incentives, and the Diamond-bound
liquidity manager used to custody their Uniswap v4 position NFTs. The
full-stack fresh-deployment launcher installs 54 facets and 403 selectors
on `StaticsDiamond`, and 11 facets and 95 selectors on
`StaticsDollarCoreDiamond`. The programmatic manifests live in
`script/libraries/StaticsProtocolPlan.sol` and
`script/dollar/DeployCoreBootstrap.s.sol`; deployment tests enumerate every
installed selector, verify its routed facet and runtime code, assert all four
cumulative totals, and compare the completed staged Diamond against a fresh
full deployment selector by selector. The same rehearsal compares all Dollar
Core selector runtimes, while later-phase preparation rejects drifted earlier
facet bytecode. Later governed upgrades can change the deployed selector set;
the current deployment manifest records that live release state.

## One address without one economic book

`StaticsDiamond` is the action address, PositionNFT contract, and shared
periphery custody address. A single position ID can contain multiple Dollar
series and multiple basket legs, and ERC-721 approval authorizes every attached
module operation.

Phase 1 treats each PositionNFT as a live transferable financial account. Its
market views are public, bounded, and assembled from the same namespaced state
used by staking and range-gauge accounting. They add no marketplace nonce or
financial-path writes. ERC-2981 advertises a governed collection royalty while
ordinary ERC-721 transfers remain royalty-unenforced.

That shared ownership does not merge economics. The following storage books are
separately namespaced:

- PositionNFT ownership and active-leg state;
- global and module-local physical reservations;
- the protocol STATICS gauge reserve, its available, deferred, and committed
  partitions, anchored weekly budgets, persistent PositionNFT allocations,
  PoolId eligibility versions, and continuous pro-rata routing index;
- creator-funded allocator streams, PositionNFT and aggregate PoolId indexes,
  persistent claims, eligibility-generation cutoffs, explicit forfeiture, and
  separately reserved custody;
- Statics Dollar consumable Risk liquidity, pairing proceeds, migration, and
  insurance ingress;
- pegged-profile fee ingress;
- per-basket backing and holder-reward reserves, with collateral locked on the
  BasketToken in each borrower's wallet;
- canonical-pool registration, lifecycle, and decommission state;
- direct Genesis STATICS/WETH indexes, prior-owner credits, registration, and
  an isolated Genesis reward reservation;
- one global staking balance per PositionNFT, withdrawable without a time
  cooldown except while supplied to Morpho, with each positive stake ingress
  starting or extending the separate gauge-allocation cooldown, an initial active limit of 12 selected
  reward assets under a 64-asset hard ceiling, and independent hourly
  24-to-25-hour eligibility rings for an unlimited set of global asset indexes;
  and
- per-basket and per-asset holder reward indexes with wallet-level eligibility
  and accrued claims, alongside independent loan principal vectors, wallet
  requirements by constituent, released entitlements, and separately reserved
  recovery cash.

Statics Dollar Core collateral never enters shared periphery custody. Basket
assets never collateralize Statics Dollar, Dollar positions never collateralize
basket loans. Basket and Dollar fees can share the global staking denominator
without sharing backing or debt books.

## Physical-token reservations

The shared Diamond can physically hold the same ERC-20 for Dollar rewards and
several baskets. `LibCustody` therefore records:

```text
globalReservedByToken[token]
reservedByAccount[dollarAccount][token]
reservedByAccount[basketAccount(basketId)][token]
reservedByAccount[feeAccount][token]
reservedByAccount[stakingAccount][token]
reservedByAccount[genesisRewardAccount][token]
```

Every attributed ingress increases both the module account and global total.
Every egress releases only the calling account's authorization, caps the
Diamond's observed debit, and proves the remaining physical balance still
covers the global total. Raw balances are never treated as module liquidity.
Flash principal is the deliberate transaction-local exception: it may use the
raw physical balance, while final settlement preserves the pre-loan unreserved
balance plus current reservations and the newly earned fee.

Internal accounting isolates hostile baskets from one another. A token that
rebases, burns the Diamond's balance externally, or lies through `balanceOf`
can still create a physical token-wide failure for every basket using it. The
creation switch does not certify constituents, and this shared-token risk is
not a reason for a protocol registry.

## Canonical v4 liquidity boundaries

Every configured basket constituent has one canonical BasketToken/constituent
pool key with the immutable `StaticsBasketHook` and creator-selected static
native LP fee and tick spacing. Basket creation deploys the BasketToken and
initializes every constituent pool. POL starts disabled per pool. The creator may opt in at launch
or later through `activateProtocolPoolPol`, paying the same governed activation
fee as General pools. Activation is permanent and affects future fees only.

Initial POL seeding is optional and requires explicit activation for that pool.
A zero paired-asset amount creates the market without minting seed shares,
contributing backing or opening a managed position. Users can subsequently mint
fully backed tokens and provide ordinary LP liquidity. For positive seed amounts,
launch mints the aggregate pool BasketTokens through ordinary backing and fee
accounting and opens protocol-owned positions from creator-supplied assets.
All pool and custody changes in a batch roll back if a constituent cannot launch. The same path is
used for owner-created genesis baskets and public exact-fee creation.
Creation includes a caller-selected deadline and measured aggregate
constituent-debit caps. Launch prices use raw smallest-unit constituent amounts
per raw BasketToken amount, so decimal normalization belongs in the client
quote rather than the protocol. Canonical v4 launch supports constituents that
settle the exact requested transfer amount; incompatible transfer-tax behavior
reverts the entire genesis transaction.

Each initialized pool can accept ordinary liquidity; swaps require funded liquidity. Pools are available to the typed
borrow-to-liquidity path. Callers bound execution with token amount caps and
deadlines.

The Diamond, each public hook and the liquidity manager keep independent books.

```text
StaticsDiamond
├── basket backing and outstanding debt
├── per-basket BasketToken and constituent reward custody
├── global per-asset staking reward reserves
├── global per-asset treasury reserves
└── custody for the configured staking token

StaticsBasketHook / StaticsSwapFeeHook (V1) / StaticsSwapFeeHookV2
├── per-pool/per-currency pending POL
├── PoolManager claim backing
└── bilateral fee classification by pool class

StaticsLiquidityManager
├── normalized protocol-pool validation by PoolId
├── typed user PositionManager NFT management
└── protocol-owned PositionManager NFT custody
```

Raw balances at any location are not shared liquidity. The hook charges both
realized swap legs, rounded up, separately from each pool's creator-selected
native LP fee. The global hook-fee default is 5 basis points on input and 5
basis points on output. Basket pools inherit the live default. A general-pool
creator may select initial rates of at least 10 pips per leg and at most
20,000 pips (200 BPS) combined. Selecting the exact General default retains
inheritance. A different selection stores both legs as a PoolId override.
Governance can replace or clear overrides after creation and controls fee
**allocation** through two global profiles. The creator share is permanently fixed at 500 BPS; governance
configures the remaining 9,500 BPS through independent basket and general
allocation profiles. The initial Basket pool split is 15% to activated POL,
30% to eligible BasketToken holders, 30% to eligible global STATICS stakers,
5% to the fixed creator share, and 20% to treasury. The initial General pool
split is 40% to activated POL, 35% to eligible global STATICS stakers, 5% to
the fixed creator share, and 20% to treasury. The unavailable Basket holder
share, inactive POL share, and unavailable global STATICS-staker share all go
to treasury. The Basket hook tracks the holder fallback within treasury and
excludes it from the maintenance tip base. The fixed creator allocation
credits the recorded pool creator.

Basket-specific entrypoints resolve a canonical pool by `basketId` and
constituent, while protocol-pool entrypoints address either pool class directly
by PoolId. Timelocked governance may update the inherited default with
`setDefaultProtocolPoolFeeRate`, set an override with `setProtocolPoolFeeRate`,
or remove one with `clearProtocolPoolFeeRate`; every combined rate is capped at
200 BPS. Governance may separately reconfigure the basket and general allocation
profiles with `setBasketFeeAllocation` and `setGeneralFeeAllocation`. Each configurable profile must total exactly 9,500
BPS so that the profile plus the fixed 500-BPS creator share sums to 10,000
BPS; POL may explicitly be set to zero.
Profile changes never rewrite accrued creator credits, basket
rewards, Statics-staker rewards, treasury revenue, or pending POL, and never
alter decommissioning. Changing a rate does not change the applicable profile,
and vice versa.

Protocol pools reject native Uniswap v4 donations in `beforeDonate`. This keeps
donations outside protocol fee and POL accounting. Basket launch funding and
activated swap-fee routing remain the POL inventory sources.

The normalized registry recognizes existing basket canonical pools and stores
general pools in a fresh namespace (`statics.storage.protocol.pools.v2`). A
general pool is a permissionless Statics-hook PoolKey between any two compatible
ERC-20s, with no basket association. Anyone may create one, subject to the
independent pool creation fee and EIP-712 creator authorization, selecting a
valid static native LP fee, tick spacing, initial price, and bounded initial
hook-fee rate. Creation does not require an initial protocol-liquidity seed; the
market may begin with zero liquidity. General-pool POL is disabled by default,
and its would-be allocation routes to Treasury without accumulating dormant
inventory. The current creator may pay the governed native activation fee to
enable prospective managed-POL funding. Registration does not admit either
asset as basket backing, Dollar collateral, or a borrowable asset, and a pool's
spot price, TWAP, or liquidity is never a Statics solvency input.

Anyone may settle claim-backed POL inventory into the PoolId-specific Diamond
custody account. The governed strategy operator then targets explicit positions
and caller-selected ranges through the liquidity manager. Every refund and
principal output returns to the same protocol account, while native LP fees are
classified separately as Treasury revenue. No transaction iterates every pool
position, and there is no protocol-wide position limit. Setting future POL
funding to zero does not close the existing portfolio. Decommissioning first
stops swaps and the gauge, then requires positions to be closed in explicit
bounded calls before final inventory can move to Treasury. User-owned v4
positions remain outside this protocol-principal lifecycle.

`borrowAndProvideLiquidity` opens or increases an authorized wallet loan. It
withholds origination fees in kind and uses the net retained proceeds to fund
a basket mint and canonical liquidity. Each constituent has one LP NFT
delivered directly to the recipient. The same recipient receives unused net
proceeds and PositionManager refunds. The loan follows the shared wallet
credit lifecycle.

Quarantine and liquidity pause block new combined borrowing. Exit-only baskets
can permissionlessly finalize each canonical pool only after its managed POL
positions have been explicitly closed. User-owned v4 NFTs remain under their
owners' control.

## Liquidity threat model

The hook fee cannot make unhooked competing pools pay Statics. Canonical status,
POL, SDK metadata, and supported routing are the incentive for concentrating
activity in the hooked pool. Concentrated liquidity also carries ordinary
price-range and inventory risk. Statics constrains POL custody rather than range
strategy. The initial primitive does not swap mismatched inventory; a later
inventory-swap capability must keep every output PoolId-bound and protocol-owned.

Permissionless baskets may contain taxed, rebasing, callback-capable, or
otherwise hostile tokens. Measured transfer deltas and location-local
reservations prevent nominal accounting from spending another isolated book,
but a token that mutates balances outside transfer semantics can still make
every account using that same physical token insolvent or unusable. Basket and
token reputation remain a user-agency concern; exit-only decommissioning is
the governed containment path.

Combined basket liquidity entry uses the current v4 pool state to calculate
required token amounts. Callers must simulate current state and impose amount
caps and deadlines. The manager and hook expose only typed v4 operations and
immutable bindings; the manager verifies every PoolKey against the Diamond's normalized
registry and neither contract exposes arbitrary calls, approvals, swaps, or
upgradeable logic.

## Upgradeability model

Both Diamonds use the same EIP-2535 kernel. Diamond cuts are the only proxy
upgrade mechanism. There is no UUPS, transparent, beacon, or ERC-1967 proxy.

The PositionNFT facet inherits OpenZeppelin `ERC721Upgradeable` because a facet
constructor would initialize the facet's storage rather than Diamond storage.
The upgradeable variant supplies a delegatecall-safe initializer and fixed
ERC-7201 storage namespace; it does not deploy another proxy. Standalone
Statics Dollar and BasketToken contracts use ordinary OpenZeppelin `ERC20` and
`ERC20Permit` constructors.

Custody-mutating basket, lending, rewards, and liquidity facets inherit
ordinary OpenZeppelin `ReentrancyGuard`. Under delegatecall, those facets on the
same Diamond share its fixed namespaced persistent slot, giving cross-facet
exclusion without a protocol-specific lock. `FlashLoanFacet` instead uses
OpenZeppelin `ReentrancyGuardTransient`: nested flash loans remain excluded in
the transient domain across both basket-vector and single-asset entrypoints,
while an ordinary guarded mint or redemption may execute during the explicit
receiver callback. Flash principal is sourced from raw Diamond ERC-20 balances
and never changes basket vault or custody reservations; only the earned fee is
persistently reserved and accrued. Flash disbursement and repayment each
acquire the common persistent slot, so callback-capable token transfers cannot
enter another persistent value path while balance deltas are being measured.
The user Diamond and Core Diamond have separate persistent guard state because
they are separate execution and custody boundaries.

The kernel follows standard EIP-2535 cut semantics: the owner may add, replace,
or remove selectors and may optionally delegatecall an initializer in the same
transaction. A failed initializer reverts the entire cut. The kernel rejects
selector collisions and invalid facet addresses, but it does not inspect facet
bytecode, pin code hashes during dispatch, whitelist initializer selectors, or
maintain a second upgrade policy beside ownership.

## Governance boundary

The Phase 1 launcher deploys one OpenZeppelin-based `StaticsTimelock`. The
governance Safe initially owns `StaticsDiamond` to perform launch configuration
and initial pool creation without a timelock delay, then transfers ownership to
the timelock after launch verification. Later phases add selectors to that same address.
The full-stack fresh-deployment reference assigns its timelock as the initial
owner of both Diamonds. Core administration derives from the Core Diamond owner
and does not maintain a second protocol-governor role, internal proposal queue,
or irreversible configuration locks. The timelock constructor selects two
minutes for Robinhood testnet and local development, while Robinhood mainnet
and other chains default to 24 hours. After deployment, the delay can change
only through a scheduled timelock call to the timelock itself. The configured
multisig proposes and may cancel scheduled operations, while execution is open
after the current delay. The emergency guardian is an additional canceller but
does not gain proposal authority.

The Phase 1 guardian can immediately pause new global staking and liquidity
actions and stop all or individual registered protocol-pool swaps. Basket
pause, quarantine, and decommission selectors are not installed until the
basket phase. Only timelocked governance can unpause or restore Phase 1 paths.
The Dollar guardian can pause profile operations,
reduce a debt ceiling, or enter reduce-only mode, but cannot block proportional
holder exits, create profiles, restore operations, increase risk, or change an
oracle. A Dollar profile can be permanently retired only from reduce-only mode;
retirement preserves runoff exits and cannot be reversed.
Periphery fee, reward, and redemption parameters remain repeatedly configurable
by the timelock and cannot be irreversibly locked.

## Canonical source boundary

This repository contains every tracked contract, test, script, dependency, and
SDK source required to build and run Statics. The historical Dollar repository
is recorded only as pinned provenance in `docs/source-provenance.md`; no source,
build, test, deployment, or runtime path imports or symlinks to it.
