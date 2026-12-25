#!/usr/bin/env bash

set +x
set -Eeuo pipefail
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib/common.sh
source "$SCRIPT_DIR/lib/common.sh"

require_commands anvil cast jq git tmux python3 mkfifo

[[ -n "${ROBINHOOD_MAINNET:-}" ]] || fail "export ROBINHOOD_MAINNET before starting the rehearsal"
RPC_HELPER="$SCRIPT_DIR/helpers/rehearsal_rpc.py"
ANVIL_PORT=$(python3 "$RPC_HELPER" port "$RPC_URL")
python3 "$RPC_HELPER" validate-upstream

if cast chain-id --rpc-url "$RPC_URL" >/dev/null 2>&1; then
    fail "an RPC is already responding at $RPC_URL; stop it or choose STATICS_REHEARSAL_RPC_URL"
fi

cd_repo
# The configured provider prunes historical trie proofs, so capture its current
# executable state and pin the exact block and hash in this run's artifacts.
FORK_BLOCK=${STATICS_REHEARSAL_FORK_BLOCK:-$(cast block-number --rpc-url "$ROBINHOOD_MAINNET" 2>/dev/null)}
[[ "$FORK_BLOCK" =~ ^[0-9]+$ ]] || fail "private RPC returned no valid fork block"
EXPECTED_BLOCK_HASH=$(cast block "$FORK_BLOCK" --field hash --rpc-url "$ROBINHOOD_MAINNET" 2>/dev/null) \
    || fail "private RPC could not read fork block hash"
if [[ -n "${STATICS_REHEARSAL_FORK_HASH:-}" ]]; then
    assert_eq "$EXPECTED_BLOCK_HASH" "$STATICS_REHEARSAL_FORK_HASH" 'reviewed upstream block hash'
fi
RUN_ID=$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "$ARTIFACT_ROOT"
RUN_DIR="$ARTIFACT_ROOT/$RUN_ID-$$"
mkdir "$RUN_DIR"

python3 "$SCRIPT_DIR/helpers/chain_gas_policy.py" "$FORK_BLOCK" "$RUN_DIR/chain-gas-policy.json"
ANVIL_LOG="$RUN_DIR/anvil.log"
ANVIL_SESSION="statics-p1-$RUN_ID-$$"
if [[ -n "${STATICS_REHEARSAL_ANVIL_SESSION_SUFFIX:-}" ]]; then
    [[ "$STATICS_REHEARSAL_ANVIL_SESSION_SUFFIX" =~ ^[a-z0-9-]+$ ]] || fail "invalid rehearsal session suffix"
    ANVIL_SESSION+="-$STATICS_REHEARSAL_ANVIL_SESSION_SUFFIX"
fi
handoff_dir=$(mktemp -d "${TMPDIR:-/tmp}/statics-anvil.XXXXXXXX")
handoff_fifo="$handoff_dir/upstream"
# The detached shell reads the URL from a private FIFO. The tmux server and
# command contain only its path. Shell output passes through the redactor.
cleanup_incomplete_fork() {
    rm -f "$handoff_fifo"
    rmdir "$handoff_dir" 2>/dev/null || true
    env -u ROBINHOOD_MAINNET tmux -L "$ANVIL_SESSION" kill-session -t "=$ANVIL_SESSION" 2>/dev/null || true
}
trap cleanup_incomplete_fork EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mkfifo -m 600 "$handoff_fifo"
printf -v launch_command 'set +x; set -o pipefail; IFS= read -r ROBINHOOD_MAINNET <%q || exit 1; export ROBINHOOD_MAINNET; anvil --silent --fork-url "$ROBINHOOD_MAINNET" --fork-block-number %q --chain-id 4663 --host 127.0.0.1 --port %q --mnemonic %q --accounts 20 --balance 1000000 2>&1 | python3 %q redact >%q' \
    "$handoff_fifo" "$FORK_BLOCK" "$ANVIL_PORT" "$ANVIL_MNEMONIC" "$RPC_HELPER" "$ANVIL_LOG"
