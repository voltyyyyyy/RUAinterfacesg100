"""Exercise the published HTTP contract without sockets, hardware or a browser."""

import asyncio
from base64 import b64decode
from contextlib import asynccontextmanager
from io import BytesIO
from struct import unpack
import time
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock

import httpx
from PIL import Image

from examples.adapter import BenchArm
from skydive_interface import AdapterError, Arm, Camera, Capabilities, Frame, Joint, Position, Reading
from skydive_interface.control import Control, JointHold, Renew
from skydive_interface.server import create_app
from skydive_interface.simulator import Simulator
from skydive_interface.video import Video


@asynccontextmanager
async def client(adapter=None):
    app = create_app(adapter)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            yield c


async def arms(c):
    return (await c.get("/api/state")).json()["arms"]


class ApiTests(IsolatedAsyncioTestCase):
    async def test_capabilities_and_openapi(self):
        async with client() as c:
            caps = (await c.get("/api/capabilities")).json()
            self.assertEqual(caps["mode"], "simulator")
            self.assertEqual([s["id"] for s in caps["arms"]], ["left", "right"])
            self.assertEqual(list(caps["presets"]), ["Fine", "Normal", "Large", "XL"])
            self.assertIn("/api/hold", (await c.get("/openapi.json")).json()["paths"])
            self.assertEqual((await c.get("/docs")).status_code, 200)

    async def test_limits_and_per_arm_reset(self):
        async with client() as c:
            payload = {"arm": "right", "joint": 1, "delta_deg": 1000}
            r = await c.post("/api/joint", json=payload)
            self.assertEqual(r.json()["target"]["joints_deg"][0], 110.)
            self.assertFalse((await c.post("/api/joint", json=payload)).json()["accepted"])
            await c.post("/api/gripper", json={"arm": "left", "position_pct": 0})
            snapshot = await arms(c)
            self.assertEqual(snapshot["right"]["limit_joints"], [1])
            self.assertEqual(snapshot["left"]["grip_limit"], "min")
            await c.post("/api/reset", json={"arm": "left"})
            after = await arms(c)
            self.assertEqual(after["right"], snapshot["right"])
            self.assertIsNone(after["left"]["grip_limit"])
            await c.post("/api/reset", json={})
            self.assertEqual((await arms(c))["right"]["limit_joints"], [])

    async def test_cartesian_translation_and_rotation(self):
        async with client() as c:
            before = (await arms(c))["left"]
            for fields in ({"direction": "up", "distance_mm": 12, "free_angle": True},
                           {"direction": "yaw", "delta_deg": -5}):
                r = await c.post("/api/move", json={"arm": "left", **fields})
                self.assertTrue(r.json()["accepted"])
            after = (await arms(c))["left"]
            self.assertEqual(after["position_mm"][2], before["position_mm"][2] + 12)
            self.assertEqual(after["rpy_deg"], [0, 0, -5])

    async def test_hold_renewal_independent_stop_and_delayed_release(self):
        async with client() as c:
            left = {"arm": "left", "kind": "move", "direction": "back", "distance_mm": 1}
            right = {"arm": "right", "kind": "gripper", "delta_pct": 1}
            token = (await c.post("/api/hold", json=left)).json()["hold_id"]
            self.assertTrue((await c.post("/api/hold", json=right)).json()["hold_id"])
            self.assertEqual((await c.post("/api/hold", json=left)).status_code, 409)
            lease = {"arm": "left", "hold_id": token}
            self.assertTrue((await c.post("/api/hold", json=lease)).json()["holding"])
            self.assertTrue((await c.post("/api/stop", json=lease)).json()["stopped"])
            current = await arms(c)
            self.assertFalse(current["left"]["holding"])
            self.assertTrue(current["right"]["holding"])
            await c.post("/api/hold", json=left)
            self.assertEqual((await c.post("/api/stop", json=lease)).status_code, 409)
            self.assertTrue((await arms(c))["left"]["holding"])
            await c.post("/api/stop", json={"arm": "all"})
            self.assertFalse(any(a["holding"] for a in (await arms(c)).values()))

    async def test_invalid_requests_are_actionable_and_leave_state_unchanged(self):
        async with client() as c:
            before = await arms(c)
            for route, payload, code in [
                ("joint", {"arm": "missing", "joint": 1, "delta_deg": 3}, 404),
                ("joint", {"arm": "left", "joint": 7, "delta_deg": 3}, 422),
                ("joint", {"arm": "left", "joint": True, "delta_deg": 1}, 422),
                ("move", {"arm": "left", "direction": "up", "delta_deg": 3}, 422),
                ("move", {"arm": "left", "direction": "roll", "distance_mm": 3}, 422),
                ("gripper", {"arm": "left", "delta_pct": 3, "position_pct": 0}, 422),
                ("hold", {"arm": "left", "kind": "gripper", "position_pct": 100}, 422),
            ]:
                with self.subTest(payload=payload):
                    r = await c.post("/api/" + route, json=payload)
                    self.assertEqual(r.status_code, code)
                    self.assertIsInstance(r.json()["detail"], str)
            r = await c.post("/api/joint", headers={"Origin": "http://unrelated.example"},
                             json={"arm": "left", "joint": 1, "delta_deg": 3})
            self.assertEqual(r.status_code, 403)
            self.assertEqual(await arms(c), before)

    async def test_custom_adapter_two_joints_no_cameras_and_separate_feedback(self):
        class Driver(BenchArm):
            def read(self, arm):
                r = super().read(arm)
                return Reading(target=r.target, measured=Position(joints_deg=(6, 7)))

        async with client(Driver()) as c:
            state = (await c.get("/api/state")).json()
            self.assertEqual(state["cameras"], {})
            self.assertEqual(list(state["arms"]), ["bench"])
            r = await c.post("/api/joint", json={"arm": "bench", "joint": 2, "delta_deg": 5})
            self.assertEqual(r.json()["target"]["joints_deg"], [0, 5])
            self.assertEqual((await arms(c))["bench"]["measured"]["joints_deg"], [6, 7])
            for route, payload in (("gripper", {"delta_pct": 5}), ("move", {"direction": "up", "distance_mm": 5})):
                self.assertEqual((await c.post(f"/api/{route}", json={"arm": "bench", **payload})).status_code, 409)
            self.assertEqual((await c.get("/api/camera/missing/snapshot")).status_code, 404)

    async def test_unavailable_arm_is_isolated(self):
        class Offline(Simulator):
            def read(self, arm):
                if arm == "left":
                    raise AdapterError("Disconnected")
                return super().read(arm)

        async with client(Offline()) as c:
            state = await arms(c)
            self.assertFalse(state["left"]["ready"])
            self.assertTrue(state["right"]["ready"])
            r = await c.post("/api/joint", json={"arm": "left", "joint": 1, "delta_deg": 3})
            self.assertEqual(r.status_code, 503)

    async def test_reset_checks_every_selected_arm_before_first_write(self):
        class ReadOnlyRight(Simulator):
            def read(self, arm):
                state = super().read(arm)
                return state.model_copy(update={"ready": arm != "right", "reason": "Read-only"})

        driver = ReadOnlyRight()
        driver.reset = Mock()
        driver.stop = Mock()
        async with client(driver) as c:
            for selection in ({}, {"arm": "right"}, {"arm": "both"}, {"arm": "all"}):
                r = await c.post("/api/reset", json=selection)
                self.assertEqual((r.status_code, r.json()["detail"]), (409, "Read-only"))
            driver.reset.assert_not_called()
            driver.stop.assert_not_called()
            self.assertEqual((await c.post("/api/reset", json={"arm": "left"})).status_code, 200)
            driver.reset.assert_called_once_with("left")

    async def test_depth_rgb_and_optical_z_share_a_capture(self):
        rgb = BytesIO()
        Image.new("RGB", (2, 2), "blue").save(rgb, format="JPEG")
        depth = Image.new("I;16", (2, 2))
        for pixel, mm in [((0, 0), 0), ((1, 0), 300), ((0, 1), 625), ((1, 1), 1024)]:
            depth.putpixel(pixel, mm)
        adapter = BenchArm()
        adapter.capabilities = adapter.capabilities.model_copy(update={
            "cameras": (Camera(id="rgbd", name="RGBD", depth=True), Camera(id="rgb", name="RGB"))
        })
        adapter.frame = lambda key: Frame(rgb.getvalue(), depth_mm=depth if key == "rgbd" else None)
        async with client(adapter) as c:
            for _ in range(100):
                r = await c.get("/api/camera/rgbd/depth")
                if r.status_code != 503:
                    break
                await asyncio.sleep(.01)
            self.assertEqual(r.status_code, 200)
            payload = r.json()
            self.assertEqual((payload["width"], payload["height"]), (2, 2))
            self.assertEqual(unpack("<4H", b64decode(payload["depth_mm"])), (0, 300, 625, 1024))
            self.assertEqual(b64decode(payload["rgb_url"].split(",")[1]), rgb.getvalue())
            with Image.open(BytesIO(b64decode(payload["depth_url"].split(",")[1]))) as png:
                self.assertEqual(png.getpixel((0, 0)), (0, 0, 0))
                self.assertNotEqual(png.getpixel((1, 1)), png.getpixel((1, 0)))
            self.assertEqual((await c.get("/api/camera/rgb/depth")).status_code, 409)

    async def test_unaligned_camera_does_not_publish_a_false_depth_reading(self):
        source = Simulator()
        rgb = source.frame("left").jpeg
        source.frame = lambda key: Frame(rgb, depth_mm=Image.new("I;16", (2, 2)))
        video = Video(source, Camera(id="left", name="Left", depth=True))
        with self.assertLogs("skydive_interface.video", level="ERROR"):
            await video.capture()
        self.assertFalse(video.status().depth)

    async def test_camera_snapshot_refreshes_after_command(self):
        async with client() as c:
            path = "/api/camera/left/snapshot"
            first = None
            for _ in range(100):
                r = await c.get(path)
                if r.status_code == 200:
                    if first is None:
                        first = r
                        await c.post("/api/gripper", json={"arm": "left", "position_pct": 0})
                    elif first.content != r.content:
                        self.assertTrue(r.content.startswith(b"\xff\xd8"))
                        self.assertGreater(int(r.headers["X-Frame-Sequence"]), int(first.headers["X-Frame-Sequence"]))
                        return
                await asyncio.sleep(.02)
            self.fail("No updated JPEG received")

    async def test_mjpeg_boundaries_and_stale_frame(self):
        source = Simulator()
        video = Video(source, Camera(id="top", name="Overview"))
        await video.capture()
        stream = video.stream()
        part = await anext(stream)
        self.assertTrue(part.startswith(b"--frame\r\nContent-Type: image/jpeg\r\n"))
        self.assertTrue(part.endswith(b"\xff\xd9\r\n"))
        await stream.aclose()
        video.latest = Frame(video.latest.jpeg, captured_at=time.monotonic() - 10)
        self.assertFalse(video.status().ok)


