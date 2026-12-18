# Live camera perception on Apple Silicon

This viewer uses the D455 (head) and D405 (right wrist) without opening an arm,
hand, operator server or simulator. Quit other camera owners before use.
It never publishes or records raw frames. Restrict a browser agent to this
origin if other dashboards are available on the same machine.

## Check cameras

From the extracted folder, run `bash "Start RUA.command" --check-cameras`.
Grant camera access if macOS requests it. The check expects one of each model
and reports distinct RGB frames over three seconds. It opens no HTTP server.
Use the serial overrides in [Mac setup](mac.md) if multiple cameras match.
This check measures capture only, not segmentation throughput.

## Supply a model

No trained weights or calibration for your scene are bundled. Both sources
use 640 by 480 RGB8 at 30 Hz, resized to 320 by 240 before classification.
Class IDs in order are background 0, table 1, arm 2, hand 3 and object 4.

**Core ML.** Supply a trusted segmentation package trained on both views.
The input named `image` is a 320 by 240 RGB image. The `classes` output must
be an integer array of shape [240,320] with optional singleton dimensions.
Include preprocessing and argmax in the exported model. After the camera
check, install the optional runtime and launch from the same folder.

```bash
local/mac-venv/bin/python -m pip install coremltools
bash "Start RUA.command" --perception --model "/path/to/Station.mlpackage"
```

**Calibrated colors.** For fixed lighting and visually distinct materials,
place matching `frame01.rgb.png` and `frame01.labels.png` pairs under
`samples/head` and `samples/right_wrist`. Label PNGs must be grayscale
or indexed with class IDs 0 through 4. Use 255 for unlabeled pixels.
Supply distinct examples of all five classes for each view. Use frames from
the same lighting and camera settings as deployment. Train locally with
`bash "Start RUA.command" --train-colors samples`. This creates
`head.npy` and `right_wrist.npy` under
`~/Library/Application Support/RUA/segmentation`. It uses color alone,
so similar colors cannot reliably distinguish hand from arm or object.
Unseen colors far from labeled samples map to background. Verify accuracy on
held-out examples. Do not use these outputs for physical motion decisions.

Double-click **Start Camera Perception.command** for the calibrated color
models. The viewer defaults to port 8797. Use `--port 8801` if the simulator
already uses 8797. Open `/?view=head` or `/?view=right_wrist` on that port.
Each camera has its own model instance and capture buffer. If a model or
camera is unavailable, startup fails. Invalid results or a frame older
than 250 ms invalidate that stream. Restart the viewer after reconnecting
a device. No automatic fallback to RGB or simulation is provided.
