param(
    [string]$BiyiRoot = "$HOME/.codex/worktrees/skydive-biyi/AVP-SG100",
    [int]$Port = 8784
)
$ErrorActionPreference = "Stop"
if (!(Test-Path "$BiyiRoot/sg100_teleop/robot/rm65_real.py")) {
    throw "Set -BiyiRoot to the Biyi checkout of AVP-SG100."
}
$oldPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = "$PSScriptRoot;$BiyiRoot"
    & "$PSScriptRoot/.venv/Scripts/python.exe" -m skydive_interface.station --port $Port
} finally {
    $env:PYTHONPATH = $oldPath
}
