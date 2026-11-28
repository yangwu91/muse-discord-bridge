#!/usr/bin/env bash
# Called by Muse's persistent scheduler. Quiet on healthy runs and successful recovery.
set -euo pipefail
umask 077

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
PYTHON="${MUSE_DISCORD_BRIDGE_PYTHON:-python3}"
SERVICE=muse-discord-bridge.service
if ! command -v flock >/dev/null 2>&1; then
  printf '%s\n' 'Bridge recovery requires flock.' >&2
  exit 1
fi
state="$(PYTHONPATH="$ROOT/src" "$PYTHON" -c '
from bridge_config import load_config
try:
    print(load_config().state_dir)
except (OSError, ValueError) as exc:
    raise SystemExit(str(exc)) from None
')"
mkdir -p "$state"
exec 9>"$state/.recovery.lock"
if flock -n -E 75 9; then
  status=0
else
  status=$?
fi
if [[ "$status" == 75 ]]; then
  exit 0  # Another recovery run owns the lock.
elif [[ "$status" != 0 ]]; then
  exit 1
fi

service() {
  if [[ $(id -u) == 0 ]]; then
    systemctl "$@" "$SERVICE"
  else
    sudo -n systemctl "$@" "$SERVICE"
  fi
}

ensure_running() {
  if [[ "$(systemctl show --property=LoadState --value "$SERVICE")" != loaded ]] ||
      ! "$ROOT/.venv/bin/python" -c 'from websockets.asyncio.client import connect' 2>/dev/null; then
    "$ROOT/deploy/install.sh"
  elif ! systemctl is-active --quiet "$SERVICE"; then
    service start
  elif [[ "$1" == retry ]]; then
    service restart
  fi
}

wait_for_health() {
  local poll pid invocation report status
  for ((poll = 0; poll < 21; poll++)); do
    pid="$(systemctl show --property=MainPID --value "$SERVICE")" || return 1
    invocation="$(systemctl show --property=InvocationID --value "$SERVICE")" || return 1
    if report="$("$PYTHON" "$ROOT/src/bridge_state.py" health "${pid:-0}" \
        --invocation-id "$invocation" 2>&1)"; then
      return 0
    else
      status=$?
    fi
    if [[ "$status" == 2 ]]; then
      printf '%s\n' "$report"
      return 2
    fi
    if ((poll < 20)); then
      sleep 3
    fi
  done
  printf '%s\n' "$report"
  return 1
}

for attempt in initial retry; do
  if report="$(ensure_running "$attempt" 2>&1 && wait_for_health 2>&1)"; then
    exit 0
  else
    status=$?
  fi
  if [[ "$status" == 2 ]]; then
    printf '%s\n' "$report" >&2
    exit 2
  fi
done
printf 'Bridge recovery failed after two checks.\n%s\n' "$report" >&2
exit 1
