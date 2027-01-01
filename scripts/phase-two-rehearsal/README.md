# Phase 2 Cast/Anvil rehearsal

## Clean checkout setup

Check out the exact combined release candidate commit and keep the working tree
clean. Install Bash, Git, tmux, jq, bc, Python 3.11 or newer with `venv`, and the
Foundry release pinned in [`.foundry-version`](../../.foundry-version). `forge`,
`cast` and `anvil` must all match that pin. With Foundryup installed, run
`foundryup --install "$(cat .foundry-version)"` from the repository root.

Initialize the public Solidity dependencies at the checkout's gitlink revisions.

```sh
git submodule update --init \
  lib/createx lib/forge-std lib/halmos-cheatcodes lib/openzeppelin-contracts \
  lib/openzeppelin-contracts-upgradeable lib/v4-periphery verification/morpho/vendor/morpho-blue
git -C lib/v4-periphery submodule update --init lib/v4-core lib/permit2
git -C lib/v4-periphery/lib/v4-core submodule update --init lib/openzeppelin-contracts lib/solmate

python3 -m venv .tooling/rehearsal-venv
. .tooling/rehearsal-venv/bin/activate
python3 -m pip install eth-abi==5.2.0 eth-utils==6.0.0 pycryptodome==3.23.0 requests==2.32.3
```

Foundry may download the Solidity compilers required by the candidate and its
pinned dependencies, including 0.8.33, 0.8.26 and 0.8.19. Independent artifact
reproduction uses native solc `0.8.33+commit.64118f21`. Set `STATICS_SOLC` to that
binary if it is installed outside Foundry's usual compiler cache.

## Run the combined rehearsal

Export `ROBINHOOD_MAINNET` in the invoking shell with an RPC URL that can read
state at the requested block. Keep Python assertions enabled and reserve a free
local port. The default is `18545`. If it is in use, set
`STATICS_REHEARSAL_RPC_URL` to `http://127.0.0.1:<free-port>`.

```sh
scripts/phase-two-rehearsal/run-all.sh
```

An optional argument selects an unused directory under `.tooling/basket-conversion`
for the release bundle. By default the runner chooses a new directory there. Only
reads go to the upstream RPC. The release gate stops its Anvil after collecting
the local evidence and retains the ignored artifacts for inspection.

The runner reads the latest Robinhood mainnet block once, records the number
and hash in `fork.json`, and starts one local Anvil at that block. It verifies
chain 4663 and the exact block hash upstream and locally. For a replay, supply
both values from an earlier run and use a new evidence directory.

```sh
STATICS_REHEARSAL_FORK_BLOCK=$(jq -er .forkBlock "$previous/fork.json") \
STATICS_REHEARSAL_FORK_HASH=$(jq -er .forkBlockHash "$previous/fork.json") \
scripts/phase-two-rehearsal/run-all.sh
```

Foundry deploys candidate components on the fork. Cast handles setup transfers,
reads and ABI encoding. The Python drivers submit transactions with
`eth_sendTransaction` to local Anvil and check mined receipts and traces.
The existing Safe executes the upgrade on the deployed Diamond. The rollback
case first checks that a rejected batch preserves state. Only the clean retry
installs the combined cut. There is no replacement Diamond.

The first post-upgrade lifecycle compares a WETH/STATICS General V2 pool quote
with the paid creation and initialized pool. A holder stakes STATICS, allocates
gauge weight and provides managed liquidity. Swaps accrue fees before an
approved operator transfers the funded PositionNFT. The runner checks both
owners' balances and portfolio pages, approval clearance, active legs, reward
previews, LP custody and creator authority across the transfer. The PositionNFT
represents staked STATICS and managed liquidity. BasketToken holder rewards
continue to use wallet balances.

The guardian and Safe exercise pause, quarantine and recovery controls while
the position is live. The Safe changes and restores fee settings for both
General hook versions. Swaps on V2 check rate overrides, capped and zero POL
shares, restricted rewards, and resumed accrual. The runner compares each
fee split with wallet movements, hook balances and the Diamond books.
A late stake receives none of the earlier fees. Settlement reconciles the
caller's maintenance tip, creator and Treasury balances, and reward custody.
The new owner collects LP fees, changes liquidity, exits and claims. A separate
withdrawal during a reward restriction must return the principal and preserve
existing liabilities.

