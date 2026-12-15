# Connect an adapter

SkyDive ships with a two-arm simulator. You can replace it without changing the dashboard or HTTP clients. The adapter translates requests into your robot's native units and returns actual readings.

## Start with a small example

From the project root, after installing the requirements, run

```sh
python -m skydive_interface --adapter examples.adapter:create_adapter
```

Open [the dashboard](http://127.0.0.1:8780). The [example adapter](../examples/adapter.py) exposes one two-joint arm called `bench`, with no cameras, gripper or Cartesian controls. It changes only in-memory values. Try the same interface from a terminal.

```sh
curl -s http://127.0.0.1:8780/api/capabilities
curl -s -H 'Content-Type: application/json' -d '{"arm":"bench","joint":1,"delta_deg":5}' http://127.0.0.1:8780/api/joint
curl -s http://127.0.0.1:8780/api/state
```

Pan should now read 5° and Tilt should remain at 0°. Run `python -m skydive_interface` without an adapter to go back to the two-arm simulator.

## Write a driver

1. Copy the example to your own importable module. Implement [RobotAdapter](../skydive_interface/adapter.py) and expose a no-argument factory that returns your adapter.
2. Describe the available controls with `Capabilities`. Use unique string IDs made of letters, digits, underscores and hyphens. Arm IDs `all` and `both` are reserved. Every arm has an ordered list of rotary joints with a name and lower and upper limits in degrees. Joint number 1 is the first entry. Optional `negative_label` and `positive_label` strings clarify the two directions.
3. Implement `read(arm)`, `set_joint(arm, joint, position_deg)` and `stop(arm)`. Set `mode="live"` only for a driver that controls hardware. Starting the service should never move the robot.
4. Add optional features from the table below. Start your module using `python -m skydive_interface --adapter my_module:create_adapter`. The CLI imports the named Python factory in the server process. Use code you trust.
5. Check the capability list and feedback in a read-only configuration before enabling real movement. A read-only driver can return `Reading(..., ready=False, reason="Read-only")`. Keep hardware validation, command authority and physical stop procedures with the robot driver.

| Capability | Adapter implementation |
| --- | --- |
| `Arm(gripper=True)` | Implement `set_gripper(arm, position_pct)`. Supply `gripper_pct` in both positions. Closed is 0 and open is 100. |
| `Arm(cartesian=True)` | Implement `move(arm, direction, amount, free_angle)`. Supply `cartesian=Pose(position_mm=(x,y,z), rpy_deg=(roll,pitch,yaw))` for both target and measurement. Solve the desired end-effector change in the driver. |
| `Capabilities(reset=True)` | Implement `reset(arm)`. Reset affects only the requested arm. The API stops it first. |
| `Capabilities(cameras=(Camera(...),))` | Implement `frame(camera)`. Return `Frame(jpeg=jpeg_bytes, captured_at=capture_time)` for the latest JPEG or `None` before the first frame. |
| `Camera(depth=True)` | Attach a synchronized depth plane to the same `Frame` using `depth_mm`. Supply an aligned Pillow image in mode `I;16` with the same width and height as the JPEG. |
| Custom steps | Supply a mapping such as `presets={"Small": Preset(mm=2, deg=1, grip=5)}`. Values are mm, degrees and percentage points per step. |

### State and timing

- Return a `Reading` with separate `target` and `measured` positions. The target is the held command in the same convention used for new commands. Keep encoder feedback separate. Update the held target before the setter returns, even when a physical actuator is still settling.
- The server computes a joint or gripper step from the held value, clamps it to the declared limits and passes an **absolute** value to the setter. Cartesian commands remain **relative**. Positive X is forward, positive Y is left and positive Z is up in the robot base frame. Translation amounts are positive millimetres. Rotation amounts are signed degrees about X, Y and Z for roll, pitch and yaw respectively. A translation preserves orientation unless `free_angle` is true.
- Validate native joint and workspace constraints inside the driver, including changes resulting from Cartesian solving. Raise `AdapterError` with a brief public message if a command cannot run. If feedback is stale, report `ready=False` or raise `AdapterError` from `read`. Do not include credentials in errors.
- Keep calls short. Control operations are serialized across arms. A driver should submit bounded work to its controller and return promptly. The HTTP hold scheduler sends one step per interval, with a separate lease per arm. Do not implement a second repeat loop in the driver. A stop, expiry or rejected repeated step cancels the lease and calls `stop(arm)`. Implement this method so repeated stops are harmless. Implement `close()` to release resources owned by the adapter.
- The camera reader runs on worker threads, independently of command handling. Use a thread-safe latest-frame cache or a short, bounded capture. Timestamp new captures with `time.monotonic()` on the server host. Return the same timestamp on subsequent reads of the same image. The server shares one latest image per camera, drops older images and reports stale streams after `stale_after_ms`. The configured camera FPS is the polling rate.
- Use one server process per adapter. The server defaults to loopback and has no built-in accounts or transport encryption. If remote access is needed, place it behind a trusted access layer.

### Optional aligned depth

For a depth-enabled camera, return the RGB JPEG and optical Z from the same exposure and pixel coordinate system. Register depth to RGB in your driver. Use unsigned 16-bit millimetres along the camera's optical axis. Zero denotes a missing or invalid measurement. If your driver has no matching depth for the latest RGB exposure, leave `depth_mm=None`. Never reuse a depth plane from another capture or mutate a published image in place.

```python
from PIL import Image
from skydive_interface import Frame

def aligned_capture(jpeg, width, height, little_endian_z_mm, monotonic_seconds):
    depth = Image.frombytes("I;16", (width, height), little_endian_z_mm)
    return Frame(jpeg, captured_at=monotonic_seconds, depth_mm=depth)
```

The depth endpoint returns the matched JPEG and false-color PNG as `rgb_url` and `depth_url` data URLs. Yellow is nearer, indigo farther and black unavailable. The color scale adapts to the frame. For exact measurements use the `depth_mm` field, a base64-encoded row-major buffer of little-endian unsigned 16-bit samples with no header. Use the same response for display and probing. A separate RGB snapshot can have a newer sequence.

```python
from base64 import b64decode
from struct import unpack_from

def optical_z_mm(capture, x, y):
    width, height = capture["width"], capture["height"]
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError("Pixel outside the capture")
    data = b64decode(capture["depth_mm"])
    return unpack_from("<H", data, 2 * (y * width + x))[0] or None
```

Coordinates start at the top-left pixel, with X increasing rightward and Y increasing downward. Pass native image pixels after accounting for any display scaling. The simulator uses synthetic layer heights to check the overlay and probe.

## HTTP contract

See [interactive API docs](http://127.0.0.1:8780/docs) or [OpenAPI JSON](http://127.0.0.1:8780/openapi.json) while the server is running. Clients should discover IDs and capabilities before constructing controls. Examples below use the default simulator.

| Method and path | Payload or result |
| --- | --- |
| `GET /api/capabilities` | Robot name, mode, arms, joint limits, cameras, presets, reset support and hold timing. |
| `GET /api/state` | Per-arm targets, measurements, readiness, active holds and limits. Camera availability, observed FPS, sequence and frame age. |
| `GET /api/camera/{id}/snapshot` | Latest JPEG with `X-Frame-Sequence`, or HTTP 503 if unavailable. |
| `GET /api/camera/{id}/stream` | Multipart MJPEG stream. |
| `GET /api/camera/{id}/depth` | Matched RGB, false-color PNG, raw depth, sequence, width and height. HTTP 409 when unsupported, 503 when no aligned frame is available. |
| `POST /api/joint` | `{"arm":"left","joint":2,"delta_deg":-3}` |
| `POST /api/move` | `{"arm":"right","direction":"up","distance_mm":5,"free_angle":false}` or `{"arm":"left","direction":"yaw","delta_deg":3}` |
| `POST /api/gripper` | `{"arm":"left","position_pct":80}` or `{"arm":"left","delta_pct":-5}` |
| `POST /api/hold` | Start with `{"arm":"left","kind":"joint","joint":2,"delta_deg":1}`. The other supported kinds are `move` and `gripper` with the same step fields as above. Gripper holds require `delta_pct`. |
| `POST /api/hold` | Renew with `{"arm":"left","hold_id":"<returned id>"}`. Renewal extends the lease without issuing a new step. |
| `POST /api/stop` | Release with `{"arm":"left","hold_id":"<returned id>"}`. Omit `hold_id` to stop the arm regardless of lease. Use `{"arm":"all"}` to stop every arm. |
| `POST /api/reset` | `{"arm":"left"}` for one arm or `{}` for all, when supported. Every selected arm must be ready before the first reset. |

A step returns `accepted`, the updated `target`, a message and a nullable `hold_id`. At a limit, an outward step returns `accepted=false` without creating a hold. A hold starts with one immediate step. Renew well before `hold_timeout_ms` elapses, for example every 150 ms with the default 450 ms lease. Use the same hold ID for release so a delayed request cannot stop a newer hold. Read `limit_joints` as one-based indices and `grip_limit` as `"min"`, `"max"` or null.

Invalid input yields HTTP 422, unknown IDs yield 404, and conflicts or unavailable capabilities yield 409. Driver errors yield 503. Error responses contain a string `detail`. The simulator maps the first three test axes linearly to XYZ and the other three to orientation, with instantaneous feedback and generated JPEGs. It is intended to exercise the interface and units. A physical adapter supplies its own kinematics and safety behavior.
