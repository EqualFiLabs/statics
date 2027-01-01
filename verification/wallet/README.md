# Native BasketToken wallet and compact transaction verification

The suite covers wallet accounting, credit locks, backing and custody, packed
settlement and conversion bounds, reward accrual and period closure, bitmap
and batch reward claims, and isolation between baskets sharing a constituent.
Invoke it separately from the existing Genesis and Phase 1 CI jobs. Local development
runs use a dedicated Linux verification machine. Independent CI runners are
also permitted.

Run from a clean Statics checkout. The suite uses a local Certora prover and
offline Solidity compilation. No RPC, signing key, hosted prover account or
archived build output is required.

## Verify selective borrowing

The full replay requires the selective ledger model, exact arithmetic
checks, bounded credit paths and real Diamond histories. This focused
command replays the 35 integer obligations with independently checked
positive premises. Run it in the pinned dedicated verification environment.

```bash
python -B verification/wallet/replay.py --verification-machine --only selective-credit-model "../selective-credit-model-$(git rev-parse --short HEAD)"
```

| Property | Implementation evidence |
| --- | --- |
| Loan identity and authority | `CreditBackingFV` checks the selected and unaffected IDs and rejects unauthorized extension. `SelectiveCreditFlowFV` exercises ID zero, partial repayments, scope of increases and final closure. |
| Shared lock coverage | `credit.py` relates each constituent to the wallet maximum and proves the remaining lock is covered after recovery. `SelectiveCreditMathFV` checks exact increments and rounding. `CreditBackingFV` exercises rejected transfers and redemption attempts. |
| Consent | `quote_credit.py` checks the per-asset commitment equation. `SelectiveCreditFlowFV` retries a draw one raw asset unit above its cap while the BT lock stays zero. |
| Fees | `credit.py` proves cumulative carry. `CreditRevenueFV` checks allocation and rounding including the full-width endpoint. The Diamond histories compare gross, net, rewards and treasury, and extend only the selected ID. |
| Entitlement | `SelectiveCreditFlowFV` covers borrower-only offsets, exact third-party repayments and claims after all BT is redeemed. It checks independent recovery reservations. |
| Recovery | `CreditBackingFV` and the composed histories exercise the strict grace boundary. The selective Diamond history checks both recovery orders, the zero-burn leg, surviving principal and final custody. |
| Impairment | `CreditBackingFlowFV` and `SelectiveCreditFlowFV` exercise disabled-token exits, immutable frozen cash, the recorded and effective locks, permissionless synchronization and impaired-only closure. |
| Solvency and rewards | `credit.py` checks receivable and recovery cash partitioning, unlocked redemption cover, exact backing translation and representability. The bounded credit and real-custody histories check token supply, reward age, earned rewards and custody against production settlement. |
| Route parity and rollback | `QuoteCreditFV` checks quote-constituent settlement. `QuoteCreditFlowFV` compares direct and converted books, partial payments, skipped paths and atomic rollback using the v4 PoolManager. |
| Ordering, observation and bounds | `credit.py` checks the cumulative-burn witness, retirement floor and composed close orders. The selective Diamond flow observes per-ID maturity, per-wallet books and actual burn/custody effects. The maximum fold applies to any positive number of healthy legs. The packed-format proof bounds vectors to 16 constituents. The gas benchmark measures the effect of additional live IDs. |

The model uses unbounded integers, exact asset amounts and reachable
prestate constraints. Its pointwise recovery premises apply to every
healthy constituent. The paired recovery-order obligation fixes lot units
to one and three. The EVM checks cover specified input widths, branch
choices and boundary cases. The composed histories use exact-transfer
tokens and known initial state. Release validation records these bounds
alongside case-level results and metadata-bearing artifacts.

### Measure selective credit gas and storage writes

Run the production Diamond benchmark with the release compiler profile.

```bash
forge test --match-path test/liquidity/SelectiveCreditGas.t.sol -vv
```

The benchmark runs each 4-, 8-, 12- and 16-constituent basket with 0, 4
and 16 other open IDs for the same borrower. It records all-asset and
single-asset origination and recovery, an increase, partial and full
repayment, extension, offset, a claim, stale lock synchronization and an
ordinary transfer. Fees settle through actual eligible holder and STATICS
reward books. Each `credit-gas` row includes the execution gas delta and
Foundry's reported writes for the Diamond, BasketToken, reward ledger and
constituents. Setup, independent checks, and logging occur outside the
measured call interval.

Gas deltas reflect sequential in-test accesses and include call and
return-data copying. These figures exclude transaction intrinsic gas and
serve as comparable call-level observations in the scripted history. Run
the same fixture and matrix against the release baseline when comparing
the common origination, extension, repayment, recovery and transfer calls.
Preserve operation labels, constituent units, reward eligibility, and
existing-loan counts when comparing results.

## Verify basket credit fee distribution

The full replay requires the credit revenue model, bounded production split,
concrete endpoints and Diamond histories. A focused replay runs these gates
with the affected direct and quote credit proofs. Use the pinned environment
below on the dedicated verification machine under its verification job launcher.

```bash
python -B verification/wallet/replay.py --verification-machine --only credit-revenue "../credit-revenue-$(git rev-parse --short HEAD)"
```

- The independent arithmetic model connects valid basis points to their
  projected product bound, checks all four eligibility combinations and
  reconciles origination, measured extension, recovery after the caller
  bounty, healthy partial repayment and impaired write-off. Each obligation
  requires a positive premise in both solvers.
