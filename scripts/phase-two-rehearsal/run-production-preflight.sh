#!/usr/bin/env bash
set +x
set -Eeuo pipefail
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
export STATICS_REHEARSAL_ARTIFACT_ROOT=${STATICS_REHEARSAL_ARTIFACT_ROOT:-"$SCRIPT_DIR/../../artifacts/phase-two-rehearsal/production-preflight"}
export STATICS_REHEARSAL_RPC_URL=${STATICS_REHEARSAL_RPC_URL:-http://127.0.0.1:18546}
source "$SCRIPT_DIR/../phase-one-rehearsal/lib/common.sh"
require_commands anvil cast forge jq git tmux python3
[[ -n "${ROBINHOOD_MAINNET:-}" ]] || fail "export ROBINHOOD_MAINNET before starting the preflight"
for input in STATICS_PHASE_TWO_RELEASE_DIR STATICS_PHASE_TWO_PRODUCTION_CANDIDATE \
    STATICS_PHASE_TWO_SAFE_JSON STATICS_PHASE_TWO_SMOKE_JSON; do
    [[ -n "${!input:-}" ]] || fail "missing required production preflight input: $input"
done
cd_repo
python3 - <<'PYTHON'
import subprocess
rows = subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=all'], text=True).splitlines()
changed = [row for row in rows if not row[3:].startswith('.solidity-auditor/')]
if changed:
    raise SystemExit('commit the complete source candidate before production preflight')
PYTHON
unset STATICS_REHEARSAL_FORK_BLOCK STATICS_REHEARSAL_FORK_HASH
"$REHEARSAL_DIR/start-fork.sh"
cleanup_failed_preflight() {
    local status=$?
    if [[ "$status" != 0 ]]; then
        "$REHEARSAL_DIR/stop-fork.sh" || true
    fi
}
trap cleanup_failed_preflight EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
unset ROBINHOOD_MAINNET
load_current_run
export RUN_DIR RPC_URL HEAD_COMMIT FORK_BLOCK FORK_BLOCK_HASH
export STATICS_PHASE_TWO_PREFLIGHT_HELPER="$RUN_DIR/helper.json"
export FOUNDRY_BYTECODE_HASH=ipfs
export FOUNDRY_CBOR_METADATA=true
export PRIVATE_KEY=$(anvil_private_key 0)
forge script script/DeployPhaseTwoPreflightHelper.s.sol:DeployPhaseTwoPreflightHelper \
    --rpc-url "$RPC_URL" --broadcast --slow --legacy \
    --out "$ARTIFACT_ROOT/build/out" --cache-path "$ARTIFACT_ROOT/build/cache" \
    >"$RUN_DIR/helper-deployment.log" 2>&1
unset PRIVATE_KEY
python3 "$SCRIPT_DIR/production-preflight.py" | tee "$RUN_DIR/preflight.log"
[[ "$(jq -er .status "$RUN_DIR/summary.json")" == pass ]] || fail "production preflight evidence incomplete"
note "production preflight evidence: $RUN_DIR/summary.json"