class Controls(TestCase):
    def test_repeat_failure_does_not_break_other_holds_or_future_requests(self):
        class Unstable(Simulator):
            fail = False

            def set_joint(self, arm, joint, position_deg):
                if self.fail and arm == "left":
                    raise RuntimeError("Driver disconnected")
                return super().set_joint(arm, joint, position_deg)

        adapter = Unstable()
        adapter.stop = Mock()
        now = 0.
        control = Control(adapter, clock=lambda: now)
        for arm in ("left", "right"):
            control.request(JointHold(kind="joint", arm=arm, joint=1, delta_deg=1), hold=True)
        adapter.fail = True
        now = .21
        with self.assertLogs("skydive_interface.control", level="ERROR"):
            control.tick()
        adapter.stop.assert_called_once_with("left")
        self.assertFalse(control.state()["left"].holding)
        self.assertTrue(control.state()["right"].holding)
        adapter.fail = False
        now = .42
        control.tick()
        self.assertEqual(control.state()["right"].target.joints_deg[0], 3)
        result = control.request(JointHold(kind="joint", arm="left", joint=1, delta_deg=1), hold=True)
        self.assertTrue(result.accepted)

    def test_timer_repeats_renews_then_stops(self):
        adapter = Simulator()
        adapter.stop = Mock()
        now = 0.
        control = Control(adapter, clock=lambda: now)
        req = JointHold(kind="joint", arm="left", joint=1, delta_deg=1)
        lease = control.request(req, hold=True)
        now = .21
        control.tick()
        self.assertEqual(control.state()["left"].target.joints_deg[0], 2)
        control.renew(Renew(arm="left", hold_id=lease.hold_id))
        now = .48
        control.tick()
        self.assertEqual(control.state()["left"].target.joints_deg[0], 3)
        now = .68
        control.tick()
        self.assertFalse(control.state()["left"].holding)
        adapter.stop.assert_called_once_with("left")

    def test_reject_duplicate_or_reserved_ids_and_empty_ranges(self):
        joint = Joint(name="A", min_deg=-1, max_deg=1)
        for ids in (["all"], ["a", "a"]):
            with self.assertRaises(ValueError):
                Capabilities(name="Fixture", mode="simulator", arms=[Arm(id=k, name=k, joints=[joint]) for k in ids])
        with self.assertRaises(ValueError):
            Joint(name="A", min_deg=0, max_deg=0)
