# Native BasketToken wallet verification

Run from a clean Statics checkout on a **dedicated Linux verification machine**.
This suite is separate from the Genesis and Phase 1 CI jobs. It uses a local
Certora prover and offline Solidity compilation. No RPC, signing key,
hosted prover account or archived build output is required.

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

```bash
export CERTORA_ROOT="$HOME/statics-wallet-tools"
export PATH="$CERTORA_ROOT/bin:$CERTORA_ROOT/venv/bin:$CERTORA_ROOT/symbolic/bin:$PATH"
python -B verification/wallet/test_replay.py
python verification/wallet/replay.py --verification-machine "../wallet-$(git rev-parse --short HEAD)"
```

Choose a new external output directory for each run. Keep it private. The
runner records the commit, submodule pins, input hashes, configuration,
bytecode hashes, individual reports and logs. A full run must exit zero and
write `passed.json` with **certora**, **model** and **evm** sections. A partial
run with `--only cvl`, `--only model` or `--only evm` covers only that section.
A failed run can leave useful logs but never qualifies as a complete pass.

## Expected coverage and limits

| Stage | Required evidence |
| --- | --- |
| Local Certora | 22 rules across ten specifications. The ledger spec checks dust separation, funding accounting and isolation of earned amounts on claim. A separate bounded claim rule checks isolation of stored unpaid credit. Assertions, positive witnesses and basic non-vacuity checks must all resolve. |
| Accounting model | 41 satisfiable premises with unsatisfiable negations in Z3. cvc5 independently rechecks all 41 negations. |
| Halmos | 25 bounded checks covering terms, wallet eligibility, credit, custody, zaps and two collection harnesses. The real PoolManager is built from the submodule and inserted into the staged harness. Runtime comparison permits only the compiler-declared immutable slot to differ. |
| Foundry | 28 existing integration tests, 20 wallet flow tests, 45 concrete witnesses and 64 custody matrix tests covering 65,536 ordered deposit pairs. The wallet flow tests include 16 bilateral matrix sections that dispatch 128 fixed seed cases. The campaign includes two 1,024-run fuzz tests and 256 invariant runs at depth 50 with zero reverts. |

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
- Halmos uses generic storage, loop bound 32, two solver threads, 2,048 MB
  solver memory and 5/30-second branching/assertion limits. The collection
  proof starts after pricing. Foundry covers real swaps and router and zap exits.
  The fixed fuzz seed is `0x876abc`.
- Replay checks the coverage reported by each passing matrix section.
  The custody sections each cover four first deposits and all 256 second
  deposits, with both deposit ranges spanning 1 through 256. The bilateral
  sections each cover eight indices spanning 0 through 127 across the suite.
  Each expected test must pass exactly once and report its exact partition.
- Optional diagnostics use `--only claim`, `--only partitions`, `--only math`
  or `--only custody`. These broader queries previously hit solver or wall
  limits. They are outside the required set. A timeout, unknown result,
  missing witness or incomplete path never counts as a proof.

These checks do not establish an unrestricted end-to-end Solidity proof,
deployment correctness or behavior on a live network.