The same sequence opens an ETH/STATICS market on General V2. It checks native
swap and LP refunds after gas, attaches a position minted through the deployed
v4 PositionManager, and rebalances both managed and protocol-owned liquidity.
Native POL stays in ETH until settlement. Native staker and Treasury payouts
use WETH. The runner checks the combined reward payment and reserves at exit.

For the permissioned market the runner checks the deployed controller factory
runtime and reads the installed periphery from the Diamond. Disposable Anvil
actors authorize the venue and new terms. The runner checks creator handover,
controller replacement, swaps, halt, unwind and payments after retirement.
The Safe changes Treasury and periphery settings only after all markets finish.

One snapshot isolates this sequence, including its time advances and governance
changes. The receipt journal survives restoration. Qualification requires
ordered successful lifecycle receipts after the same post-upgrade checkpoint
used by the wallet cases.

The wallet cases branch from the mined post-upgrade state before the first
ordinary basket launch. Each branch must restore its starting block. They
create baskets and fund accounts through transactions, including two controlled
constituent tokens for transfer and payout behavior. On explicit replay at block 88,780,151 the
wallet setup adds liquidity to the existing QQQ pool using fork-local transfers
and a PoolManager deposit. The recorded opening depth and added amount keep this
scenario distinguishable from trading at the unmodified historical depth.

The USDG credit cases branch from that same mined checkpoint. Each basket
contains 1, 2, 4, 8, 12, or 16 assets. Ordinary v4 routes use the reviewed
Robinhood USDG pools. The one- and two-asset baskets include USDG itself, so
the receipts also cover zero-hop settlement. A four-asset branch deposits
real constituents into an additional v4 pool on the fork and uses the bridge in
committed buy and sell presets.

The three credit selectors run directly through the upgraded Diamond. The
rehearsal checks the mined gas, quote limits, actual payer debit and bounded USDG
allowance, balance and reserve changes, and rewards on pending and mature locked
shares. Cases pair quote borrowing with direct repayment and direct borrowing with
third-party quote repayment. They check partial payments and increases, selected
routes, aggregate wallet locks, and an insufficient released-backing consent
revert with a zero resulting lock. The four-asset branch reconciles independent
loans in both recovery orders, verifies the zero-burn second recovery, and checks
offsets, released-backing claims, permissionless lock refresh, and impaired-only
closure. Other cases cover quarantine, exit-only and impaired-asset repayment,
retired conversion markets, swap pauses, exhausted liquidity, and reverts after
preceding swaps. Qualification rechecks evidence on the original Diamond and requires the
post-upgrade checkpoint, transaction receipts, trace and accounting checks, and
per-selector gas maxima for each basket size. Each credit charge reconciles the
in-kind fee with the basket holder, STATICS staker and treasury reserves.
The four-asset branch stakes STATICS in two constituents before shares enter the
basket wallets. Opening views record the complete staking eligibility vector,
including any eligible stake already present on the target deployment. At least
one remaining constituent must establish the staker fallback independently.
The branch checks the 20% recovery
caller payment, and a mined STATICS-staker claim. The existing Safe changes and
restores the basket credit allocation with the global non-swap share set to zero.

Foundry reads the same post-cut local block for the conversion strategy tests
and matrix setup. The supplementary receipt matrix imports Foundry fixture
state for individual scenarios and rejects changes to deployed code. The
wallet walks, combined cut and main pool lifecycle use transaction setup.
Local snapshot restores isolate cases without starting another Anvil or
repeating the upgrade. The gate requires the conversion and wallet evidence
to agree on the post-upgrade block number and hash. The release has one
`combined-contracts.json` inventory and a single `rehearsal` entry in
`manifest.json`. Only the final manifest indicates that the entire run passed.

The combined cut setup funds ordinary local actors with real Genesis STATICS and WETH,
deploys Phase 2 candidates with the release compiler profile, and checks their
runtime and the basket-token creation code embedded in the factory. It then
executes the combined Safe upgrade with 54 facets and 371 selectors,
creates General pools on the new General V2 hook and baskets on the Basket
hook, tests the shared distributor registry and settlement boundaries, and
checks legacy and new accounting. The candidate export records `generalHook`
for V1 and `generalHookV2` for the new deployment. The rehearsal verifies the
pinned V1 runtime and preserves the legacy PoolKeys and managed LP legs. It also
creates a V2 pool using an existing V1 pool's trading parameters and checks that
both PoolIds retain their respective hook bindings. The late rollback compares
Diamond state and the V1, V2 and Basket fee policies, registrations and claim
books before the clean retry. Mixed-source funding reconciles the V1 and V2
native claims and Basket WETH claims against the same WETH book. A first bounded
conversion buy and sell checks the unseeded conversion market on that Diamond.
A separate later-activation branch exercises pinned upstream Morpho and is reverted before Phase 2
retirement.