env -i PATH="$PATH" HOME="$HOME" TMUX_TMPDIR="${TMUX_TMPDIR:-/tmp}" \
    tmux -L "$ANVIL_SESSION" -f /dev/null new-session -d -E -s "$ANVIL_SESSION" \
    bash --noprofile --norc -c "$launch_command"
python3 "$RPC_HELPER" handoff "$handoff_fifo"
rm "$handoff_fifo"
rmdir "$handoff_dir"

ready=0
for _ in $(seq 1 120); do
    env -u ROBINHOOD_MAINNET tmux -L "$ANVIL_SESSION" has-session -t "=$ANVIL_SESSION" 2>/dev/null || break
    if cast chain-id --rpc-url "$RPC_URL" >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 0.25
done
if [[ "$ready" != "1" ]]; then
    fail "Anvil did not become ready; inspect $ANVIL_LOG"
fi

CHAIN_ID=$(cast chain-id --rpc-url "$RPC_URL")
BLOCK_NUMBER=$(cast block-number --rpc-url "$RPC_URL")
BLOCK_HASH=$(cast block "$BLOCK_NUMBER" --field hash --rpc-url "$RPC_URL")
assert_eq "$CHAIN_ID" "4663" "fork chain ID"
assert_eq "$BLOCK_NUMBER" "$FORK_BLOCK" "fork block"
assert_eq "$BLOCK_HASH" "$EXPECTED_BLOCK_HASH" "fork block hash"
cast rpc --rpc-url "$RPC_URL" anvil_nodeInfo >/dev/null

GENESIS_MANIFEST="$REPO_ROOT/deployments/robinhood-mainnet-genesis.json"
GENESIS_FINALIZE_BLOCK=$(jq -er '.network.finalizeEndBlock' "$GENESIS_MANIFEST")
[[ "$FORK_BLOCK" -ge "$GENESIS_FINALIZE_BLOCK" ]] \
    || fail "fork block predates the deployed Genesis finalization"
GENESIS_STATICS=$(jq -er '.contracts.staticsToken.address' "$GENESIS_MANIFEST")
[[ "$(cast code "$GENESIS_STATICS" --rpc-url "$RPC_URL")" != "0x" ]] \
    || fail "deployed Genesis STATICS is unavailable at the pinned fork block"

# The public Anvil mnemonic addresses may already have EIP-7702 delegation code
# at the pinned fork block. They are local test actors here, so restore ordinary
# EOA semantics before any deployment or ERC-721 receiver checks.
for account_index in $(seq 0 19); do
    cast rpc --rpc-url "$RPC_URL" anvil_setCode "$(anvil_address "$account_index")" 0x >/dev/null
done

GENESIS_GOVERNANCE=$(jq -er '.roles.governance' "$GENESIS_MANIFEST")
cast rpc --rpc-url "$RPC_URL" anvil_impersonateAccount "$GENESIS_GOVERNANCE" >/dev/null
cast rpc --rpc-url "$RPC_URL" anvil_setBalance "$GENESIS_GOVERNANCE" 0x3635c9adc5dea00000 >/dev/null

: >"$RUN_DIR/results.jsonl"
HEAD_COMMIT=$(git rev-parse HEAD)
printf 'RUN_ID=%q\nRUN_DIR=%q\nRPC_URL=%q\nANVIL_SESSION=%q\nFORK_BLOCK=%q\nFORK_BLOCK_HASH=%q\nHEAD_COMMIT=%q\n' \
    "$RUN_ID" "$RUN_DIR" "$RPC_URL" "$ANVIL_SESSION" "$FORK_BLOCK" "$BLOCK_HASH" "$HEAD_COMMIT" >"$RUN_DIR/state.env"
printf 'RUN_DIR=%q\n' "$RUN_DIR" >"$RUN_DIR/current.env"
mv "$RUN_DIR/current.env" "$CURRENT_RUN_FILE"
trap - EXIT INT TERM

note "fork ready at $RPC_URL"
note "run $RUN_ID, block $FORK_BLOCK, commit $HEAD_COMMIT"
note "artifacts: $RUN_DIR"
