#!/bin/bash
set -eu
cd "$(dirname "$0")"
exec local/mac-venv/bin/python -m skydive_interface.arm_panel