The pinned run also creates a maximum 16-asset basket without POL or a seed,
with a 16,777,216 gas limit and at least 10% receipt-based headroom. It requires
zero supply, no backing debits and disabled POL in every new pool. Ordinary
minting and LP provision then enable swaps. Mandatory cases exercise exact paid
creator activation, unauthorized calls, wrong fees, replay, pool isolation,
prospective routing and settlement of both pre-activation Treasury and new POL.

The additional basket/basket market is created by a caller distinct from its
basket creators. Mandatory cases verify creator registration and claims, paid
POL authority, both fee legs in both swap directions and exact-output modes,
per-currency basket rewards, global reward funding without reindexing, and
backed payouts. Repeated revenue settlement cannot credit either basket twice.

The impairment scenario launches an unseeded two-asset basket, opens a native
loan, marks one constituent impaired, and freezes both its transfers and balance
queries. Mandatory mined cases prove owner authority, blocked mint and ordinary
redemption, minimum-output rollback, collateral locks, healthy-only repayment,
and healthy-only wallet exits. The release gate checks that repayment, exit,
and healthy reward claims leave the impaired token untouched. The impaired
reward credit and its reserve survive token freezes and healthy claims.

The seeded paths explicitly opt into POL. The pinned run creates a maximum
16-asset basket through the atomic path, then
prepares a second maximum basket and seeds it in batches of four, six, and six pools.
The Phase 2 cut, preparation, staged batches, mint, redemption, first POL close,
and unwind are submitted with a 16,777,216 gas limit. Atomic finalization is
qualified against the target chain's observed transaction cap; it is not treated
as Ethereum-compatible. The last staged batch activates the basket. A separate staged lifecycle exercises unauthorized
continuation, pending mint rejection, changed limits, completion and replay.
The atomic lifecycle also mints, swaps, retires, redeems, closes every POL position
and unwinds all constituents.

`chain-gas-policy.json` records the target's pinned ArbGasInfo maximum transaction
gas observation before Anvil starts. No sender may request more than that cap or
the applicable block limit. `gas-evidence.jsonl` binds measurements to mined
transactions, receipts and blocks; at least 1,000 basis points of headroom are
required against the minimum of the observed transaction cap, target/local block
limits and actual submitted gas limit. `STATICS_REHEARSAL_TRANSACTION_GAS` may
lower the sender ceiling; it cannot raise it above the observed target cap.

The later Morpho branch registers a staked-STATICS market and moves it from `Active` to
`ExitOnly`. It requires new collateral deployment and borrowing to revert, while
repayment, recall, liquidation, and loss synchronization
continue against the pinned upstream implementation.

`summary.json` and `later-morpho/summary.json` are written only after every
mandatory case passes. `case-evidence.jsonl` ties each named case to its receipt,
transaction, trace, and block; `case-requirements.json` records exact expected
calldata and error data. Failed runs retain their artifacts for diagnosis. Run
`python3 -m unittest discover -s test/rehearsal -v` for the offline corruption
tests. The gate compares the selector inventory against the frozen compiler
artifacts and binds wallet evidence to the cut transaction, the last
setup block and the original Diamond. The wallet cases have no standalone runner.

### Selector coverage

The format 3 release requires evidence for all 371 selectors on the original
Diamond after the Phase 2 cut. Qualification requires 367 successful selectors,
including 186 reads and 181 writes. Four one-time installers qualify through
mined rejections by the existing governance Safe after the integration is
already installed.

| Installer | Required exact revert |
| --- | --- |
| `installCanonicalPoolIntegration(address,address)` | `LiquidityIntegrationAlreadyInstalled()` |
| `installLiquidityManager(address)` | `LiquidityManagerAlreadyInstalled()` |
| `installPermissionedPoolIntegration(address,address,address,address)` | `PermissionedLiquidityIntegrationAlreadyInstalled()` |
| `installBasketHook(address,address)` | `BasketHookAlreadyInstalled()` |

