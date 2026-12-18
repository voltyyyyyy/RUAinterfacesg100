#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if [[ "$(uname -m)" != arm64 || "$(sw_vers -productVersion | cut -d. -f1)" -lt 15 ]]; then
  echo "Requires Apple Silicon, macOS 15 or newer, and a native terminal."
  exit 1
fi
if ! command -v python3.12 >/dev/null; then
  if command -v brew >/dev/null; then
    brew install python@3.12
  else
    echo "Install Python 3.12 from python.org, then reopen Start RUA.command."
    exit 1
  fi
fi
unset PYTHONPATH PYTHONHOME
export PYTHONNOUSERSITE=1 MUJOCO_GL=cgl
if [[ ! -x local/mac-venv/bin/python ]]; then
  python3.12 -m venv local/mac-venv
fi
py=local/mac-venv/bin/python
shasum -a 256 -c wheels/SHA256SUMS
"$py" -m pip install --disable-pip-version-check --no-index --find-links wheels/mac --require-hashes -r wheels/mac.lock
"$py" -m pip check
case "${1:-}" in
  --check-cameras) exec "$py" -m skydive_interface.perception ;;
  --train-colors) shift; exec "$py" tools/train_colors.py "$@" ;;
  --perception) shift; exec "$py" -m skydive_interface.agent_camera --perception --open "$@" ;;
  --agent) shift; exec "$py" -m skydive_interface.agent_camera --open "$@" ;;
  --benchmark) shift; exec "$py" tools/bench_processed.py "$@" ;;
esac
exec "$py" -c 'from skydive_interface.mac_station import main; main()' "$@"
