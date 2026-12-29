#!/usr/bin/env bash

set -Eeuo pipefail
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib/common.sh
source "$SCRIPT_DIR/lib/common.sh"

load_current_run
tmux_args=()
if [[ "${ANVIL_SESSION:-}" =~ ^statics-p1-[0-9]{8}T[0-9]{6}Z-[0-9]+(-[a-z0-9-]+)?$ ]]; then
    tmux_args=(-L "$ANVIL_SESSION")
elif [[ ! "${ANVIL_SESSION:-}" =~ ^statics-p1-[0-9]{8}T[0-9]{6}Z$ ]]; then
    fail "recorded Anvil session is invalid"
fi
if env -u ROBINHOOD_MAINNET tmux "${tmux_args[@]}" has-session -t "=$ANVIL_SESSION" 2>/dev/null; then
    env -u ROBINHOOD_MAINNET tmux "${tmux_args[@]}" kill-session -t "=$ANVIL_SESSION"
fi
rm -f "$CURRENT_RUN_FILE"
note "stopped Anvil for run $RUN_ID"
