#!/bin/bash
set -eu
cd "$(dirname "$0")"
exec bash "Start RUA.command" --perception "$@"
