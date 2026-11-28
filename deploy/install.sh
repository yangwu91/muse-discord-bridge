#!/usr/bin/env bash
# Install or update the bridge while keeping config and state in the workspace.
set -euo pipefail
umask 077

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
PYTHON="${MUSE_DISCORD_BRIDGE_PYTHON:-python3}"
VENV="$ROOT/.venv"
SERVICE=muse-discord-bridge.service

if [[ $# -gt 1 || (${1:-} != "" && ${1:-} != --prepare) ]]; then
  printf 'Usage: %s [--prepare]\n' "$0" >&2
  exit 2
fi
"$PYTHON" -c 'import sys; sys.exit("Python 3.11 or newer is required") if sys.version_info < (3, 11) else None'

if [[ ! -f "$ROOT/config/bridge.json" ]]; then
  cp "$ROOT/config/bridge.example.json" "$ROOT/config/bridge.json"
fi
if [[ ${1:-} != --prepare ]]; then
  "$PYTHON" "$ROOT/src/bridge_config.py"
fi

if command -v uv >/dev/null 2>&1; then
  if ! "$VENV/bin/python" -c 'import sys; assert sys.version_info >= (3, 11)' 2>/dev/null; then
    uv venv --clear --python "$(command -v "$PYTHON")" "$VENV"
  fi
  uv pip install --python "$VENV/bin/python" -r "$ROOT/requirements.txt"
else
  if ! "$VENV/bin/python" -c 'import sys; assert sys.version_info >= (3, 11)' 2>/dev/null; then
    "$PYTHON" -m venv --clear "$VENV"
  fi
  "$VENV/bin/python" -m pip install -r "$ROOT/requirements.txt"
fi

if [[ ${1:-} == --prepare ]]; then
  printf '%s\n' 'Prepared the virtual environment. Fill in config/bridge.json before installing the service.'
  exit 0
fi

system() {
  if [[ $(id -u) == 0 ]]; then
    "$@"
  else
    sudo -n "$@"
  fi
}

unit="$(mktemp)"
trap 'rm -f "$unit"' EXIT
"$PYTHON" - "$ROOT" "$(id -un)" >"$unit" <<'PY'
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
template = root / "deploy" / "systemd" / "muse-discord-bridge.service"

def unit_arg(path):
    return json.dumps(str(path).replace("%", "%%"), ensure_ascii=False)

replacements = {
    "@SERVICE_USER@": sys.argv[2],
    "@EXECUTABLE@": unit_arg(":" + str(root / ".venv" / "bin" / "python")),
    "@LISTENER@": unit_arg(root / "src" / "gateway_listener.py"),
}
content = template.read_text(encoding="utf-8")
for key, value in replacements.items():
    content = content.replace(key, value)
print(content, end="")
PY
system install -m 0644 "$unit" "/etc/systemd/system/$SERVICE"
system systemctl daemon-reload
system systemctl enable "$SERVICE"
system systemctl restart "$SERVICE"
printf '%s\n' "Installed and started $SERVICE"