Each rejection requires its named case, the mined Safe transaction and block,
dispatch through the installed facet, and identical before-and-after state.
The reported `revertOnly` count remains separate from successful execution.
Any other selector without a qualifying success blocks the release.

Run `scripts/phase-two-rehearsal/run-all.sh <new-evidence-directory>` with the
pinned RPC configuration described above. `selector-coverage.json` records the
installed signature, facet, address, ABI mutability and pre-cut origin for every
selector. A transaction example identifies its trace file, transaction and
block hashes, and nested path. A standalone call identifies the journal line
and block hash. Conversion paths are relative to the release directory. Other
paths are relative to the rehearsal run.

`selector-witnesses.json` freezes a selected qualification observation per
selector and one reverting frame for each selector reported as reverted.
The release requires 85 reverting signatures, including 84 writes. It
retains the prior 62 signatures and requires 23 additional writes across
flash loans, reward funding and claims, staking and
allocation, managed liquidity and POL, basket lifecycle, creator and controller
handover, Genesis, and PositionNFT transfers. The gate matches canonical
signatures and their installed facets. The four installer cases and the new
lifecycle failures require their exact named errors and scoped rollback. Witnesses share the underlying trace
when several selectors ran in the same transaction.
The release manifest binds both files and the installed inventory by SHA-256.
Production preflight rechecks the witnesses against the frozen ABI, original
Diamond and exact cut. Standalone reads decode against the frozen ABI. Mined
success requires dispatch to the installed facet and a successful transaction
and call ancestry. Earlier setup and installation calls remain separately
identified. `primarySuccessful` tracks the main and wallet lifecycles.
`successful` includes eligible conversion and later Morpho observations.

### Functional outcomes and formal specifications

`outcome-evidence.json` carries named main, wallet payout and quote-credit
outcomes from the same rehearsal. The release binds its digest and semantic
counts to the existing cut, fork pin and post-upgrade checkpoint. Production
preflight recomputes the digest and independently checks case identity,
canonical calldata, mined status, installed target where applicable, typed
revert data and rollback. The new negative main cases use exact error data and
case-specific state. Corrected operations are checked against the failed
call's position, pool, basket, or role as appropriate, with mined events and
payouts tied to the same lifecycle. Close, finalization, and repeated settlement
cases check the ordered effects of prerequisites and the outcome of a repeat
call. Wrapped swap rejections are checked against the matching failed hook
callback in the trace. Repeated runtime bytecode in rollback
snapshots is represented by per-address SHA-256 digests.

Swap recovery requires matching caller, target and calldata after the
rejection, plus paid and received token movements on public swaps. The late
aggregated claim checks receipt and trace ordering across the successful
global and LP claim frames and the failing allocator frame. The retained
individual claims reuse the failed batch's position, reward sources and
recipient. Successful aggregated claims reconcile the component events to one
transfer per currency. The single-asset flash retry binds the rejected limit,
full principal and repayment including the fee. The multi-asset flash trace
checks the successful callback and earlier repayments before the final token
rejects repayment. The create-and-stake trace checks position creation and fee
forwarding before reward selection rejects the restricted asset. The native
managed LP trace checks the completed exit before the replacement funding
fails. Each retry preserves the caller, calldata and transaction value, and its
receipt verifies the repayment, position creation and stake, or LP replacement.

Partial POL settlements for ETH and STATICS are followed by more swaps, a full
settlement of the remaining and newly accrued fees, and a zero replay. The
portable evidence reconciles the opening and intervening swap fees to the
settlement receipts and claim burns. The separate STATICS LP forfeit binds a
positive forfeiture to the prior exit and WETH claim, the PositionNFT close,
and checkpoints immediately before and at the next gauge-period boundary.
The fork also checks the reservation movement and deferred budget at maturity.

The wallet batch checks a failed late
transfer followed by a successful payment to the same recipient. Quote-credit
rechecks the funded endpoints, sampled fee splits, third-party payer and the
surviving routes in the impaired branch.

