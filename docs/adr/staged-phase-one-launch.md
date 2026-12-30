# ADR: Four-phase Statics selector deployment

- Status: Accepted
- Date: 2026-09-16
- Updated: 2026-10-06
- Scope: production Diamond composition, audit boundaries, and release sequencing

## Decision

Statics will deploy one `StaticsDiamond` incrementally. All four launch phases are implemented and
kept deployable in the repository now. A phase is defined by the selectors installed in that
Diamond, not by a separate protocol deployment, a future placeholder, or a compatibility shim.
Later phases retain the same Diamond address and use timelocked `diamondCut(Add)` operations with
phase-specific one-time initialization.

`StaticsProtocolPlan` is the single selector-to-phase source for both paths:

- `DeployStaticsPhaseOne` installs the initial cut;
- `DeployStaticsPhases` deploys and prepares the Phase 2, 3, and 4 deltas; and
- the fresh full-stack launcher concatenates those same four cuts instead of maintaining a second
  handwritten full manifest.

The complete plan contains 440 selectors. CI deploys Phase 1, applies the Safe
configuration and later timelocked selector batches to the same Diamond, and
compares every final selector and implementation runtime hash with a
fresh full deployment. A selector addition or reassignment must therefore update the canonical
phase plan; the staged and fresh paths cannot silently diverge.

The standalone Genesis launch is already deployed and remains outside this sequence. No phased
launcher redeploys, reconfigures, upgrades, or transfers ownership of a Genesis contract. Phase 2
only installs the Diamond-side integration surface and its initializer. Binding that surface uses
the existing split-governance handoff against the deployed Genesis contracts. On Robinhood
mainnet, the Phase 1 launcher requires the exact STATICS token, WETH, treasury, and token runtime
hashes recorded by the Genesis deployment manifest. It also verifies the canonical WETH proxy,
implementation, ProxyAdmin, ProxyAdmin owner, owner implementation, and admin backlink against the
Robinhood manifest, so it cannot create a Diamond that the later handoff cannot bind.

## Phase 1: arbitrary hooked pairs and STATICS staking

Phase 1 installs 35 facets and 229 selectors for:

- the Diamond cut, loupe, ownership, and timelocked governance kernel;
- general Uniswap v4 pools between compatible ERC-20s or native ETH and an ERC-20 using the reusable
  `StaticsSwapFeeHook`;
- governed bilateral hook fees, creator revenue, treasury accounting, global STATICS-staker
  rewards, a governed non-swap staker/treasury revenue share, swap-time staker entitlement, claim-backed POL inventory, permissionless tipped revenue
  settlement, and custody-constrained managed POL portfolios outside the swap path;
- PositionNFT creation, ownership, transfer, closure, and the global STATICS staking and reward
  opt-in lifecycle;
- bounded public PositionNFT valuation views for stake, reward assets and claimables, gauge
  allocations, managed LP ranges and rewards, and uncollected native LP fees, plus governed
  ERC-2981 royalty signaling that never taxes raw ERC-721 transfers;
- public-pool PositionNFT range gauges with reserved protocol STATICS slot 0, four independent
  directly funded reward slots, swap-synchronized range accounting, claims, explicit forfeiture,
  and principal-first exit;
- creator-selected per-slot splits of future direct funding between active-range LPs and all valid
  PoolId allocators, with funder-side share protection, continuous indexes, persistent claims, and
  ineligibility cutoffs;
- a permissionlessly funded protocol STATICS reserve, persistent raw-stake PoolId allocations,
  configurable allocation cooldowns, anchored weekly budgets, continuous pro-rata routing, bounded
  lazy catch-up, and unused slot-0 recycling,
  as specified in the [continuous gauge incentives ADR](./weekly-protocol-gauge-incentives.md);
- a permanent compact hook callback and canonical per-PoolId market counters that separate external
  permissioned volume from internal fee normalization, as specified in the
  [market tape ADR](./statics-market-tape.md);
- a Diamond-bound `StaticsLiquidityManager` that holds managed Uniswap v4 position NFTs and whose
  Diamond, PoolManager, PositionManager, and Permit2 bindings are immutable;
- atomic typed reward batches across global staking, LP gauge/LP bribes, and allocator bribes,
  bounded to 16 claim groups and 64 asset/slot entries;
