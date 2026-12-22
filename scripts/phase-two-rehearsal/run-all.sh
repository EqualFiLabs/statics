#!/usr/bin/env bash
set -Eeuo pipefail
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
export STATICS_REHEARSAL_ARTIFACT_ROOT=${STATICS_REHEARSAL_ARTIFACT_ROOT:-"$SCRIPT_DIR/../../artifacts/phase-two-rehearsal"}
export STATICS_REHEARSAL_RPC_URL=${STATICS_REHEARSAL_RPC_URL:-http://127.0.0.1:18545}
source "$SCRIPT_DIR/../phase-one-rehearsal/lib/common.sh"
require_commands anvil cast forge jq git tmux python3 bc
export FOUNDRY_BYTECODE_HASH=ipfs
export FOUNDRY_CBOR_METADATA=true
cd_repo
if [[ "${STATICS_REHEARSAL_QUALIFICATION:-}" != true ]]; then
    # One release entry point. The gate starts and retires one worker per pin.
    [[ $# -le 1 ]] || fail "usage: run-all.sh [new-evidence-directory]"
    set -a
    source "$HOME/.openclaw/workspace/.rpc"
    set +a
    python3 -c 'import eth_abi, eth_utils, requests; from Crypto.Hash import keccak'
    destination=${1:-".tooling/basket-conversion/phase-two-$(git rev-parse --short HEAD)-$(date -u +%Y%m%dT%H%M%SZ)"}
    exec python3 scripts/basket-conversion/release.py "$destination"
fi
: "${STATICS_REHEARSAL_RELEASE_DIR:?missing combined release directory}"
python3 -c 'from Crypto.Hash import keccak'
PIN=$(python3 "$REHEARSAL_DIR/helpers/phase_two_pin.py")
read -r STATICS_REHEARSAL_FORK_BLOCK STATICS_REHEARSAL_FORK_HASH <<<"$PIN"
export STATICS_REHEARSAL_FORK_BLOCK STATICS_REHEARSAL_FORK_HASH
"$REHEARSAL_DIR/start-fork.sh"
load_current_run
export RUN_DIR RPC_URL HEAD_COMMIT FORK_BLOCK FORK_BLOCK_HASH
assert_eq "$FORK_BLOCK" "$STATICS_REHEARSAL_FORK_BLOCK" 'reviewed fork block'
assert_eq "$FORK_BLOCK_HASH" "$STATICS_REHEARSAL_FORK_HASH" 'reviewed fork block hash'
if [[ "$STATICS_REHEARSAL_ANVIL_SESSION_SUFFIX" == conversion ]]; then
    # Replay the staged V1 path before the combined upgrade on this same fork.
    python3 scripts/basket-conversion/upgrade.py --output "$STATICS_REHEARSAL_RELEASE_DIR/conversion/upgrade"
fi
export STATICS_DIAMOND_ADDRESS=$(jq -er .diamond test/fixtures/immutable-hooks-phase-one.json)
export STATICS_REHEARSAL_CANDIDATE="$RUN_DIR/candidate.json"
export PHASE_TWO_OUT="$ARTIFACT_ROOT/build/out"
export FOUNDRY_BROADCAST="$ARTIFACT_ROOT/broadcast"
mkdir -p "$ARTIFACT_ROOT/build"
# Public disposable Anvil key. No production signer is read by this runner.
forge build test/helpers/UpstreamMorphoCompilation.sol --evm-version paris \
    --out "$ARTIFACT_ROOT/upstream/out" --cache-path "$ARTIFACT_ROOT/upstream/cache" \
    >"$RUN_DIR/upstream-build.log" 2>&1
export PRIVATE_KEY=$(anvil_private_key 0)
forge script script/DeployPhaseTwoRehearsal.s.sol:DeployPhaseTwoRehearsal \
    --sig 'runCombined()' --rpc-url "$RPC_URL" --broadcast --slow --legacy --disable-code-size-limit \
    --out "$PHASE_TWO_OUT" --cache-path "$ARTIFACT_ROOT/build/cache" \
    --build-info --build-info-path "$ARTIFACT_ROOT/build/info" \
    >"$RUN_DIR/candidate-deployment.log" 2>&1
unset PRIVATE_KEY
export STAKING_TOKEN=$(jq -er '.canonicalPool.poolKey.currency1' deployments/robinhood-mainnet-genesis.json)
export WETH_ADDRESS=$(jq -er '.canonicalPool.poolKey.currency0' deployments/robinhood-mainnet-genesis.json)
export STATICS_DOPPLER_POOL_FEE=$(jq -er '.canonicalPool.poolKey.fee' deployments/robinhood-mainnet-genesis.json)
export STATICS_DOPPLER_POOL_TICK_SPACING=$(jq -er '.canonicalPool.poolKey.tickSpacing' deployments/robinhood-mainnet-genesis.json)
export STATICS_DOPPLER_POOL_INITIALIZER_ADDRESS=$(jq -er '.canonicalPool.poolKey.hooks' deployments/robinhood-mainnet-genesis.json)
acquire_genesis_statics 4 1000000000000000000 phase-two-funding >"$RUN_DIR/funding.txt"
wrap_weth 4 200000000000000000000 phase-two-backing
SAFE=$(jq -er .owner test/fixtures/immutable-hooks-phase-one.json)
for token in "$WETH_ADDRESS" "$STAKING_TOKEN"; do
    cast send "$token" 'transfer(address,uint256)' "$SAFE" 100000000000000000000 \
        --private-key "$(anvil_private_key 4)" --rpc-url "$RPC_URL" --legacy --json >"$RUN_DIR/fund-$token.json"
done
python3 "$REHEARSAL_DIR/helpers/phase-two.py" | tee "$RUN_DIR/scenarios.log"
[[ "$(jq -er .status "$RUN_DIR/summary.json")" == pass ]] || fail "Phase 2 evidence incomplete"
[[ "$(jq -er .status "$RUN_DIR/later-morpho/summary.json")" == pass ]] || fail "later Morpho evidence incomplete"
note "Phase 2 evidence: $RUN_DIR/summary.json"