The portable bundle carries a source-checked property map. Each entry lists
the existing harness or specification path, its property identifiers and
source digest, the associated mined cases, and scope limits. It covers
emergency controls, reward restrictions, gauge reserves and allocator fees,
Genesis claims and links, holder payouts and accrual, basket credit backing,
quote credit, credit revenue and conversion custody. Qualification validates
that the identifiers still exist and the listed cases have evidence. The map
records source relationships. Its premises include the modeled
production storage, bounded balances, configured actors, measured transfers and
the limits of each harness. The fork exercises a finite set of pinned states.

Venue controller and nonce transitions, the Safe cut retry, nested flash and LP
flows, and multi-source batch composition have fork workflow coverage. At runtime the
rehearsal checks additional live fork reads, including gauge reserve changes at
the cutoff, exact enabled policy state, all payout balance changes and the
full wallet transition matrix. Portable preflight rechecks the retained
receipt, trace, snapshot and event evidence described above.

The Genesis sequence uses the existing governance and Treasury Safes, deployed
collection, registry, fee receiver and vault. It checkpoints real Doppler
rewards, pays wallet and Treasury claims and verifies the paired PositionNFT
link through activation and recovery. Two local deployments of the production
distributor code let the rehearsal migrate funded pending recovery into and
out of the Diamond. This sequence runs within the existing restored snapshot.

Foundry strategy results retain a representative execution trace per passing
test, including one representative trace for the fuzz test. These simulations
do not contribute to mined coverage.

Run the real-PoolManager stateful settlement hammer separately:

```sh
forge test --match-path test/invariant/RestrictedSettlementInvariant.t.sol -vv
```

It randomizes swaps, liquidity changes, fee policy, fee settlement, distributor
changes, direct transfers, and allowance-based transfer attempts between two
restricted tokens. Its invariants require transient settlement budgets to return
to zero, PoolManager claims to equal every hook liability, immutable pool binding
to remain intact, and an approved spender without an approved endpoint to remain
unable to move tokens.

### Optional offline Foundry branch measurement

Foundry's default unoptimized coverage build hits stack-depth limits in this
repository. From the repository root, run the measurement in a subshell with
the legacy optimizer enabled and the existing scoped PositionManager IR
profile. The subshell confines the overrides to this run and preserves the
pinned compiler versions and IPFS/CBOR metadata settings. Optimized source
mappings approximate branch coverage for the selected offline tests. The
pinned fork rehearsal measures its own mined selector and outcome coverage.

```sh
(
  export FOUNDRY_PROFILE=default FOUNDRY_BYTECODE_HASH=ipfs FOUNDRY_CBOR_METADATA=true RAYON_NUM_THREADS=2
  export FOUNDRY_ADDITIONAL_COMPILER_PROFILES='[{name="coverage-legacy",via_ir=false,optimizer=true,optimizer_runs=200,bytecode_hash="Ipfs"},{name="uniswap-position-manager",via_ir=true,optimizer_runs=200}]'
  export FOUNDRY_COMPILATION_RESTRICTIONS="$(forge config --json | jq -r '
    .compilation_restrictions + [{paths:"{src,test,script}/**/*.sol",optimizer_runs:200}]
    | map(to_entries | map(select(.value != null) | .key+"="+(.value|tojson)) | "{"+join(",")+"}")
    | "["+join(",")+"]"')"
  forge coverage --offline --threads 2 --report lcov --gas-limit 4294967296 --fuzz-seed 0x182 \
    --no-match-test 'testCanonicalLauncherCreatesOnlyDeployableContracts|test_PositionFacetRetainsEip170Headroom|test_PublicHookRetainsEip170Headroom|test_BatchRewardsFacetRetainsEip170Headroom|test_AggregatedRewardFacetsRetainEip170Headroom' \
    --no-match-path '{test/formal/**,test/**/fork/**,test/**/*Fork*.sol,test/morpho/RobinhoodMorphoIntegration.t.sol,test/liquidity/BasketConversionExecutionFixture.t.sol}' \
    --skip 'test/formal/' --exclude-tests --report-file lcov.info
)
```

Run the command at the baseline and candidate commits in clean checkouts.
Use the same pinned Foundry and compiler versions, coverage settings, and test
selection flags. Record the exact commit and retain the `lcov.info` from each
successful run. Keep the reports in an ignored directory such as
`.tooling/branch-coverage/`.

From a repository checkout containing both commits, set `BASELINE_REV` and
`HEAD_REV` to those commits and compare the saved reports.

