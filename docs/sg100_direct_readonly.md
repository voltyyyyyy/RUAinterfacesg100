# SG100 direct read-only bridge (macOS arm64)

This is an unfinished diagnostic integration. SG100 startup is disabled because passive feedback has not been established. The default app uses the simulator and does not open a device. The RealMan JSON state reader is separate from the Safari interface and has not been exercised on hardware. No physical control or joint mapping is validated.

## Build

With the supplied SDK at `~/Desktop/SG100_SDK`, from the project root:

```sh
mkdir -p build
clang++ -std=c++17 -dynamiclib -I"$HOME/Desktop/SG100_SDK/include" skydive_interface/sg100_sdk_readonly.cpp "$HOME/Desktop/SG100_SDK/lib/macos-arm64/libsg100_sdk.dylib" -Wl,-rpath,"$HOME/Desktop/SG100_SDK/lib/macos-arm64" -o build/libsg100_readonly.dylib
```

The rpath points to the SDK's current location; rebuild if it moves. `build/` is ignored by Git. Loading the bridge alone does not open a port.

## Simulator app

```sh
.venv/bin/python -m skydive_interface
```

The default app serves the simulator on http://127.0.0.1:8780. The SG100 status panel reports disabled without a reader. This is not a hardware test.

SG100 startup is disabled. The SDK guide says realtime scheduling can send cached position targets initialized to 0 degrees. The bridge source and Python connect guard now fail closed; previously compiled bridges may still call Start and must not be used. A vendor-confirmed passive feedback method is needed before connecting.


## RealMan JSON state reader

With `--realman-host HOST` and optionally `--realman-port PORT` (default 8080), the app explicitly opens a TCP connection and queries `get_current_arm_state` using CRLF framing. The JSON reader exposes the raw `arm_state` through `/api/realman-sdk` and the read-only panel. Without a host it does not connect.

This path has not been run or tested on hardware. It sends no enable or motion commands and does not automate the Safari upper computer. The normal control widgets still operate the simulator, not the physical robot. SG100 values are not mapped to robot commands.

Confirm the controller generation, protocol version and endpoint before use. The vendor warns against simultaneous communication modes and connecting a teach pendant during development. Resolve the prior limit/enable fault before any motion. A validated mapping, limits, feedback, stop path and interlocks remain necessary for physical control.