- the custody views and treasury configuration needed by those installed paths; and
- global and PoolId-local swap stops plus staking and liquidity ingress pauses;
- a separate permissioned v4 hook, creator-selected venue controllers, trusted swap and liquidity
  periphery, non-transferable approved-LP positions, and PoolId-local SLA economics;
- creator-authorized, timelocked controller replacement that installs a compatible halted
  controller without consulting the old provider or changing the PoolId;
- a guardian-add/timelock-remove reward-restriction policy that preserves existing claims; and
- permissioned output-fee routing with no POL: rewardable pairs default to 80% creator, 10%
  treasury, and 10% STATICS stakers, while a pair with two restricted currencies routes 80% to the
  creator and 20% to treasury with no reward liability. Gross-output fees round up, matching the
  public hook so every positive output and positive configured fee produces a nonzero charge.

It omits every basket, self-secured-credit, flash-loan, Genesis-integration, Dollar, Morpho,
and borrow-to-liquidity selector. It does not advertise a protocol
interface unless that interface's complete selector set is installed.

The initial phase launcher deploys 37 contracts: 30 facet implementations, `StaticsPhaseOneInit`,
`StaticsDiamond`, `StaticsTimelock`, `StaticsSwapFeeHook`,
`StaticsPermissionedSwapFeeHook`, `StaticsLiquidityManager`, and
`DefaultVenueControllerFactory`. A separate exact-0.8.26
periphery script deploys `StaticsPermissionedRouter`, `StaticsPermissionedPositionManager`, and its
companion `PermissionedPositionClaims`. It reuses the chain's PoolManager, quoter, Permit2, WETH,
and deployed STATICS token. Uniswap v4 pools are PoolManager state, not separately deployed pool
contracts.

The deployment signer temporarily owns the Diamond while its nine-call Phase 1 configuration sequence binds both PoolManager/hook paths,
installs the public liquidity manager, trusts the exact-input permissioned router,
non-transferable position manager, and quoter, sets the bounded public-pool revenue maintenance tip,
and configures the managed-POL operator and creator activation fee. Every
Phase 1 selector route and compiled facet runtime is verified before configuration. The ceremony also
binds the Diamond runtime hash, active phase, initialized guardian, treasury, staking token, creation
fees, weekly reserve-release rate, and complete Phase 1 ERC-165 interface set. Dependency runtime
and immutable checks cover the canonical PositionManager and Permit2 bindings, the public manager's
four immutable bindings, the permissioned claims companion, and the permissioned position manager's
canonical WETH binding. The general-pool creation fee starts at zero, keeping creation owner-only
while the deployment signer creates and verifies the four approved Native ETH/USDG,
STATICS/USDG, STATICS/NVDA, and NVDA/USDG pools with explicit
opening prices and mainnet tick spacings of 1, 10, 200, and 1, respectively.
Each pool has a pinned hook-fee override so
later changes to the global default cannot change its launch fee. The signer
sets STATICS/USDG to 200 LP pips plus 1,400 input and 1,400 output hook pips,
giving a nominal 0.30% combined fee while leaving most of the fee adjustable
through owner-controlled hook rates after launch. The LP fee is fixed by its
PoolKey; changing it creates a different pool. The signer then enables the
0.01 ETH public creation fee and transfers Diamond ownership to the governance
Safe. Permissioned creation is always owner executed and requires exact creator
EIP-712 or ERC-1271 authorization. Any initial permissioned pool is created by the Safe.
The Safe transfers Diamond ownership to the timelock only afterward. Later public
pool creation remains direct and fee-paid; owner-only actions, including permissioned pool creation,
use the timelock.

## Phase 2: baskets, conversion, credit, flash composition, and Genesis integration

The production release installs 365 selectors across 52 facets, including
seven basket conversion selectors, three quote-asset credit selectors, and two
selectors for the basket credit fee allocation.
The basket foundation and both conversion facets enter the Diamond through one
governed cut. The cut enables the following operations.

- basket creation, mint, redemption, views, wallet holder rewards, quarantine, and decommissioning
- [conversion markets](./basket-conversion.md) for USDG-funded buys and sells of supported unseeded baskets
- self-secured borrowing, repayment, extension, recovery, and borrow-to-liquidity, with USDG settlement
  available for borrowing, repayment, and extension
