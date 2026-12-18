# Standalone RUA for Apple Silicon

Use macOS 15 or newer and native Python 3.12. Double-click **Start RUA.command**
after checkout or extraction. If Python is missing, the script uses an existing
Homebrew installation to install python@3.12. Alternatively install Python
3.12 from python.org. Once Python is available, package installation is offline.
No separate computer or Biyi checkout is needed.

The launcher verifies the wheel hashes, creates a private environment in
`local/mac-venv`, lists discovered devices in Terminal and opens a loopback
browser tab. Keep Terminal open. Missing or ambiguous devices select simulation.
To skip device discovery entirely, run `bash "Start RUA.command" --sim`.
Stop the server with Control-C. Git pull only updates files. Relaunch after updating.

## Simulator-only processed cameras

Double-click **Start Agent Cameras.command** to see the flat class view.
This entry point never discovers, enables or connects hardware. It serves
head and wrist concurrently. See the [camera usage and benchmark](../README.md#processed-cameras-for-an-agent)
for URLs and test options.

## Physical cameras without motion

Use the [perception-only launcher](perception.md) with a trained Core ML
model or calibrated scene colors. No physical robot drivers are required.

## Experimental hardware profile

This profile has been tested with simulated responses on Windows. Native Mac
operation, driver timing, physical stops and camera synchronization remain
unverified. Keep motion disabled until commissioned by a qualified operator
with an independent physical stop. The simulator does not check collisions.

- Connect the RM65 to the Mac over Ethernet. The read-only probe queries model
  and joint state at 192.168.1.18 port 8080. The transport expects the RealMan
  JSON format with six integer joint values in millidegrees and an integer
  error code. Other formats are refused. It uses the Biyi limiter with
  low-follow [RealMan motion commands](https://develop.realman-robotics.com/en/robot/json/motionConfig/).
- Connect the D455 and D405 over USB. The bundled
  [community RealSense bindings](https://github.com/cansik/pyrealsense2-macosx)
  enumerate by model and serial. Grant camera access when prompted.
- Connect the right SG100. Its USB serial port is a candidate until verified.
  Confirm the printed port belongs to the hand. Install Xcode Command Line
  Tools for the wrapper build. Supply the vendor SDK under
  `~/SG100_SDK_Publish` with `lib/macos-arm64/libsg100_sdk.dylib`,
  `include/sg100_device.h`, `include/sg100_angle_map.h`, `include/sg100_types.h`
  and `joint_angle_map_v3.0.json`. These vendor files are not bundled.
- Put the unit-specific validated MODE7 feedback map at
  `~/Library/Application Support/RUA/feedback.json`. See the
  [station notes](sg100.md) for field names. Never substitute an assumed
  identity map or label unverified calibration as validated.

Optional overrides belong in `~/Library/Application Support/RUA/station.json`.
Omit fields to keep automatic selection. Replace the sample identifiers.

```json
{
  "ip": "192.168.1.18",
  "serial": "/dev/cu.usbserial-EXAMPLE",
  "head_serial": "D455_SERIAL",
  "wrist_serial": "D405_SERIAL",
  "sdk_dir": "~/SG100_SDK_Publish"
}
```

If all prerequisites are found, Return chooses simulation. Typing LIVE opens
the devices and starts feedback and the zero-output probe. Motion requires a
separate **Enable hardware** click. A failed live connection exits. It never
silently switches an active session into simulation. The Mac process lock
excludes other cooperating RUA launches on this Mac only. It cannot exclude
other controllers or replace the Linux station handoff system. Do not run
other robot senders. Stale camera frames (500 ms), feedback loss or heartbeat
expiry block control or stop the worker. A refused target leaves the previous
target active. Stop all interrupts motion. Verify physical stops independently.

## Package provenance

The Biyi wheel contains the simulation assets and station drivers selected by
`tools/build_sim_wheel.py` from [AVP-SG100](https://github.com/YSJHYX/AVP-SG100)
at ae18312, with its MIT license. The Mac build routes driver lease checks to
the local launcher and scopes the MSVC path check to Windows. Other wheels
come from PyPI. The package list and SHA-256 hashes are in `wheels/mac.lock`.