```sh
python3 scripts/phase-two-rehearsal/compare-branch-coverage.py \
  .tooling/branch-coverage/baseline/lcov.info .tooling/branch-coverage/head/lcov.info \
  --baseline-revision "$BASELINE_REV" --head-revision "$HEAD_REV"
```

The comparison reports production `src/` totals and per-file hits and misses.
Each arm is identified by its source line, LCOV block, and arm number. A
previously hit arm is reported as lost even when another arm gains coverage
and the total stays flat. For reports with absolute source paths, pass the
original checkout roots with `--baseline-root` and `--head-root` as needed.

The revisions identify which Solidity files exist and whether their contents
match. Source additions, removals, edits, missing measurements, and changed
branch maps all require review. This includes a changed branch map for an
identical file. The comparator trusts the supplied report provenance and
toolchain. Without both revisions, exact branch key matches are provisional
and the result requires review.

- **0** means comparable measurements with no observed branch loss.
- **1** means at least one comparable branch arm lost coverage. Read any
  accompanying review messages as well.
- **2** means invalid input, including a missing, empty, or malformed report.
- **3** means review is required and no comparable lost arm was found.

Prioritize changes to custody, accounting, and asset lifecycles when reviewing
lost or unmeasured arms. Use executable flow tests for meaningful asset
movements and recovery paths. Use a focused harness when an internal boundary
depends on state that ordinary setup cannot reach. Anchor those cases in an
assertion about balances, liabilities, or an expected rejection.

The measurement excludes deployment-size assertions because the coverage build
changes bytecode, fork-dependent tests because they use chain state, formal
suites because they use dedicated checks, and the conversion fixture exporter
because it requires a configured evidence run. The pinned fork rehearsal
qualifies mined selector successes and rejections separately. LCOV branch
counts only describe the selected instrumented tests.

## Current-head production preflight

After the production candidates exist and before the Safe executes the upgrade,
run `scripts/phase-two-rehearsal/run-production-preflight.sh`. This deployment-specific
check is separate from release qualification. It captures the then-current production
block and forks that exact hash, validates every candidate deployment transaction
and runtime against a frozen release, executes the exact Safe cut, then
executes the reviewed production General-pool and basket smoke payloads. All writes
remain on loopback Anvil.

Supply `ROBINHOOD_MAINNET` in the invoking shell as for the combined rehearsal.

Both standalone hooks must already have a full explorer source match for the frozen
solc 0.8.33 build and exact constructor arguments. A partial match, missing status,
different compiler, constructor arguments, or runtime blocks Safe approval. Record
that explorer evidence with the candidate review; the fork preflight independently
rechecks the deployment transaction, constructor bytes and runtime.

The runner requires four explicit paths:

```sh
STATICS_PHASE_TWO_RELEASE_DIR=/absolute/path/to/frozen-release \
STATICS_PHASE_TWO_PRODUCTION_CANDIDATE=/absolute/path/to/candidate.json \
STATICS_PHASE_TWO_SAFE_JSON=/absolute/path/to/safe.json \
STATICS_PHASE_TWO_SMOKE_JSON=/absolute/path/to/smoke.json \
scripts/phase-two-rehearsal/run-production-preflight.sh
```

The candidate uses format `statics-phase-two-production-candidate-v4`. It binds
the frozen `sourceCommit` and `releaseId`, chain `4663`, Diamond, owner, canonical
PoolManager/PositionManager/Permit2 bindings, the canonical SHA-256 digest of the
Safe JSON, the canonical SHA-256 digest of the smoke JSON, and a `contracts` object.
Its `policy` object freezes the deployed General V1 hook and WETH addresses,
default input and output fees, and the complete Basket and General fee
allocations read before the cut. The preflight checks the V1 runtime and policy,
then checks that the cut switches the active General integration to V2. It
verifies the seeded V2 and Basket settings immediately after the cut and again
after the smoke lifecycle.
Every new candidate deployment must be listed with its frozen artifact name,
deployed address, exact constructor bytes, and deployment transaction hash.
Both staged hooks use the same constructor arguments in this order:
`(PoolManager, Diamond, uint16(0), uint16(0), WETH)`. The initializer copies
current V1 fee policy during the cut. Use the `generalHookV2` role for
`StaticsSwapFeeHookV2` and supply the canonical CREATE2 factory transaction
that deployed it. The other public-liquidity roles
are `basketHook`, `basketTokenFactory`, `manager`, and `initializer`. Facet
keys may use their artifact names.

