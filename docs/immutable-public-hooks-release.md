# Immutable public hook release

This release replaces Phase 1 facet implementations and installs the combined
Phase 2 restricted-basket and conversion selector set. Dollar and Morpho selectors remain absent.
It introduces no launchpad, campaign, procurement, bootstrap zap, or auction API.
Phase 2 installs the shared distributor registry with no initial approvals.
Morpho uses explicit distributor approval in its later configuration batch;
this release does not initialize or activate Morpho.
Phase 1 General pools keep their deployed `StaticsSwapFeeHook` (V1).
The cut selects `StaticsSwapFeeHookV2` for new General pools and
`StaticsBasketHook` for Basket pools. No V1 address changes.
The production Diamond, PoolManager, existing PoolKeys and position bindings remain
in place. A zero common pool creation fee continues to mean owner-only creation.

The implementation decision record is
[immutable-public-pool-hooks.md](adr/immutable-public-pool-hooks.md).

## Verify the original General hook

On Robinhood Mainnet (chain 4663), V1 is
`0x2a8dfc6608dd8cc8dcb385f8876947f181c1d0ec`. Its full runtime is 17,113 bytes
and its Keccak-256 hash is
`0x0d8936534fc529c3dea8271e526b8a9eeff4db92b6997d51c77198b8060d0ec3`.
Check that identity before and after the upgrade. Existing positions and
pre-upgrade staker liabilities still depend on V1.