- Two Halmos checks execute the production `LibBasketCreditRevenue.nominalHolderAmount`
  and `LibBasketCreditRevenue.split`.
  The configurable case covers amounts through 65,535 with every valid
  basis-point pair. The default case covers amounts through `uint64` maximum
  at 4,500/4,500. Each requires all four eligibility paths and checks the
  exact floored recipient amounts and treasury remainder.
- Both checks use separately replayed arithmetic facts. Products of a
  `uint64` amount and a valid rate fit below the maximum `uint256`, so the
  exact low word equals the residue used by OpenZeppelin's `mul512`. The two
  nominal floors sum to at most the gross under the validated allocation
  cap. These premises constrain the independent reference operands before
  the production call. Every returned production amount remains checked.
  A standalone Halmos run depends on acceptance of these model facts.
- Five concrete witnesses exercise all four eligibility combinations,
  including zero, rounded and maximum inputs. An assumption-free campaign
  runs 1,024 full-width input cases using quotient and remainder decomposition
  as the reference. The fixed `uint256` maximum case exercises a product
  beyond the narrow symbolic range.
- The Diamond histories check default 4,500/4,500 allocation, live owner
  changes and access control, blocked combined rates above 10,000, gross in-kind
  origination fees, unchanged supply, locked holder eligibility, opted-in
  STATICS rewards, the treasury remainder, exact direct and USDG extension
  accounting, the caller's unchanged recovery bounty and impairment
  isolation. The three-basket histories reconcile shared physical custody,
  credit and reward books. The dedicated two-basket dust-isolation fixtures
  exercise an explicit 0/0 allocation to retain their exact dust histories.
- The `basketCreditRevenue` correspondence requires named model results,
  both symbolic checks, the exact fuzz census, all concrete witnesses, the production histories and
  metadata-bearing artifact hashes. The focused record covers these gates
  and quote credit. Full replay also requires the other wallet properties.

The arithmetic model assumes representable aggregate books and accurate
receipts. The histories use the documented fixture bounds and local assets.
They do not establish arbitrary token behavior, reward capacity, or live
deployment behavior.

## Verify quote-funded credit

The full replay requires the quote-credit model, bounded checks, endpoint
witnesses and production histories. The focused replay runs the same new
checks and records the same quote-credit correspondence, using a fresh
output directory. Use the pinned environment below and run the command on
the dedicated verification machine under its verification job launcher.

```bash
python -B verification/wallet/replay.py --verification-machine --only usd-credit "../quote-credit-$(git rev-parse --short HEAD)"
```

- The model proves per-constituent backing and reservation conservation under
  exact delivery, separate recovery custody and EVM atomicity. It
  tracks a selected loan against an existing loan and unrelated reservations.
  The fold uses a basket length from 1 through 16, with zero-hop quote
  constituents and zero payments. Positive premises and negated assertions
  replay independently through both solvers.
- The bounded fixture executes the production credit and lending facets,
  the actual zap, BasketToken and their shared libraries. Its single
  constituent is also the quote token. The fixture assumes exact transfers
  and uses a local manager that models authenticated unlock and token
  settlement. Each of the three checks requires both Boolean paths. Six
  executable witnesses exercise the two borrow sizes, paid and zero-fee
  extensions, healthy repayment and impaired-only closure with a surviving sibling.
- The production histories install the Diamond facets and real v4 PoolManager
  with three exact-transfer ERC-20s. Snapshots compare constituent accounting
  across direct and USDG settlement from identical opening state. Histories
  cover third-party full and partial repayment, skipped legs, borrower-only extension at maturity, quote
  spending and receipt, direct fallback after market retirement, zero-hop and
  two-hop routes, directional preset commitments, inventory conservation and
  position preservation after late slippage failure. These are concrete
  histories with local tokens and liquidity.
- The replay records IPFS/CBOR artifact hashes for the facets, zap, PoolManager
  and harnesses. It checks the quote credit and zap ABI entries and records the
  ABI hashes. The result binds each passing rule, symbolic check, witness
  and production history in the `quoteCredit` correspondence record.

The bounded fixture does not model general pool pricing or token behavior.
Live liquidity and deployment-specific behavior belong to the fork rehearsal.

## Prepare a clean checkout

Check out the commit under review. Initialize the required dependencies from
the repository root. The SDK and Doppler checkout are unnecessary for this suite.

```bash
git submodule update --init --recursive --depth 1 -- lib verification/morpho/vendor
foundryup --install "$(cat .foundry-version)"
forge --version
```

Use the [repository Foundry pin](../../.foundry-version) for **all** stages.
Install the official Linux solc releases 0.8.17, 0.8.19, 0.8.26 and 0.8.33
in the Forge compiler cache. For an empty cache, the following downloads
the pinned Linux x86-64 binaries and verifies their SHA-256 digests first.

```bash
set -euo pipefail
export WALLET_SVM="${WALLET_SVM:-$HOME/.svm}"
while read -r version hash; do
  dest="$WALLET_SVM/$version/solc-$version"
  mkdir -p "$(dirname "$dest")"
  if [[ ! -f "$dest" ]]; then
    curl --fail --location "https://github.com/ethereum/solidity/releases/download/v$version/solc-static-linux" -o "$dest.download"
    echo "$hash  $dest.download" | sha256sum -c -
    chmod +x "$dest.download"
    mv "$dest.download" "$dest"
  fi
  echo "$hash  $dest" | sha256sum -c -
done <<'PINS'
0.8.17 99f2070b776e9714f1f76c43c229cf99b8978a92938ee8d2364c6de11c1a03d4
0.8.19 7a5c1d3dc9a8eba62bb2ec37192c9178ae5fe8a54a56e5573fd3c9c17cd9eb48
0.8.26 d5f23436f443edb85d8e76906d12f0a86ce0490e7663a9e608efeb7a93f149ef
0.8.33 1274e5c4621ae478090c5a1f48466fd3c5f658ed9e14b15a0b213dc806215468
PINS
```

