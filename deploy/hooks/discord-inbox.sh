#!/usr/bin/env bash
# Polls the configured inbox using the Muse hook runtime.
set -euo pipefail
source "${HATCH_HOOK_RUNTIME:?run this script through the Muse hook runtime}"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
args=(poll)
if [[ "${HATCH_HOOK_DRY_RUN:-0}" == 1 ]]; then
  args+=(--dry-run)
fi

if ! result="$("$ROOT/.venv/bin/python" "$ROOT/src/bridge_state.py" "${args[@]}")"; then
  silent "Discord inbox could not be read" '{}'
  exit
fi

decision="${result%%$'\n'*}"
payload="${result#*$'\n'}"
if [[ "$decision" == wake ]]; then
  wake "Discord inbox has pending messages" "$payload"
else
  silent "No Discord inbox batch is ready" "$payload"
fi