The [historical source revision](https://github.com/EqualFiLabs/statics/tree/42fc9a1829cc00543eca50b78750fa391960c5d7)
and its pinned dependencies contain the original source inputs. Keep the
original compiler input and deployment artifacts for historical verification.
The deployed V1 predates the IPFS metadata requirement. Current builds retain
IPFS metadata and therefore have a different trailer. Compare the executable
bytes using the compiler's immutable references, and check the entire deployed
runtime against the recorded hash on the fork. Never use a fresh V1 build as
the expected full runtime of the historical deployment.

## Local qualification

```sh
forge test --match-path 'test/liquidity/ModularPublicHooks.t.sol' -vv
forge test --match-path 'test/liquidity/PreparedBasketCreation.t.sol' -vv
forge test --match-path 'test/range/RestrictedRangeGauge.t.sol' -vv
forge test --match-path 'test/invariant/RestrictedSettlementInvariant.t.sol' -vv
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s scripts/public-hooks -p 'test_*.py' -v
```

The opt-in fork test reads the canonical private RPC environment and never
broadcasts. All deployments, staking, pool actions and the cut execute in the
local Foundry EVM. Its fixture pins chain 4663 at block 88,780,151, 32 facet
runtime hashes and 226 selectors. The pool inventory labels originated at block
88,740,831; actual pool views and liabilities are read again at the fork block.
No CreateX bytecode is etched in the fork test.

```sh
set -a
. /home/hooftly/.openclaw/workspace/.rpc
set +a
STATICS_PUBLIC_HOOK_FORK=true forge test --match-path test/deployment/ImmutablePublicHookUpgradeFork.t.sol -vv
```

The ordinary test command skips the opt-in fork. A skip is not evidence of a
passing fork. Local tests/review do not replace the repository's CI, static
analysis, remote formal gates, independent security review, or live qualification.

## Freeze before any deployment

Commit the entire reviewed candidate, then run:

```sh
set -a
. /home/hooftly/.openclaw/workspace/.rpc
set +a
python3 scripts/basket-conversion/release.py .tooling/basket-conversion/REVIEWED_COMMIT
```

The destination must not exist. The tool builds with isolated output, cache and
build-info directories; it does not clean or overwrite existing deployment
artifacts. It records the exact commit, Foundry/dependency revisions, full Standard
JSON input, compiler metadata, constructor ABI, immutable-reference locations,
creation/runtime hashes, selector method identifiers and content digests. The
manifest's `releaseId` is its canonical SHA-256 content identity. Every checked
runtime fits EIP-170, deployment initcode fits EIP-3860 including constructor
arguments, and the token factory embeds the exact IPFS-bearing restricted-token
creation code.

The release first runs the original pinned Forge regression against all six
legacy V1 pools. It preserves the standalone 50-facet, 353-selector simulation,
including historical WETH funding, interleaved V1 and V2 swaps, reward and POL
settlement, and managed LP exits. The release retains its exact deployments,
constructor arguments, initcode, runtime bytes, and simulated Safe transaction
in `dry-run.json` and `simulated-contracts.json`.

The combined cut runs in two isolated Anvil forks on Robinhood chain 4663. The
historical pin comes from `test/fixtures/immutable-hooks-phase-one.json`; the
second run uses block 142,633,219 and hash
`0x90da852b7c754c9acdb4cb82a615ead5c1026361659aee5469b16f652898eeca`.
The release runs the General-version and reward-source Foundry suites at both
pins and requires every named case to pass. The basket-conversion entry point
also requires the independent pinned conversion, deep-route, wallet round-trip,
and original-Diamond upgrade receipt gates.

The persistent rehearsal uses real Safe approvals and `execTransaction` to
execute the same combined cut at each pin. Before retrying a late-reverting
batch, it checks that the Diamond, all six legacy registrations, and V1, V2 and
Basket fee policies, PoolManager claim balances and unfunded liabilities match
their pre-cut state. The clean retry must install 51 facets and 359 selectors and
preserve the V1 registrations and accounting. The release compares deployed
runtimes, immutable bindings and selector destinations with the frozen build on
both forks. `combined-contracts-historical.json` and
`combined-contracts-recent.json` record the verified selector inventories;
production preflight requires matching inventories.

Each Anvil fork opens a stake and LP leg before the cut, then creates a V2
market with a V1 market's currencies, LP fee and tick spacing and checks that the
two PoolIds retain their original hook bindings. It also exercises two further
V2 markets, prepared restricted baskets, an independent basket/basket market,
and a first bounded WETH-to-basket-to-WETH round trip with no seeded liquidity
in the conversion market. Reward funding must redeem the historical V1 source,
both V2 native sources and the Basket WETH source in order. The mined source
and funding events, PoolManager claims, Diamond WETH balance, and fee reserves
must reconcile exactly. The lifecycle includes wallet lending and rewards,
distributor transfers, allowance checks, budget replay, managed LP exits, basket
retirement and unwind.
The second basket proves distributor approval applies to tokens created after
that approval and that revocation applies to both tokens.

The same run creates a maximum-size 16-asset basket and completes token preparation,
single-transaction finalization, minting, a canonical swap, retirement, redemption, POL
closure and all 16 unwinds. A second maximum basket uses prepared batches of four, six, and six pools.
The Phase 2 cut, preparation, each batch, mint, redemption, first
POL-close and unwind are submitted with a 16,777,216 gas limit. Atomic finalization
is qualified against the target chain's observed transaction cap and is not
Ethereum-compatible. All measured receipts must retain at least 1,000 basis points of effective transaction gas
headroom. The observed chain transaction cap and target/local block limits bound
all requests; oversized local transaction ceilings are rejected. The gate
recomputes that headroom and binds every measurement to the mandatory transaction
evidence. The real-PoolManager invariant suite separately randomizes restricted
token swaps, liquidity, policy, fee settlement and distributor changes while
checking zero residual settlement budgets, claim solvency, immutable bindings,
and approved-spender rejection.

Each mandatory case is tied to its caller, full calldata, receipt, block, and
call trace. Rejection cases require the exact EVM error and matching financial
snapshots. The gate rejects a skipped case, a failed child counted as success,
a child rolled back only by its parent counted as a rejection, duplicate call
evidence, missing view status or missing receipt status. The Phase 2 run must
finish before release freezing succeeds. The original 23 Phase 1 scenarios stay
available through `scripts/phase-one-rehearsal/run-all.sh`; their source-signature
coverage report is now replaced by observed call and trace evidence.

Later Morpho activation is exercised after a Phase 2 snapshot, then the fork
returns to that snapshot before basket retirement. This separate local
experiment adds the Morpho selectors, deploys the pinned upstream Morpho
implementation, and tests staked-STATICS collateral, liquidation, direct top-up,
restored health, surplus withdrawal and rewards.
It then changes the market from `Active` to `ExitOnly`, proves new collateral and
new borrowing are blocked, and proves repayment, recall, liquidation, loss
and synchronization remain available.
It uses WETH as a local loan asset and a controllable test oracle; it does not
qualify production Morpho market parameters or authorize activation. A Phase 2
release leaves these selectors absent and the distributor registry empty until
configured explicitly.

Run the Cast/Anvil rehearsal alone with `scripts/phase-two-rehearsal/run-all.sh`.
It defaults to the original fixture. To replay another reviewed block, set both
`STATICS_REHEARSAL_FORK_BLOCK` and `STATICS_REHEARSAL_FORK_HASH`. The runner
checks the upstream and local hashes and writes ignored, timestamped evidence
under `artifacts/phase-two-rehearsal`. The full release gate requires both fixed
pins and validates every required case against the independently reproduced
frozen bytecode. The compiler uses IPFS
metadata, and historical artifacts are preserved.

The new deployment roots pin Solidity 0.8.33, Cancun, optimizer 200 and IPFS
metadata, without IR. The isolated release build explicitly uses IPFS for all
release artifacts, matching the typed dry run's importer profile. For previously
deployed contracts, use the exact release commit and frozen Standard JSON input
recorded in the release evidence. Rebuilt source can produce
a different embedded IPFS hash after even an ABI naming or interface-only edit.
The release gate compares the restricted-token creation code embedded in the
factory runtime against the independently reproduced token artifact. Select artifacts by metadata and
compilation target; a historical flat `out/<name>.sol` file can be stale when
Foundry emits a newer profile under a nested path.

The report's addresses and constructor bindings belong to the local simulation.
Its mock assets and impersonated Safe owner exercise the upgrade and value flows;
they are not production deployment predictions or an executable production Safe
payload. Actual deployment addresses depend on the authorized deployer and its
nonces. Rehearse that exact transaction sequence and pool configuration before
execution, using these frozen artifacts. Attach its addresses, bindings and
eventual explorer receipts to the release; the live deployment field remains
`TO_FILL_AFTER_DEPLOYMENT` until execution.

## Prepare the upgrade

1. Deploy the reviewed Phase 1/2 facets, mined General V2 and Basket hooks,
   `StaticsBasketTokenFactory`, a new restricted-aware `StaticsLiquidityManager`,
   and the release initializer, only after explicit deployment
   authorization. Retain V1. For the staged cut, both new hooks take the
   PoolManager, Diamond, zero input rate, zero output rate and V1 WETH address.
   The initializer copies the live fee policy when the cut executes.
   Mine each new hook's salt using its exact creation code,
   constructor arguments and deployer. Check the required v4 permission bits,
   Diamond, PoolManager and WETH bindings. Validate live code against the frozen
   artifacts and constructor arguments, verify the token creation code embedded in the factory runtime, and
   require the explorer to report a full source match for each new hook before
   approving the cut.
2. The replacement manager must bind the same Diamond, PoolManager, PositionManager
   and Permit2 as the existing manager. Existing user/POL legs keep their stored
   manager; new positions use the replacement. Leaving the old manager selected
   would break restricted-token settlement.
3. Review every current destination/code hash, fees, liquidity bindings, all legacy
   pools, policy settings, custody and liabilities immediately before payload preparation.
4. Call `PrepareStaticsPublicHookUpgrade.buildCombined(configuration, parts)` or
   `buildSafeJson(configuration, parts)` with the deployed conversion facet in `parts`. The latter produces a Safe Transaction
   Builder import containing the exact cut. The builder rejects missing old
   selectors, empty facets, and an incorrect initializer runtime. **The provided facet and
   manager addresses still require comparison with the frozen release artifacts.**
5. Review the resulting Add/Replace selectors and initializer input locally. The
   initializer advances Phase 1 to Phase 2 once. Review the General V2 address,
   Basket hook, token factory, manager, basket fee and flash fee in that order.
   Verify V1 remains the source of unqueued pre-upgrade rewards. No selector removals or Dollar/Morpho
   initialization are performed.
6. Source verification and Safe approval are separate from transaction execution.

The builder does not broadcast. It does not claim an independently audited or
production-approved upgrade. Safe addresses and transaction payloads are produced
from actual deployed candidates, never invented for a planning document.

## Rehearse the exact production inputs

After every production candidate has been deployed and the final Safe JSON and
pool/basket smoke payloads have been reviewed, run the current-head production
preflight described in `scripts/phase-two-rehearsal/README.md`. It forks the then
current production block, validates every direct creation transaction, constructor
encoding, runtime, immutable binding and factory-embedded token creation code against the frozen
release and executes the exact Safe cut.
It recomputes the release and artifact digests, requires the full cut to reproduce
the frozen selector-to-facet deployment-address inventory, and binds the initializer
to General V2, the Basket hook, token factory, manager, zero basket fee and
five-basis-point flash fee.
The candidate records V1 under `policy.generalHook` and the newly deployed
General hook under `contracts.generalHookV2`. Compare V1's WETH, default rates
and fee allocations with the frozen policy at the cut. Confirm V1 is unchanged,
V2 inherits the General rates and allocation, and the Basket hook inherits
the default rates and Basket allocation. The new General smoke pool must bind V2.
It then requires a real General pool creation and swap plus prepared-token deployment,
finalization, mint and swap using the supplied production calldata. Post-cut state
must contain 51 facets and 359 selectors and point to the reviewed General and Basket hooks,
token factory and liquidity manager while retaining the same owner, zero General and basket creation
fees, Phase 2 state, flash fee, every Phase 1 and Phase 2 interface, and no Phase 3
or Morpho interface. Mandatory smoke actions must succeed. The smoke file freezes
the created pool, its configured hook, basket and token identities; the runner derives the required
calls and views from those identities, decodes the resulting protocol state, and
requires canonical PoolManager `Swap` events with nonzero value for both exact pool
IDs. Token-factory and Diamond events must thread the exact General pool,
preparation ID, staged token, finalized basket and pool, and nonzero mint
through the mandatory lifecycle order. Self-declared substitute targets or selectors
cannot qualify the lifecycle.

This current-head run does not replace the pinned historical qualification. The
pinned run makes the release reproducible; the current-head run detects production
state changes and mistakes in the exact deployment, Safe, and launch inputs. Do not
submit the Safe transaction unless both have passing evidence. Regenerate the Safe
and rerun the current-head preflight whenever the candidate deployment or production
smoke input changes.

## Prepare and qualify new identities

Deploy and fully verify General V2 and the Basket hook before the Diamond cut.
After the upgrade, each new General pool uses the shared V2 address. A new
pool with the same currencies, tick spacing and LP fee as an existing V1 pool
will have a different PoolId. Basket preparation
deploys only the deterministic restricted-token identity. The Diamond records its
creator and a hash of the complete basket configuration and launch terms, including
the deadline; the factory keeps no reservation or intent registry.

General creation deploys and initializes an unfunded pool. Keep admission owner-only,
verify that address and its exact binding, then qualify liquidity, swaps, MarketTape,
gauges, POL, revenue and claims before production funding.

Prepared baskets support a separate boundary:

1. `prepareBasketToken` deploys the token and records its creator and launch terms,
   with zero supply and no pool
   initialization, constituent transfer or POL seeding. Restricted identity is
   registered immediately, preventing a staged token from entering the General
   path. Unfinalized basket identity is rejected by mint/market creation.
2. Verify the deployed token address and binding against this release.
3. `createBasketPrepared` finalizes that token, registers each PoolId on the Basket
   hook, initializes canonical pools and funds creator-backed launch liquidity.
   Execution rechecks admission,
   authority, configuration and deadline. An expired deployment may leave a gap
   in basket IDs; neither its identity nor salt is reused.

Changing the creator's basket configuration or launch terms invalidates finalization.
Unrelated administrative changes do not invalidate preparation. A valid
signature or prepared salt never bypasses a zero-fee owner-only gate. Only a
separately authorized positive common fee enables public creation later.

## Source verification confirmation

The pre-deployment gate must pass before deployment authorization. It recompiles
frozen full Standard JSON input with the pinned compiler and requires exact
creation bytecode, runtime template, immutable-reference locations and metadata.
It also verifies the IPFS-bearing token-factory child code and deployment size
limits. Failure produces no approved release manifest. Use only this frozen
artifact and exact constructor encoding for deployment; do not rebuild from a
mutable checkout during submission.

For each new hook, submit its preserved Standard JSON input and
constructor arguments to the explorer. Confirm a full match for the exact compiler,
constructor arguments and runtime before authorizing the Diamond cut. A partial
match or missing status is a release failure requiring investigation of the
deployed artifact and input. This confirmation does not replace or defer the
pre-deployment checks.

References: [Foundry compiler configuration](https://getfoundry.sh/reference/config/solidity-compiler),
[Blockscout contract verification API](https://docs.blockscout.com/devs/apis/rpc/contract).
