"""Black-box separation checks for the processed simulator."""

import asyncio
import importlib.util
import unittest
from io import BytesIO
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from skydive_interface.simulator import Simulator


@unittest.skipUnless(importlib.util.find_spec("numpy"), "requires simulator extras")
class AgentTests(unittest.TestCase):
    def setUp(self):
        from skydive_interface.agent_camera import create_agent_app

        self.sim = Simulator()
        self.app = create_agent_app(self.sim)
        self.video = self.app.state.videos["top"]

    def test_raw_and_motion_absent(self):
        with patch.object(
            self.sim, "frame", side_effect=AssertionError("raw frame requested")
        ) as raw:
            asyncio.run(self.video.capture())
            client = TestClient(self.app)
            self.assertEqual(client.get("/?view=top").text.count("<img"), 1)
            for path in ("snapshot", "stream", "depth"):
                self.assertEqual(client.get("/api/camera/top/" + path).status_code, 404)
            for path in (
                "/api/state",
                "/web/app.js",
                "/docs",
                "/processed/unknown/snapshot",
            ):
                self.assertEqual(client.get(path).status_code, 404)
            self.assertEqual(client.post("/api/joint", json={}).status_code, 404)
            result = client.get("/processed/top/snapshot")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.headers["X-Frame-Sequence"], "1")
            self.assertEqual(Image.open(BytesIO(result.content)).size, (832, 468))
            raw.assert_not_called()

    def test_class_alignment(self):
        import numpy as np

        a, _ = self.sim.render_classes("top")
        self.assertEqual(set(np.unique(a)), {1, 2, 3, 4})
        self.assertEqual(a[194, 261], 1)  # bore
        self.assertEqual(a[194, 290], 4)
        self.sim.set_joint("left", 1, 30)
        b, _ = self.sim.render_classes("top")
        self.assertFalse(np.array_equal(a, b))

    def test_fail_closed(self):
        async def run():
            await self.video.capture()
            stream = self.video.stream()
            self.assertIn(self.video.snapshot(), await anext(stream))
            with (
                patch.object(
                    self.sim, "render_classes", side_effect=ValueError("failure")
                ),
                self.assertLogs("skydive_interface.video", level="ERROR"),
            ):
                await self.video.capture()
            with self.assertRaises(StopAsyncIteration):
                await anext(stream)

        asyncio.run(run())
        self.assertEqual(
            TestClient(self.app).get("/processed/top/snapshot").status_code, 503
        )

    def test_live_forbidden(self):
        from skydive_interface.agent_camera import create_agent_app

        self.sim.live = True
        with self.assertRaises(ValueError):
            create_agent_app(self.sim)
