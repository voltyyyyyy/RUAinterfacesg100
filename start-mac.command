#!/bin/sh
set -eu
cd "$(dirname "$0")"
sdk="${SG100_SDK_DIR:-$HOME/Desktop/SG100_SDK}"
sh build-sg100.sh "$sdk"
exec .venv/bin/python -m skydive_interface.direct --mac-cameras --ui-control \
  --rm65-host "${RM65_HOST:-192.168.1.18}" --transport mac \
  --sg100-port "${SG100_PORT:-/dev/cu.wchusbserial1120}" --side "${SG100_SIDE:-L}" --sdk-dir "$sdk"