The following fragment shows the required shape; populate every value from the
reviewed current-head reads:

```json
"policy": {
  "generalHook": "0x...",
  "weth": "0x...",
  "defaultFeeRate": [100, 100],
  "basketFeeAllocation": [1500, 3000, 3000, 2000],
  "generalFeeAllocation": [4000, 3500, 2000]
}
```

The smoke file uses format `statics-phase-two-production-smoke-v4` and binds the
same commit and release ID. `safeBatches` contains exact `to`, `value`, and `data`
items executed atomically by the real Safe on the fork. `transactions` contains
exact impersonated `from`, `to`, `value`, `data`, expected status, and optional
revert bytes. `views` contains exact `eth_call` calldata and expected returned
bytes. Its `entities` object binds the exact General and basket pool IDs,
their V2 and Basket hook addresses, preparation ID, basket ID, and basket token.
Set `entities.generalHook` to the candidate's V2 address and
`policy.generalHook` to the deployed V1 address. These identities derive
the mandatory call and view checks; the input cannot declare substitute targets
or selectors. The required successful lifecycle cases are `general-create`,
`general-swap`, `basket-prepare`, `basket-finalize`, `basket-mint`, and
`basket-swap`. The four Diamond lifecycle cases must contain the exact
`createPool`, `prepareBasketToken`, `createBasketPrepared`, and `mint` selectors
at the Diamond. Required post-action
views are `general-pool-state`, `general-swap-state`, `basket-state`,
`basket-supply`, and `basket-swap-state`; their targets and calldata are derived
from the frozen entities and their returned bytes must match the reviewed values.
Both swaps must emit a nonzero, opposite-sign `Swap` delta from the canonical
PoolManager for the exact expected pool ID. The preflight also decodes the Diamond
pool registry, configured-hook registration and immutable bindings, restricted token identity, Active basket
state, and positive minted supply. Creation, token preparation,
finalization, mint, and swap receipts must emit the exact factory, Diamond, and
PoolManager events that thread those identities through the lifecycle in order;
each mandatory case contains exactly one outer call.
The preflight refuses placeholders, omitted cases, changed Safe
or smoke bytes, expected failures in a mandatory lifecycle action, an outdated
unqualified cut facets, runtime drift, wrong embedded token creation code,
changed bindings, topology changes during smoke execution, or anything other than
the combined 54-facet/371-selector deployment-address routing after the cut. It also recomputes
the release and artifact digests, binds the exact initializer arguments, and checks
the Phase 2 deployment phase, zero basket and General creation fees, five-basis-point
single-asset flash fee, every retained Phase 1 and activated Phase 2 ERC-165
interface, and the continued absence of Phase 3 and Morpho interfaces.

```json
"entities": {
  "generalPoolId": "0x...",
  "preparationId": "0x...",
  "basketPoolId": "0x...",
  "generalHook": "0x...",
  "basketHook": "0x...",
  "basketId": 1,
  "basketToken": "0x..."
}
```

This runner becomes usable only after exact production deployment transactions,
Safe JSON, and smoke calldata have been reviewed. Its presence alone is not
current-head evidence; only a passing `summary.json` tied to the captured block
hash and input digests is evidence.

The production preflight requires frozen artifacts for the combined conversion
deployment's six contracts. These are the hook, zap, router, basket conversion
facet, credit draw facet, and credit payment facet. Preflight consumes all three checked combined selector
inventories. Use the cut from `PrepareStaticsPublicHookUpgrade.buildCombined`.
The standalone basket-only Forge simulation remains a separate regression.

Add a `conversion` object to the reviewed smoke JSON. It contains `buyer`,
`quote`, `basketToken`, `basketId`, `poolId`, `shares`, `deadline`, two Safe
`setup` transactions (prepare, then finalize the unseeded basket), and the
exact bounded zap calldata in `buy` and `sell`. Use explicit routes, a zero
`expectedPresetHash`, and the [canonical packed limits](../../docs/adr/basket-conversion.md#routing-and-integration).
The production preflight runs these on the isolated fork and requires the
reviewed AAPL/META paths, checked balances, scoped authorization, and a complete
round trip. For live activation,
obtain full-match explorer verification of the prepared token before finalizing.
