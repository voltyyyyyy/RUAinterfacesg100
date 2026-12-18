"""Camera-only tests with two synthetic RGB sensors, no vendor runtime needed."""

import importlib.util
import time
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
from PIL import Image

if importlib.util.find_spec("scipy"):
    import numpy as np

    from skydive_interface.agent_camera import create_agent_app
    from skydive_interface.perception import CoreML, Perception, identify, load_models
    from skydive_interface.processed import PALETTE
    from tools.train_colors import train


@unittest.skipUnless(importlib.util.find_spec("scipy"), "requires station extras")
class CameraTests(unittest.TestCase):
    def test_select(self):
        rs = Mock()
        rs.camera_info.name = "name"
        rs.camera_info.serial_number = "serial"

        def device(model, serial):
            return SimpleNamespace(
                get_info={"name": "Intel RealSense " + model, "serial": serial}.get
            )

        devices = [device("D405", "1"), device("D455", "2")]
        rs.context.return_value.query_devices.return_value = devices
        self.assertEqual(identify(rs, {})["head"][0], "2")
        devices.append(device("D455", "3"))
        with self.assertRaises(RuntimeError):
            identify(rs, {})
        self.assertEqual(identify(rs, {"head_serial": "3"})["head"][0], "3")

    def test_color_stream(self):
        raw = np.zeros((480, 640, 3), np.uint8)
        labels = np.zeros((480, 640), np.uint8)
        for i in range(5):
            raw[:, 128 * i : 128 * (i + 1)] = [i * 50, 30, 70]
            labels[:, 128 * i : 128 * (i + 1)] = i
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(RuntimeError):
                load_models(root)
            Image.fromarray(raw).save(root / "scene.rgb.png")
            Image.fromarray(labels).save(root / "scene.labels.png")
            table = train(root)
            devices = {}
            for role in ("head", "right_wrist"):
                np.save(root / (role + ".npy"), table)
                device = Mock()
                device.latest_before.side_effect = lambda now: SimpleNamespace(
                    host_receive_monotonic_ns=now, color_rgb=raw
                )
                devices[role] = device
            provider = Perception(devices, load_models(root))
            with TestClient(create_agent_app(provider)) as client:
                self.assertIn("Live perception only", client.get("/").text)
                for role in devices:
                    prefix = f"/processed/{role}"
                    deadline = time.monotonic() + 3
                    while not client.get(prefix + "/status").json()["ok"]:
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(0.02)
                    jpeg = client.get(prefix + "/snapshot").content
                    output = np.array(Image.open(BytesIO(jpeg)), dtype=int)
                    self.assertEqual(output.shape, (360, 480, 3))
                    np.testing.assert_allclose(output[100, 48::96], PALETTE[:5], atol=4)
                    for route in ("stream", "depth", "snapshot"):
                        self.assertEqual(
                            client.get(f"/api/camera/{role}/{route}").status_code, 404
                        )
                self.assertEqual(client.post("/api/hand/enable").status_code, 404)
                devices["head"].latest_before.side_effect = lambda now: None
                deadline = time.monotonic() + 2
                while client.get("/processed/head/status").json()["ok"]:
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.02)
                self.assertEqual(
                    client.get("/processed/head/snapshot").status_code, 503
                )
            for d in devices.values():
                d.stop.assert_called_once()

    def test_coreml_invalid_output(self):
        model = CoreML.__new__(CoreML)
        model.model = Mock()
        for bad in [
            np.full((240, 320), 256),
            np.zeros((240, 320, 3)),
            np.zeros((240, 320), float),
        ]:
            model.model.predict.return_value = {"classes": bad}
            with self.assertRaises(ValueError):
                model(None)

    def test_partial_start_cleanup(self):
        a, b = Mock(), Mock()
        b.start.side_effect = RuntimeError("USB error")
        with self.assertRaises(RuntimeError):
            Perception({"head": a, "right_wrist": b}, {}).start()
        a.stop.assert_called_once()
        b.stop.assert_called_once()
