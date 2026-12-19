#!/bin/bash
set -eu
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"
sh build-sg100.sh "${SG100_SDK_DIR:-$HOME/Desktop/SG100_SDK}"
exec local/mac-venv/bin/python -m skydive_interface.arm_panel \
  --mac-cameras --sg100-port "${SG100_PORT:-/dev/cu.wchusbserial1130}" --side "${SG100_SIDE:-L}"