## Prepare the provers once

Use Python 3.10 and 3.12 with venv, GNU coreutils, Git and JDK 21 at runtime.
For the open-source [Certora build](https://github.com/Certora/CertoraProver/tree/f5f77783430449791186f7812ebd53addf22cabd),
install the upstream native prerequisites including Rust, Cargo, LLVM tools and
rustfilt. Use JDK 19 and Gradle 7.6.4 for assembly. Put the Gradle executable
on PATH and set `JDK19` to the build JDK directory. Use a new persistent
tools directory outside the repository. Commands assume a shell with
`set -euo pipefail`.

```bash
export CERTORA_ROOT="$HOME/statics-wallet-tools"
mkdir -p "$CERTORA_ROOT"/{install,bin}
git clone https://github.com/Certora/CertoraProver.git "$CERTORA_ROOT/source"
git -C "$CERTORA_ROOT/source" checkout --detach f5f77783430449791186f7812ebd53addf22cabd
git -C "$CERTORA_ROOT/source" submodule update --init --recursive
python3.10 -m venv "$CERTORA_ROOT/venv"
"$CERTORA_ROOT/venv/bin/python" -m pip install -r verification/wallet/requirements-prover.txt
python3.12 -m venv "$CERTORA_ROOT/symbolic"
"$CERTORA_ROOT/symbolic/bin/python" -m pip install -r verification/wallet/requirements-symbolic.txt
(
  cd "$CERTORA_ROOT/source"
  export CERTORA="$CERTORA_ROOT/install" JAVA_HOME="$JDK19"
  export PATH="$JAVA_HOME/bin:$CERTORA_ROOT/venv/bin:$PATH"
  CARGO_BUILD_JOBS=4 gradle --no-daemon --max-workers=4 assemble
)
test -f "$CERTORA_ROOT/install/emv.jar"
```

Install [cvc5 1.4.2](https://github.com/cvc5/cvc5/releases/tag/cvc5-1.4.2)
as `$CERTORA_ROOT/bin/cvc5` or expose it on PATH. The model and solver
executable use Z3 4.16.0. Halmos 0.3.3 has a separate Python environment
because its Python bindings require Z3 4.12.6. Keep the model environment
first on PATH and use a clean Halmos solver cache.

## Run from the repository root

For local development runs, execute these commands on the dedicated
verification machine. Hold its host-wide exclusive verification lock for the
whole job and contain the full process tree under a 40 GiB aggregate memory
limit with zero swap and group termination on memory exhaustion.

```bash
export CERTORA_ROOT="$HOME/statics-wallet-tools"
export PATH="$CERTORA_ROOT/bin:$CERTORA_ROOT/venv/bin:$CERTORA_ROOT/symbolic/bin:$PATH"
python -B verification/wallet/test_replay.py
python -B verification/wallet/replay.py --verification-machine "../wallet-$(git rev-parse --short HEAD)"
```

Choose a new external output directory for each run. Keep it private. The
runner records the commit, submodule pins, input hashes, configuration,
bytecode hashes, individual reports and logs. A full run must exit zero and
write `passed.json` with **certora**, **model**, **evm**, **diagnostics** and **refinements** sections.
The full run also writes `diagnostics.json` with the accepted disposition of
each retained optional query. A partial replay cannot issue that disposition. A partial
run with `--only cvl`, `--only model` or `--only evm` covers only that section.
A complete run also writes `refinements.json`, linking the required model
properties, production symbolic checks, endpoint witnesses and Diamond flows.
A failed run can leave useful logs but never qualifies as a complete pass.
Use the model stage to replay the signed conversion deltas, directional
permissions and positive premises. Use the EVM stage for the composed
conversion custody flows and named router regressions. Run the acceptance
tests before either stage to check that replay rejects missing evidence.

## Expected coverage and limits

| Stage | Required evidence |
| --- | --- |
| Local Certora | 29 rules across eleven specifications. The lock spec checks ordinary spendability, preservation of a sibling lock on close, ExitOnly lock refresh and rejection beyond effective spendability. The token rules model the protocol's basket status and required-lock reads as stable external inputs and abstract the reward ledger callback. The stale-debit success rule uses an unbound reward ledger. The ledger spec checks dust separation, funding accounting and isolation of earned amounts on claim. A separate bounded claim rule checks isolation of stored unpaid credit. Three partition witnesses require positive payouts, other-wallet and other-asset entitlement, and dust in zero-mature, current-checkpoint and accruing-checkpoint states. Assertions, positive witnesses and basic non-vacuity checks must all resolve. |
| Mathematical models | 41 reward history, 113 packed-format, 7 bitmap, 35 selective credit, backing and custody, 33 accrual, 14 claim composition, 30 cross-basket isolation, 26 fee settlement, 30 conversion custody, 20 quote-credit and 13 credit revenue obligations. Each requires a satisfiable witness and an unsatisfiable negation in Z3, followed by independent cvc5 validation of the negation. Selective credit, accrual, claim composition, cross-basket isolation, fee settlement, conversion custody, quote credit and credit revenue also replay each positive premise in cvc5 with the named scalar assignments from the Z3 witness. The bitmap model also enumerates the 131,071 valid masks at 17 reward positions. |
| Halmos | 65 bounded checks, including two basket credit split checks, three quote-credit checks, 10 compact checks, three credit and backing checks, two selective credit arithmetic checks, four accrual checks, two claim composition checks, two cross-basket isolation checks, three fee settlement checks, two conversion custody checks and seven production refinement checks. The collection harness also executes the pinned PoolManager bytecode. Its runtime may differ from the compiler artifact only at the declared immutable slot. |
| Foundry wallet suite | 28 existing integration tests, 20 wallet flow tests, 45 concrete witnesses and 64 custody matrix tests covering 65,536 ordered deposit pairs. The flow suite includes 16 bilateral matrix sections covering 128 fixed seed cases. It also runs two 1,024-case fuzz campaigns and a 256-run invariant campaign at depth 50 with zero reverts. |
| Foundry compact suite | 47 regression tests, including unrestricted and restricted production arbitrage and reward weight retained by locked shares. Six composed flows and 16 additional concrete witnesses also run. The production codec suite checks two independent-reference vectors for each of the 512 supported count and width combinations, all 16 zero-vector counts, 1,520 malformed payloads across the shape matrix and separate header and count boundaries. The compact regressions use 64 cases per fuzz test. The batch history uses 1,024. |
| Foundry credit and backing suite | Five bounded direct-credit witnesses, five arithmetic witnesses and six Diamond histories. Quote-funded credit adds six bounded endpoint witnesses and six production Diamond and PoolManager histories. Credit revenue adds five split witnesses and a 1,024-case full-width fuzz campaign. |
| Foundry reward history suite | Fourteen concrete witnesses for the bounded accrual, claim and isolation checks and eight composed Diamond flow tests. |
| Foundry fee settlement and conversion custody suite | Nine named witnesses for the bounded checks, eight composed Diamond and PoolManager flows and six named router regressions. |
| Foundry production refinement suite | Thirteen accounting endpoint witnesses, including a 25-case census of both actual claim wrappers and complete histories, and a four-case denominator-wrapper census, six arithmetic endpoint witnesses, four router transition witnesses, two router rejection tests and two composed Diamond histories. It also requires 128 capacity matrix sections covering 131,072 complete production-ledger histories, and 64 arithmetic sections covering all 196,608 funding quotient/residue pairs and 786,432 mixed payout cases in the two arithmetic domains. |

- Solidity uses Cancun, 200 optimizer runs and IPFS metadata with CBOR.
  Statics uses solc 0.8.33. Dependency compilation follows the repository's
  scoped profiles. The increased code-size limit applies only to concrete
  harness execution. Dynamic test linking stays disabled.
- CVL uses basic sanity, one loop iteration or two for cohorts and rollover,
  and 20-second SMT queries (40 for locks). Rules constrain successful
  transitions. Check each rule's premises, including rolled epochs, bounded
  funding, normalized fractions and distinct comparison accounts. Rollover
  covers one occupied bucket with two assets. A witness demonstrates
  satisfiability, without establishing reachability from deployment.
- The integer model assumes exact transfers, nonnegative inventories,
  monotonic representable times and matched backing movements. Its induction
  covers the specified transitions. Solidity refinement is checked on selected
  paths and by differential testing against an eager accounting reference.
- Existing non-production Halmos checks use generic storage, loop bound 32,
  two solver threads, a 2,048 MB in-process Z3 limit and 5/30-second
  branching/assertion limits. Production checks use the profiles described
  below. External solver workers share the enclosing 40 GiB job limit;
  the in-process Z3 limit does not impose a per-worker memory cap on them.
  The collection proof starts after pricing. Foundry covers real swaps and
  router and zap exits. The fixed fuzz seed is `0x876abc`.
- Replay checks the coverage reported by each passing matrix section.
  The custody sections each cover four first deposits and all 256 second
  deposits, with both deposit ranges spanning 1 through 256. The bilateral
  sections each cover eight indices spanning 0 through 127 across the suite.
  Each expected test must pass exactly once and report its exact partition.
- Packed-format obligations cover word extraction, width selection by OR,
  lane isolation, canonical leading bytes and header/length bounds. Halmos
  executes the production codec for two width-one amounts, width-two
  canonicality where the second amount determines width, and width 32 with
  a maximum first amount and arbitrary second amount. The malformed length
  proof fixes count two and width two. Foundry covers every supported shape.
- Packed settlement checks execute the production mint, redemption and lending
  code in two-constituent fixtures. A Boolean selects fixed quantity or mode
  pairs. They check a failing second leg and successful settlement, including
  healthy and impaired redemption, successful exact extensions and rollback for underpayment and overpayment.
- The selective credit model derives shared lock coverage from a maximum
  fold over healthy constituent requirements. Wallet-specific receivables
  and cash reserves reconcile independently before aggregation. It checks
  fixed-increment backing translation, exact fee carry, repayment and
  offset, reserve isolation, frozen impairment-time custody, rollback
  premises and independent maturity guards. Joined histories compare
  recovery orders across two sets of obligations with different lot units,
  and repayment and recovery across two IDs.
- The bounded credit fixture installs a two-constituent basket, funds
  rewards, then opens two IDs for one borrower and a third for another.
  Both close orders exercise third-party repayment and permissionless
  recovery. The extension and redemption paths check failure and retry,
  reward age, sibling state and healthy and impaired custody. Named
  concrete witnesses accompany each required Boolean path. The arithmetic
  harness checks full-width acceptance and overflow rejection at fixed
  endpoints and pairs each bounded check with two concrete witnesses.
- The Diamond flows compare recovery orders, including a zero-burn
  recovery, and reconcile actual reservation changes. They exercise
  increases on ID zero, consent with an unchanged lock, fee carry
  after partial repayment, claims with zero supply, expired draws,
  impairment, stale lock synchronization and untouched sibling loans.
  Other Diamond flows retain passive-basket and unrelated-reward checks.
- The preset proof calls production route resolution using a fixture for
  directional preset lookup. Each direction has two constituents, a fixed
  first route limit and a symbolic second-byte limit. It checks a wrong pool
  or direction and the ordered bounds after resolution. The Foundry
  conversion tests use an actual Diamond and PoolManager for the zap and
  router/hook buy and sell paths, including stale preset and bound failures.
- Bitmap models cover ordering, validity, partition composition, payout
  isolation and atomic settlement under the modeled custody and dust rules.
  Halmos executes the production facet for a basket with two constituents,
  covering all seven nonempty masks and invalid masks at zero and above the
  supported bits. Foundry tests the highest position at the 16-constituent
  boundary and a failed late transfer. The batch history compares against
  sequential claims through warm-up, funding and full exit.
- The accrual model projects one basket and one reward asset over arbitrary
  wallet weights and cohort fold steps. It relates the 512-bit funding
  comparison to index and indexed-amount capacity, normalizes carry after due
  activation, and proves split funding with a constant denominator inside one
  period. The 25-slot hourly ring model tracks maturity and slot reuse for
  monotonic, representable times and authentic token balance notifications.
  The lazy and eager partition rules assume no intervening funding. Reserve
  induction assumes checked custody mutations for exact transfers and tracks
  unpaid whole credits, assigned dust and unassigned indexed value across
  denominator changes, saturation, closure and restart.
- The bounded accrual fixture executes the production share token and ledger
  with two holders and one constituent. Fixed sequences exercise both capacity
  limits at the boundary, two funding splits, eagerly settled and deferred
  activation after idle, pending-only and mixed debits, ring slot reuse, and
  fraction loss when a period closes. The Diamond flows use two constituents
  with exact ERC-20 transfers, zero primary fees and no liquidity seed. They
  reconcile funding, principal redemptions, holder payouts, treasury routing
  and treasury withdrawals against each custody balance.
- The claim model projects a position at any supported width from 2 through 17
  including the share token. It compares whole and fractional entitlement
  across lazy activation and recorded maturities, and checks one batch fold
  step for lengths 0 through 20 with duplicates and opted-out wallets. It
  assumes a fixed claim timestamp and index, representable integers, compatible
  transfers on commit, and EVM atomic rollback on failure. The bounded claim
  fixture fixes three reward positions and a five-entry recipient list, with
  two maturity states and both orders for a late payout failure. The Diamond
  flows cover one and 16 constituents, reordered assets, and batch lengths 0,
  20 and 21, with failed payout, rollback and retry.
- The isolation model relates two basket ledgers to custody of one shared
  constituent. Each basket has one independently owned wallet and at most one
  live loan. Its fixed positive bundle scales the ceiling backing and floor
  debt calculations. The model tracks booked and projected eligibility,
  normalized earned credit, and the basket's reward and backing reservations.
  The two baskets share the physical balance and fee reserve. Other
  reservations and unallocated surplus can be nonzero. The hypotheses require
  healthy backing, distinct custody keys, representable arithmetic, valid
  configured terms, exact non-reentrant transfers and atomic transactions.
  Minting starts a fresh pending cohort. Redemptions carry no fee and treasury
  withdrawals use existing funding. The 30 obligations include both close
  orders with either basket assigned the repayment, a time step that matures
  one basket while the other remains pending, rejection of overspending in
  each reserve class, and a terminal witness with six units funded, five
  claimable and one unit of dust. The model projects a single currency and
  does not establish bytecode refinement or deployment reachability.
- The bounded isolation fixture installs two healthy two-constituent baskets
  in the same custody host. The baskets have different owners, a separate
  keeper and treasury, and exact-transfer ERC-20s with one shared constituent.
  Initial mature shares are 96 and 144, with pending top-ups of 13 and 17 and
  live debt of 20 and 35 shares. The Boolean close-order check exercises third-party
  repayment on one basket and permissionless recovery on the other. It fully
  redeems the first closed basket, routes positive dust, pays both constituent
  rewards and distributes funded treasury fees while the sibling loan remains
  live. A separate check fails the second redemption leg and retries while both
  loans remain live. The checks compare local backing, locks, eligibility,
  earned credit and reserves against prestate while accounting for global
  physical and reserved balances, including unallocated donations. The two
  close orders and rollback with retry have three named concrete witnesses.
  Two additional Diamond flows put the shared constituent at different
  positions across the baskets and use staggered maturity and a batch claim
  with a repeated beneficiary. They execute both close orders, failed late
  redemption with retry, terminal claims, and treasury settlement.
- The fee settlement model checks gross and net rounding, complete specified
  fills, fee allocation with POL and staker branches, holder eligibility and
  capacity at both pricing and collection, the treasury tip, and the
  realized-proceeds cap for primary redemption. It assumes authenticated
  claims, representable arithmetic, full specified fills and exact transfers.
  Holder fallback is part of the treasury allocation, with the fallback
  amount excluded from the tip base.
- The bounded fee settlement fixture runs the production hook's specified-leg
  callback, reward ledger, claim authorization and maintenance facet. A
  prefunded manager model supplies custody and claim operations. The fixture
  uses 64,027 raw units, configured input and output rates of 1,703 and 4,791
  pips respectively, and two eligibility outcomes before collecting BasketToken
  claims. It also exercises a zero-payout redemption with the configured fee
  above proceeds. The real PoolManager flows run priced swaps, collect and
  pay BasketTokens, handle eligibility and capacity loss, and reconcile
  backing, rewards and treasury under capped redemption.
- The conversion model follows signed manager deltas in one arbitrary currency,
  including intermediate currencies shared across routes and a constituent
  that is also the quote currency. Its fold covers up to four hops per route
  and 16 constituents. Market prices, complete fills, liquidity and exact
  transfers are premises. The custody transitions cover buy delivery, sell
  redemption, prefund and residual refunds, terminal custody and atomic
  rollback with a failed bound. A single routed sale with a physically
  fundable hook claim and negative final BasketToken delta reverts even
  when the wallet could cover the gap. Ordinary conversion sells grant
  inbound settlement permission to the v4 flow, and conversion buys
  grant outbound permission.
- The configured router's conversion sell preserves the BasketToken
  directional budgets at the hook, including nonzero opening values.
  The model includes representable exact transfers, zero or partial
  prefunds, a signed sum from up to three other basket steps, and a
  nonnegative minimum basket output. Its positive witness includes a
  partial prefund and a basket credit from another route leg. The final
  router bound excludes a negative basket delta before settlement. A
  positive residual requires independent outbound permission for its
  refund. Mixed routes can carry directional budgets from other legs.
- The bounded zap fixture executes a
  direct-quote constituent through the production zap and conversion and
  redemption facets with a modeled manager. It covers fixed trade sizes of
  32 and 64 raw shares, late aggregate buy and sell failures with retries,
  exact allowances, donated balances, excluded weight and repeated callback
  rejection using the original parameters.
- The real conversion flows use a Diamond, PoolManager, two-hop routes with a
  shared intermediate and a direct quote leg. They check both zap directions, a
  prefunded routed sell with late rollback and retry, and two successive
  prefunded routed sells under one finite allowance in the same transaction.
  They reconcile backing, rewards, adapter balances, and terminal currency
  deltas and claims, with a closed manager and the fixture's zero opening
  budget preserved. The named router regressions cover router buy and sale,
  settlement by a third-party v4 caller, a partial prefund netted against an
  ordinary pool buy, a negative final basket delta with physical inventory,
  and the two arbitrage directions.
- The replay pins each required Foundry suite and test signature, the CVL
  identities and positive expressions, the model witness names, the identity
  of each independently replayed reach query, and the required path acceptance
  policy for each Halmos check. The 62 other checks, including the quote-credit and router checks, retain exact
  successful-path counts. The three named accounting checks require complete
  execution with positive successful paths and the independent witness censuses
  described below. Each reach query retains the full positive premise and
  binds only named scalar constants from the Z3 model. The negation runs over
  the original rule guard. Required semantic transitions have named concrete
  witnesses. The replay also verifies codec counts, matrix
  partitions and named fuzz and invariant campaigns. It records the accepted
  Foundry inventories and transition witness mappings in `passed.json`,
  validates the compiled facet and adapter ABIs, and records metadata-bearing
  bytecode hashes.

### Production correspondence and composed custody

The required refinement gate links five property families to accepted results
from the same complete replay. Its model dependencies cover capacity and
rollover, conservation and claim isolation, backing and credit, shared custody,
and routed settlement. Removing a model result, symbolic check, endpoint
witness or concrete flow makes the full replay incomplete. A partial run
cannot issue the refinement record. Existing diagnostic dispositions are also
required.

`ProductionAccountingFV` executes the production token and ledger for two
included wallets and two constituent reward positions. Two funding amounts
range independently from 1 through 65,535. An independent integer reference
checks floor and carry accounting, an intermediate claim, other-wallet and
unselected-asset entitlement, and activation from three to four shares.
Numeric accounting and entitlement preservation use separate required checks
with identical production funding and claim operations. Their conjunction
retains the original obligations. Complete concrete histories execute both
assertion groups.
The claim checks dispatch exhaustively over the nine input remainder pairs
modulo three. Literal remainders are asserted equal to the actual input
remainders; no partition narrows the combined positive uint16 domain. A
small-input bridge checks additive quotients and residues and binds the
scaled total to the normalized operand before wide arithmetic. A
concrete witness runs all 25 ordered funding pairs from one through five,
invoking each actual claim check wrapper with arithmetic summaries enabled
from a separately restored baseline. It then runs the complete concrete history
with both assertion groups enabled and arithmetic summaries disabled. The
fixture and time are restored between executions; a case is counted only after
all three executions return successfully. The replay requires its exact 25-case count and unique-case
mask within that named passing test.
The named denominator mixed-remainder witness also invokes its actual check
wrapper from restored baselines for `(1, 1)`, `(65535, 65535)`, `(3, 4)` and
`(2, 2)`, then retains the complete mixed-remainder concrete history. Its observed
wrapper count must be four and its semantic case mask fifteen, both emitted by
that named passing test. Counters borrowed from another test cannot satisfy
either census.
Terminal burns, claims and dust remain in the complete concrete endpoint
histories. Two exhaustive matrix families each vary uint16 headroom across all 65,536
capacity frontiers constructed in the ledger fixture. Each history compares the
real predicate at capacity minus one, capacity and capacity plus one, commits
at capacity, rejects further funding, then burns both balances, pays rewards
and reconciles final dust. These are finite exhaustive production executions,
not SMT proofs. They cover the four frontier-prediction and capacity-commit
obligations with the same preparations and input domain; the intervening
predictor calls are view-only or required to revert.
Each family has 64 required sections. Every section enumerates four high bytes
and all 256 low bytes from a restored fixture, explicitly resets time, and
checks a complete inner census before emitting its disjoint section mask.
The full gate requires all 128 qualified sections, their exact masks and the
four capacity dispositions. Each 1,024-history section uses a scoped Forge test
gas budget of 4,294,967,296; other test commands retain their existing budgets.
The four original capacity SMT queries remain
available through `--only capacity` and always stay uncredited by the full gate.
These histories retain the fixed weights, times, assets and receipt premises
of the fixture. They do not quantify over arbitrary reachable ledger states.
The linked conservation model retains its independent scope. The
indexed-amount endpoint reconciles the remaining reserve after a prior payout,
avoiding a cumulative uint256 sum
that would exceed MAX. Ledger inputs represent protocol-reserved receipts.
The existing accrual flows separately execute real custody movements.
The arithmetic reference uses exact integer quotients and remainders. Explicit
uint128 operand bounds establish that reference products fit uint256 before
unchecked multiplication. These bounds are assertions, and a failed bound
fails the guarded symbolic path.
The bounded fixture also checks uint128 product bounds and exact Euclidean
quotient-and-remainder identities before production mutations. Funding and
payout references share the checked 256-bit and 512-bit remainder values.
Denominator-three references decompose bounded inputs before RAY scaling.
Assertions bind the resulting indices and payout parts to the original wide
floor expressions and the production ledger values.
Pure arithmetic facts use eager conjunctions, with bounds checked separately
before narrowing or dependent arithmetic.
Capacity preparation uses constant seeds and
small top-ups to reach the same state across the full headroom domain.
Read-only storage assertions check the private wallet checkpoint and fraction
against the pinned solc 0.8.33 layout. Source and artifact hashes bind that
layout dependency to the replay inputs.

The three symbolic accounting consumers use a shared pure arithmetic summary
from `FundingArithmeticFacts.holds`. They assert the amount domain,
quotient/remainder reconstruction and exact scaled-product correspondence
before applying it. The summary contains funding, index normalization, capacity and
payout arithmetic; it assumes no ledger index, stored balance or payout
result. Every existing production-output assertion remains in the consumer.
Payout projections assert the matching funding quotient and permit weights
one and two at zero offset, or weight one at a one-unit offset. The matrix
validates all three projections in each arithmetic history.
The denominator-change consumer additionally uses the separate pure
`mixedPayoutHolds` predicate for an index of the exact form
`RAY * whole + (RAY / 3) * thirdResidue + (RAY / 4) * quarterResidue`.
The whole coefficient is a uint16, the third residue ranges from zero through
two, and the quarter residue ranges from zero through three. The fractional
terms can carry into another whole unit. The predicate checks
the index reconstruction and payout arithmetic for weights three and one.
Throughout this grid, the index and its product by three are below 2^108,
so they fit within uint128.
Its consumer must establish those input bounds and the matching index
expression before assuming the arithmetic fact. Production ledger indices,
stored entitlement and actual payouts remain checked outputs.
Complete concrete endpoint histories leave summary mode disabled. They check
their arithmetic obligations directly, including assertions of the shared
pure capacity predicate without assuming it. Production state and payout
assertions remain enabled.

`FundingArithmeticMatrixFV` establishes the summary by finite exhaustive EVM
execution. Its 64 sections cover all 65,536 uint16 quotients and residues
zero, one and two, giving 196,608 distinct amounts from zero through 196,607.
Each section executes 3,072 assumption-free funding histories and retains its
complete quotient and residue census. Every funding history also executes
all four quarter residues, asserting their unique-case mask of fifteen and
returning the observed count. The matrix accumulates those returned counts
into 12,288 mixed payout cases per section. The complete mixed domain has
65,536 whole parts, three third residues and four quarter residues, giving
786,432 cases. Each of the 64 sections emits its exact section mask and both
history counts. The consumer's largest funding sum is 131,070 and lies
inside the funding domain.
The full refinement gate independently pins both complete domains, each
section's observed counters, source and artifact bindings, and the dependency
links from all three consumers. A missing or changed
component prevents full verification credit. These arithmetic lemmas are
finite exhaustive results, not SMT proofs. A standalone symbolic consumer
result remains conditional until the complete arithmetic evidence is accepted.
The mixed predicate covers only the stated bounded index shapes and two
weights. It does not establish the predicate for arbitrary uint256 indices
or arbitrary production histories.

`RouterSettlementFV` calls the production conversion hook through its actual
external callback. The production conversion, redemption and settlement
facets, token, ledger and custody code execute with one direct-quote
constituent. Shares range from 1 through 64 and each opening directional
budget is bounded by uint64. Configured-router sales preserve opening
permissions, other callers receive the exact inbound grant, and buys receive
the exact outbound grant. Late limit failure restores the observed state
before a successful retry. Closed-market and unrelated-caller tests preserve
opening budgets. Each transient sequence stays inside one external call
frame. The manager models an open unlock, exact transfers and an authenticated
v4 sender. It does not model pricing or delta netting. The fixture bypasses
only constructor address-bit validation and uses one sorted currency order.
The existing real PoolManager flows cover complete conversion execution.

`ComposedCustodyFlowFV` uses a Foundry fixture that installs three baskets
through the production Diamond with two shared exact-transfer constituents,
different whole-unit bundle ratios and four concurrent loans. Two fixed histories exercise pending
top-ups, fee configuration with live liabilities, extension and redemption
rollback with retry, third-party repayment, permissionless recovery, claims,
treasury settlement, full exit and healthy restart. Every transition checks
both passive baskets, all live locks and outstanding principal, wallet
eligibility, reward conservation and physical custody against the sum of
backing, reward and fee reservations plus donations. Administrative
impairment tracks written-off principal and forgone backing separately while
retaining the impaired vault inventory. Origination principal and fees reconcile against independently selected
gross draws and measured proceeds. These histories do not independently prove
origination pricing, arbitrary loan counts, physical asset loss or every
interleaving. Their connection to the isolation model projects each active
basket against the aggregate reservations of the other two baskets.

Endpoint witnesses establish concrete successful inputs and rounding cases.
Each production symbolic check has a separate raw report and execution bound.
Replay validates every raw report before constructing the contract-level
inventory. A shared complete endpoint history can witness both frontier
prediction and commitment.
The production checks use the pinned cvc5 executable through Halmos. Accounting
uses Solidity storage and the versioned `solver_portfolio.py` runner. It sends each
unchanged query to two workers. Raw queries race the pinned Z3 against cvc5's
arithmetic abstraction; refined queries race native cvc5 bit-blasting against
its abstraction with exact refinement. It forwards the first complete
SAT/model or UNSAT response, kills and reaps the other worker, and retains
Halmos's normal model parsing and arithmetic refinement checks. Z3's exact
post-UNSAT model-unavailable response is accepted only with exit code 1,
empty stderr and a completed UNSAT status. The runner emits the UNSAT status
alone and archives the complete original worker response. Unknown, other
errors and incomplete model responses cannot win. Completed conflicting responses fail
closed. The accounting profile uses two query threads, so at most four solver
workers share the enclosing job's memory budget. Saved queries, strategy
responses and termination records stay in the private output's
`accounting-solvers` directory. It uses one-millisecond branch pruning,
300 seconds per assertion and 3,600 seconds per independent invocation. Router checks retain generic storage,
five-second branch pruning, 120 seconds per assertion and 900 seconds per
invocation. Other symbolic checks retain Z3 and their existing bounds. Both
solver versions are checked before replay begins. A timeout never qualifies
as proof.
Accounting path totals include implementation branches and vary with the
timing of branch-pruning queries. They are retained as diagnostic metrics,
rather than fixed semantic coverage counts. Only the three explicitly named
accounting checks use a literal-pinned minimum of one successful path; each must
still finish with exit code zero and no models, blocked paths or bounded-loop
violations. Missing properties, malformed counters and incomplete solver runs
remain failures. The other 60 required symbolic checks, including all four
router checks, retain their exact successful-path counts.
The named property inventory, stated input domains, actual-wrapper positive
witness censuses and complete finite arithmetic domains establish the required
coverage within this scope. Assumptions and bounds of each existing model
continue to apply.

### Reconciliation of retained diagnostics

The fifteen retained optional solver queries remain available with `--only`. They are
excluded from the required solver count. Each original property has a required
disposition in [diagnostic-dispositions.json](diagnostic-dispositions.json),
including the exact input domain, premises, supporting source hashes and named
passing evidence. The full replay checks the specification against an
independent inventory of all fifteen identities before writing `passed.json`.
Every optional query is recorded as `originalQuery: uncredited`. A timeout,
unknown result or missing witness from an optional run remains incomplete.

| Original queries | Count | Required disposition |
| --- | ---: | --- |
| `claim.claimOnce` and the three `partitions` rules | 4 | Compose production CVL `atomic.exactSingle`, `atomic.afterClaim`, `atomic.nonInterference` and `view.clearedView`. The `afterClaim` rule preserves `pending==0`, supplies a normalized fraction and cleared unpaid credit, and establishes zero mature weight or a current checkpoint. These are the premises of `clearedView`. The assertion composition uses the original broad guard, including arbitrary stale sentinel storage. A separate positive witness is required in each partition. |
| `MathFV` backing round trip, fee remainder and split funding | 3 | Stronger production-wrapper CVL rules cover the original parameter widths and constants. `terms.backingInverse` accepts uint96 bundle/supply/increment, `terms.allocation` accepts uint128 gross and all valid basis points, and `terms.twoDeposits` accepts uint96 deposits with a uint64 denominator and carry. `terms.euclideanCarry` proves that the split calls and their sum fit successful input ranges and produce admissible remainders. |
| `CustodyFV` shared-asset payment after exit | 1 | Execute the original check function for every ordered pair in 1 through 256. The existing 64 custody matrix sections must cover all 65,536 pairs with exact partition masks. |
| The seven single-amount `CustodyFV` queries | 7 | Execute the original check functions for every admissible amount, starting at 1 or at 2 for primary fees and ending at 256. Each required sweep checks uniqueness and emits its exact 256-bit coverage mask. Replay rejects missing, duplicated, shortened or malformed masks. |

The arithmetic specializations are a bundle of 1e15 with share scale 1e18,
7500 basis points, and split supply 65536 with uint16 carry. The custody
fixture uses 256 raw shares, a 5000-basis-point primary allocation and exact
transfers. Fee receipt starts after pricing. These are the original query
domains. Concrete enumeration covers the complete finite input domain of that
fixture, without extending the claim to arbitrary production histories.

The claim partition witnesses run `takeReward` from normalized sentinel states
that are subsets of the original guards. Each requires a positive payout,
positive neighboring and other-wallet earnings, and positive dust. The
composed assertion proof applies under the broader original guards. A
satisfiable witness does not prove every arbitrary storage state reachable
from deployment.

FV10 rejects a missing disposition, a replacement at the same count, an
unsupported proof status, changed diagnostic or supporting source, omitted
premises or limitations, and missing or replaced passing results. Partial
replays cannot replace the full required evidence. Generated dispositions are
private run artifacts. The versioned specification contains reusable
properties and reproduction requirements.

The evidence applies to the listed model assumptions, executable scenarios
and symbolic bounds. Deployment and live-network behavior are outside this
suite.