- basket and single-asset flash loans and their dedicated callbacks
- canonical basket pools, basket launch liquidity, liquidity unwind, and basket fee allocation
  through the Phase 1 liquidity manager
- the Diamond-side Genesis Operator linkage, reward, transition, and recovery surface

For a newly staged Diamond, `DeployStaticsPhases.runPhaseTwo` builds the timelock batch from
the canonical selector plan and deploys the basket hook, token factory, and conversion
periphery. For the original deployed Diamond, use the historical Phase 1 verification inputs and
`PrepareStaticsPublicHookUpgrade.buildCombined` to prepare the owner cut. This cut includes the
facet replacements required by the release and preserves the existing selector surface.

The initializer sets both basket creation and shared pool registration fees to zero for the
governance-only rollout. This also makes ordinary protocol pool creation owner-only while its
shared fee remains zero. Governance prepares each basket ERC-20 separately, verifies it,
finalizes it with zero seed and POL disabled, registers its USDG conversion market and authorizes
the zap for that basket. Genesis binding remains a separate ordered handoff because the deployed
Genesis system and the Diamond can have different governance authorities. Preparation verifies
the earlier runtime bindings and the combined release preflight checks the installed selectors,
interfaces and USDG-funded round trip.

## Phase 3: Statics Dollar

Phase 3 adds 58 selectors. The base plan reaches 413 selectors across 55 facets.
A Diamond with conversion reaches 417 selectors across 56 facets. It adds Dollar custody,
Risk Share staking and incentives, fee routing, the pairing vault, the Dollar gateway, and series
migration.

The phase deploys:

- five Dollar periphery facet implementations and `StaticsPhaseThreeInit`;
- the eleven-facet `StaticsDollarCoreDiamond` implementation set and `CoreInit`;
- `StaticsDollarCoreDiamond`, `StaticsDollar`, and `StaticsDollarRiskShares`; and
- the production `ChainlinkUsdOracle` for the initial collateral profile.

That is 22 contracts. The core remains a separate custody and solvency boundary. Its explicit
bootstrap authority is the Statics timelock for this staged path, so the Phase 3 timelock batch can
atomically install and initialize the periphery before finalizing the core-to-Diamond binding.

## Phase 4: Morpho

Phase 4 adds 27 selectors. The base plan reaches 440 selectors across 60 facets.
A Diamond with conversion reaches 444 selectors across 61 facets. The phase installs the remaining
Position portfolio view plus Morpho administration, actions, settlement, recovery, and views.

The phase deploys five Morpho facet implementations and `StaticsPhaseFourInit`: six contracts.
`StaticsMorphoAccount` contracts remain deterministic, per-Position deployments created only when
a Position first uses Morpho. Morpho markets are state in the existing Morpho deployment, not new
Statics contracts.

After the selector batch, the existing Morpho ceremony initializes the external Morpho/USDstx
binding, creates or verifies the staked-STATICS market, and registers it through the timelock. Oracle,
liquidation, market, and account-recovery assumptions remain a distinct Phase 4 audit boundary.

Before preparing the Phase 4 cut, the launcher also revalidates the complete 95-selector Dollar
Core manifest, all eleven Core facet runtimes, shared timelock ownership, completed bootstrap, and
Core/periphery/token bindings.

## Transition and drift rules

Every transition must:

1. start from the exact cumulative selector set for the preceding phase and the exact
   `StaticsTimelock` runtime;
2. require every earlier facet's current compiled runtime and reuse the already deployed shared
   facet addresses;
3. add only the selectors assigned to the next phase by `StaticsProtocolPlan`;
4. execute the phase-specific initializer atomically with the cut;
5. reject skipped phases and initializer replay through namespaced phase state;
6. advertise ERC-165 protocol interfaces only after every selector in that interface is present;
7. prove all callback dependencies of newly reachable paths are installed; and
8. record facet, initializer, dependency, selector, calldata, and runtime hashes in the deployment
   artifact used for review and execution.

