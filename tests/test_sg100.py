"""Optional integration tests, run with the Biyi checkout on PYTHONPATH."""

import importlib.util
import socket
import time
import unittest

from fastapi.testclient import TestClient

from skydive_interface.server import create_app


@unittest.skipUnless(importlib.util.find_spec("sg100_teleop"), "requires Biyi")
class StationTest(unittest.TestCase):
    def setUp(self):
        from skydive_interface.sg100 import Simulation

        self.sim = Simulation()
        self.client = TestClient(create_app(self.sim))
        self.addCleanup(lambda: self.sim.close() if not getattr(self, 'client_owns_sim', False) else None)

    def post(self, endpoint, **values):
        response = self.client.post("/api/" + endpoint, json=values)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_refuse_overshoot_without_dispatch(self):
        from unittest.mock import patch

        for arm in ("rm65", "sg100"):
            for delta in (-500, 500):
                before = self.sim.goal.copy()
                with patch.object(self.sim, "command") as command:
                    result = self.post("joint", arm=arm, joint=1, delta_deg=delta)
                    command.assert_not_called()
                self.assertFalse(result["accepted"])
                self.assertIn("Allowed range", result["message"])
                self.assertTrue((self.sim.goal == before).all())
            self.assertTrue(self.post("joint", arm=arm, joint=1, delta_deg=1)["accepted"])

    def test_joints_cartesian_grasp(self):
        for arm, count in [("rm65", 6), ("sg100", 11)]:
            for i in range(1, count + 1):
                delta = -1 if arm == "sg100" and i in (7, 9) else 1
                result = self.post("joint", arm=arm, joint=i, delta_deg=delta)
                self.assertTrue(result["accepted"], (arm, i))
        for direction in ["up", "down", "left", "right", "forward", "back"]:
            self.assertTrue(
                self.post("move", arm="rm65", direction=direction, distance_mm=2)[
                    "accepted"
                ]
            )
        for direction in ["roll", "pitch", "yaw"]:
            self.assertTrue(
                self.post("move", arm="rm65", direction=direction, delta_deg=2)[
                    "accepted"
                ]
            )
        for pct in (0, 100):
            result = self.post("gripper", arm="sg100", position_pct=pct)
            self.assertAlmostEqual(result["target"]["gripper_pct"], pct)
        for view in ("head", "right_wrist", "overview"):
            self.assertTrue(self.sim.frame(view).jpeg.startswith(b"\xff\xd8"))
        self.assertTrue(self.sim.worker.is_alive())

    def test_station_snapshot_and_measured_overview(self):
        snapshot = self.client.get("/api/station").json()
        self.assertEqual(snapshot["hand"]["source"], "manual")
        self.assertEqual(list(snapshot["cameras"]), ["head", "right_wrist", "overview"])
        self.assertEqual(len(snapshot["arms"]["sg100"]["measured"]["joints_deg"]), 11)
        self.sim.ended.set()
        self.sim.worker.join()
        before = self.sim.frame("overview")
        self.sim.goal[0] += 0.45
        self.assertIs(self.sim.frame("overview"), before)
        self.sim.q[:] = self.sim.goal
        self.assertNotEqual(self.sim.frame("overview").jpeg, before.jpeg)

    def test_dashboard_class_views(self):
        from io import BytesIO
        from PIL import Image
        import numpy as np
        from skydive_interface.processed import PALETTE

        self.client_owns_sim = True
        with self.client as client:
            for view in ("head", "right_wrist", "overview"):
                deadline = time.monotonic() + 10
                while True:
                    result = client.get(f"/api/camera/{view}/snapshot")
                    if result.status_code == 200:
                        break
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.04)
                pixels = np.array(Image.open(BytesIO(result.content)), dtype=np.int16)
                distances = np.abs(pixels[:, :, None, :] - PALETTE[:5]).max(axis=-1).min(axis=-1)
                self.assertEqual((distances < 12).mean() > .75, view != "overview", view)

    def test_return_default(self):
        start = self.sim.q.copy()
        self.post("joint", arm="rm65", joint=1, delta_deg=5)
        self.post("gripper", arm="sg100", position_pct=50)
        self.assertEqual(
            self.client.post("/api/station/default", json={}).status_code, 422
        )
        self.post("station/default", confirmed=True)
        self.assertEqual(self.sim.goal.tolist(), start.tolist())

    def test_switch_and_stale(self):
        self.post("hold", arm="sg100", kind="joint", joint=1, delta_deg=1)
        self.post("hand/source", source="manus")
        self.assertEqual(
            self.client.post(
                "/api/station/default", json={"confirmed": True}
            ).status_code,
            503,
        )
        self.assertFalse(
            self.client.get("/api/state").json()["arms"]["sg100"]["holding"]
        )
        self.assertEqual(
            self.client.post(
                "/api/joint", json={"arm": "sg100", "joint": 1, "delta_deg": 1}
            ).status_code,
            409,
        )
        m = self.sim.manus
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            for seq, age in [(1, 2), (2, 0)]:
                t = str(time.time() - age)
                fields = (
                    [
                        "SGRIGHTCON4",
                        m.mapper.fingerprint,
                        "abcd",
                        str(seq),
                        t,
                        str(m.mapper.config["glove_id"]),
                        "R",
                    ]
                    + ["0"] * 20
                    + [t, str(seq), "85", "-100", "5", "0"]
                )
                sock.sendto(" ".join(fields).encode(), m.sock.getsockname())
                time.sleep(0.04)
                self.assertEqual(m.last is not None, not age)
        self.assertAlmostEqual(self.sim.read("sg100").target.joints_deg[0], 85)
        time.sleep(0.15)
        self.assertIn("stale", self.sim.status()["fault"])
        self.post("hand/source", source="manual")
        self.post("hold", arm="rm65", kind="joint", joint=1, delta_deg=1)
        self.post("stop", arm="all")
        for arm in ("rm65", "sg100"):
            reading = self.sim.read(arm)
            self.assertEqual(reading.target, reading.measured)

    def test_real_camera_routing_and_timestamp(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        import numpy as np

        from skydive_interface.sg100_live import Hardware

        station = Hardware.__new__(Hardware)
        station.cameras = {}
        for i, role in enumerate(("head", "right_wrist")):
            device = Mock()
            station.cameras[role] = device
            device.latest_before.return_value = SimpleNamespace(
                host_receive_monotonic_ns=(i + 1) * 10**9,
                color_rgb=np.zeros((4, 4, 3), np.uint8),
            )
        for i, role in enumerate(("head", "right_wrist")):
            self.assertEqual(station.frame(role).captured_at, i + 1)

    def test_live_guards_with_fake_devices(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        import numpy as np

        from skydive_interface.sg100_live import AdapterError, Hardware

        h = Hardware.__new__(Hardware)
        h.arm, h.hand, h.lease = Mock(), Mock(), Mock()
        h.arm.stop_smooth.return_value = 0
        h.hand.fault_active = False
        h.valid, h.active, h.sending = set(), set(), set()
        h.verified = False
        h.lock = self.sim.lock
        h.check_cameras = Mock()
        h.worker = self.sim.worker
        h.manus = None
        h.limiter = self.sim.limiter
        h.lo, h.hi = self.sim.lo, self.sim.hi
        h.q, h.goal = self.sim.q.copy(), self.sim.goal.copy()
        h.stamp = time.monotonic()
        self.assertIsNone(h.render("overview"))
        h.valid = {"rm65", "sg100"}
        h.stamp -= 1
        self.assertIsNone(h.render("overview"))
        stamp = time.monotonic_ns()
        h.arm.joint_state.return_value = SimpleNamespace(
            valid=True, q_rad=h.q[:6], received_monotonic_ns=stamp, controller_error=0
        )
        sample = SimpleNamespace(
            valid=True,
            q_rad=h.q[6:],
            received_monotonic_ns=stamp,
            canonical_valid=False,
            currents=np.zeros(11),
        )
        h.hand.read_feedback.return_value = sample
        h.advance()
        with self.assertRaises(AdapterError):
            h.enable()
        h.arm.send_joint_target.assert_not_called()
        h.hand.send_positions_rad.assert_not_called()
        sample.canonical_valid = True
        sample.currents[0] = 1
        with self.assertRaisesRegex(RuntimeError, "current"):
            h.advance()
        sample.currents[0] = 0
        h.active = {"sg100", "rm65"}
        h.default_pose = h.q.copy()
        h.verified = True
        h.fault = ""
        h.deadline = time.monotonic() + 0.6
        h.gate = Mock()
        h.gate.command_limit_contract.apply.return_value.effective_canonical_rad = h.q[
            6:
        ]
        h.goal[0] += 0.1
        with self.assertRaises(AdapterError):
            h.return_default()
        with self.assertRaisesRegex(AdapterError, "Stale"):
            h.return_default(confirmed=True)
        self.assertFalse(h.sending)
        h.arm.joint_state.return_value.received_monotonic_ns = time.monotonic_ns()
        sample.received_monotonic_ns = time.monotonic_ns()
        h.advance()
        before = h.goal.copy()
        h.arm.validate_runtime_return_target.side_effect = ValueError("soft limit")
        for key in ("rm65", "sg100"):
            with self.assertRaisesRegex(AdapterError, "SDK limit"):
                h.set_joint(key, 1, 10)
            np.testing.assert_array_equal(h.goal, before)
            self.assertFalse(h.sending)
        h.arm.validate_runtime_return_target.side_effect = None
        h.set_joint("rm65", 1, -11)
        self.assertEqual(h.sending, {"rm65"})
        h.return_default(confirmed=True)
        self.assertEqual(h.goal.tolist(), h.default_pose.tolist())
        self.assertEqual(h.sending, {"rm65", "sg100"})
        h.deadline = 0
        with self.assertRaisesRegex(RuntimeError, "heartbeat"):
            h.advance()
        sample.received_monotonic_ns = 0
        with self.assertRaisesRegex(RuntimeError, "feedback"):
            h.advance()
        h.stop("rm65")
        h.stop("sg100")
        h.arm.stop_smooth.assert_called_once()
        h.hand.stop.assert_called_once()
        self.assertFalse(h.active)
