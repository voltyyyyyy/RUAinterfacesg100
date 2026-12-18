# SkyDive Robot Use Agent Interface

For the Biyi station, see [RM65 + SG100 with head and wrist cameras](docs/sg100.md).

Control an arm from a browser or an HTTP client. A Python adapter describes the robot's joints, limits, grippers, Cartesian controls and cameras. The dashboard builds its panels from that description, so the same client can drive a two-joint test fixture or a pair of six-joint arms.

![Twin arm simulator with three generated camera views and independent arm panels](docs/dashboard.png)

## Run the simulator

Use Python 3.11–3.13. The default server uses simulated feedback and generates its own camera frames. No robot, ROS installation or hardware credentials are required.

```sh
git clone https://github.com/jimmy-h16/skydive-robot-use-agent-interface.git
cd skydive-robot-use-agent-interface
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m skydive_interface
```

Open [the dashboard](http://127.0.0.1:8780/) or [the interactive API](http://127.0.0.1:8780/docs). Stop the server with Ctrl-C. On Windows, activate the environment with `.venv\Scripts\Activate.ps1` in PowerShell.

- Click to step or hold to repeat. Release to stop a hold. The two panels keep independent step sizes.
- The larger value is the commanded target. The smaller value is measured feedback. Red marks a limit.
- Click a camera to enlarge it. On an aligned depth camera, click points A and B in either view to compare optical depth in millimeters.
- **Stop** acts on one arm. **Esc** requests a stop on every arm. A software stop depends on the driver and communication link.

## Connect a different robot

Start with [the small bench adapter](examples/adapter.py). It implements two rotary joints in memory and leaves out the cameras and gripper. Stop the default server, then run

```sh
python -m skydive_interface --adapter examples.adapter:create_adapter
```

Reopen the dashboard to see a single arm with Pan and Tilt. To add your own robot, implement `read`, `set_joint` and `stop` on [RobotAdapter](skydive_interface/adapter.py). Declare optional capabilities only when your driver provides them. The [adapter guide](docs/adapter.md) covers feedback, units, camera capture, hold timing and the HTTP contract.

The simulator is for checking integration. Its joint mapping and generated views are illustrative. A hardware adapter supplies the actual kinematics, tracking, motion limits and stop behavior. The server listens on loopback by default. It has no user authentication.

## Use the HTTP API

A new client can read the available controls and current measurements before choosing an action. The [read-only example](examples/inspect_robot.py) works with both bundled adapters.

```sh
python examples/inspect_robot.py
curl http://127.0.0.1:8780/api/capabilities
curl http://127.0.0.1:8780/api/state
```

With the default twin arm **simulator** running, try a one-degree change to the left arm's first joint.

```sh
curl -H 'Content-Type: application/json' \
  -d '{"arm":"left","joint":1,"delta_deg":1}' \
  http://127.0.0.1:8780/api/joint
```

The response includes the resulting target. Compare that with `arms.left.measured` from a fresh state request. Joint numbers start at 1. Angles are degrees, translations are millimeters and gripper openings are percentages. The same endpoints can command hardware when a live adapter is loaded.

| Client task | Endpoint |
| --- | --- |
| Discover the robot and read feedback | `GET /api/capabilities` and `GET /api/state` |
| Read a camera | `GET /api/camera/{camera_id}/snapshot` or `/stream` |
| Read a matched color frame, depth preview and depth samples | `GET /api/camera/{camera_id}/depth` |
| Step a joint, move the hand or adjust grip | `POST /api/joint`, `/api/move`, `/api/gripper` |
| Start or renew a hold | `POST /api/hold` |
| Stop or reset supported arms | `POST /api/stop`, `/api/reset` |
| Generate a client | [OpenAPI schema](http://127.0.0.1:8780/openapi.json) |

## Test and contribute

Run the API suite from the repo root. The optional browser test uses Node.js 22 or later and starts its own simulator on a temporary port.

```sh
python -m unittest discover -s tests -v
npm install --no-save --no-package-lock playwright@1.62.1
npx playwright install chromium
node tests/browser.cjs
```

To use installed Chrome, run `CHROME_CHANNEL=chrome node tests/browser.cjs`. See [contributing](CONTRIBUTING.md) and [release notes](CHANGELOG.md).