The full-stack launcher remains a fresh-deployment regression and local-development option. It is
not the upgrade procedure for a live phased Diamond, but it consumes the exact same canonical
phase cuts. Future source changes that alter an already deployed phase require an explicit reviewed
replacement cut; later activation scripts fail closed on an unexpected earlier runtime.

## Audit boundary

Phase 1's review surface covers its 229 reachable selectors, facet paths and shared
libraries, Diamond kernel and initializer, timelock, both hooks, permissioned periphery and claims,
venue controller, public range-gauge accounting and custody, the liquidity manager,
managed-POL custody and lifecycle, and deployment ceremonies. Each later audit covers its
selector and contract delta plus every new interaction with the cumulative installed surface.
Preparing all phases now prevents tooling drift; it does not collapse the four audit scopes into one
launch decision.

The launch does not add TVL, per-pool volume, position-notional, or pool-count caps. Accepted
controls are a nonzero public creation fee, timelocked changes, guardian stops, exact runtime manifests,
public monitoring, and phase-specific audits.

Public range-gauge synchronization has boundary-linear gas cost. A wide swap across a densely
populated managed span may need to be split into smaller price movements to remain below transaction
or block gas limits. Phase 1 deliberately does not impose a fixed distinct-boundary cap because an
early caller could consume the cap and deny later gauge participation. Boundary density and assigned
reward-slot count are therefore explicit pool availability and monitoring inputs.

## Authority and emergency controls

The deployment signer owns `StaticsDiamond` during initial Phase 1 configuration,
then transfers ownership to the governance Safe. At least one public pool is created
and verified before the Safe transfers ownership to `StaticsTimelock`. Public pool
creation is fee-paid and permissionless; permissioned pool creation remains owner-only.
The Safe is the
timelock proposer; execution is open only
after the delay, and the guardian is an additional canceller. The guardian can pause new staking or
liquidity actions and stop all protocol-pool swaps or quarantine one PoolId. Only the timelock can
restore paths, change configuration, or cut facets.

Unstaking, reward claims, reward opt-out, and Position closure remain available during a staking
ingress pause. The governance Safe and guardian may be the same address, but separate authorities
provide stronger veto independence.

No transaction or production deployment is authorized by this ADR or its implementation.

## Adding batch claims to an existing Phase 1 Diamond

Deploy the release `BatchRewardsFacet`, `GlobalRewardsFacet`,
`RangeGaugeLivenessFacet` and `GaugeIncentiveFacet`, then use
`PrepareStaticsBatchRewardsUpgrade.buildTimelockCalldata(diamond, batch, global,
lp, allocator, salt)` for a Diamond without either batch interface. The original
two-address preparation overload remains usable when the currently installed
claim facets already match this release's runtimes.

For a Diamond with the existing batch selectors installed, use
`PrepareStaticsAggregatedRewardsUpgrade.buildAggregatedTimelockCalldata(diamond,
batch, global, lp, allocator, salt)`. It replaces the complete selector sets of
the three claim facets and the existing batch facet, adds the aggregated selector,
and registers both interface IDs in one atomic `diamondCut` initializer. The
aggregate interface is separate; the original interface and selectors remain
unchanged. Compatible claim facets already at their target addresses need no
replacement. No reward-state migration is required.

Both preparation scripts are read-only. They validate compiled replacement
runtime hashes, complete current selector ownership, required claim/cut/interface
routes, selector collisions, and the exact `StaticsTimelock` owner. Incomplete
or mixed-owner configurations fail before producing a payload. `run()` reads
`STATICS_DIAMOND`, `STATICS_BATCH_REWARDS_FACET`, `STATICS_GLOBAL_REWARDS_FACET`,
`STATICS_RANGE_GAUGE_LIVENESS_FACET` and `STATICS_GAUGE_INCENTIVE_FACET`.
Schedule and execute the prepared operation using the existing governance
ceremony and current delay.

The batch implementation delegates only typed calls to registered claim routes.
It preserves the caller and shared claim guards; all claims revert together on
any failure. Existing bounded catch-up remains a prerequisite when needed.
Aggregated mode additionally requires every claim entry to acknowledge the
active caller, receiver and dispatch, then flushes exact payouts under the shared
guard. An old claim implementation cannot silently bypass aggregation. Fresh
Phase 1 and cumulative deployments install the compatible facets, all three
batch selectors and both interfaces together.
