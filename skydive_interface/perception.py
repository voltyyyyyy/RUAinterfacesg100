"""Perception only. No robot backend, operator API, raw image server or recording."""

import json
import time
from contextlib import ExitStack
from pathlib import Path

import numpy as np
from PIL import Image

from .adapter import Camera

HOME = Path.home() / "Library/Application Support/RUA"
ROLES = {"head": "D455", "right_wrist": "D405"}
MAX_AGE_MS = 250
SIZE = (320, 240)


def identify(rs, config):
    devices = {k: [] for k in ROLES.values()}
    context = rs.context()
    for dev in context.query_devices():
        name = dev.get_info(rs.camera_info.name)
        model = name.split()[-1]
        if model in devices:
            devices[model].append((dev.get_info(rs.camera_info.serial_number), name))
    selected = {}
    for role, model in ROLES.items():
        serial = config.get("head_serial" if role == "head" else "wrist_serial")
        matches = [item for item in devices[model] if not serial or item[0] == serial]
        if len(matches) != 1:
            raise RuntimeError(
                f"{role}: expected one matching {model}, found {len(matches)}"
            )
        selected[role] = matches[0]
    if selected["head"][0] == selected["right_wrist"][0]:
        raise RuntimeError("Duplicate camera serial")
    return selected


class CoreML:
    def __init__(self, path):
        import coremltools as ct

        self.model = ct.models.MLModel(str(path), compute_units=ct.ComputeUnit.ALL)

    def __call__(self, image):
        output = np.asarray(self.model.predict({"image": image})["classes"])
        plane = output.squeeze()
        if (
            plane.shape != SIZE[::-1]
            or plane.dtype.kind not in "iu"
            or plane.min() < 0
            or plane.max() > 4
        ):
            raise ValueError(
                "Expected a 240 x 320 integer class map with IDs 0 through 4"
            )
        return plane.astype(np.uint8)


class ColorModel:
    """Calibrated 5-bit RGB classifier for color-distinct workstations only."""

    def __init__(self, path):
        self.table = np.load(path, allow_pickle=False)
        if (
            self.table.shape != (32, 32, 32)
            or self.table.dtype != np.uint8
            or set(np.unique(self.table)) != set(range(5))
        ):
            raise ValueError("Invalid calibrated class table")

    def __call__(self, image):
        r, g, b = (np.asarray(image) >> 3).transpose(2, 0, 1)
        return self.table[r, g, b]


def load_models(path):
    if path.suffix == ".mlpackage" and path.is_dir():
        return {role: CoreML(path) for role in ROLES}
    if path.is_dir() and all((path / f"{role}.npy").is_file() for role in ROLES):
        return {role: ColorModel(path / f"{role}.npy") for role in ROLES}
    raise RuntimeError(
        f"No segmentation model at {path}. See docs/perception.md. No camera opened."
    )


class Perception:
    cameras = tuple(
        Camera(id=key, name=model, fps=30, stale_after_ms=MAX_AGE_MS)
        for key, model in ROLES.items()
    )

    def __init__(self, devices, models):
        self.devices = devices
        self.models = models
        self.cache = {}
        self.resources = ExitStack()

    @classmethod
    def connect(cls, model_path):
        models = load_models(model_path)
        return cls(open_devices(), models)

    def start(self):
        try:
            for view, device in self.devices.items():
                self.resources.callback(device.stop)
                device.start()
                print(f"{view}: {device.expected_model} RGB connected", flush=True)
            # Warm up inference before publishing either stream.
            for view in self.devices:
                self.render_classes(view)
        except BaseException:
            self.close()
            raise

    def close(self):
        self.resources.close()
        self.cache.clear()

    def render_classes(self, view):
        now = time.monotonic_ns()
        frame = self.devices[view].latest_before(now)
        if (
            frame is None
            or not 0 <= now - frame.host_receive_monotonic_ns < MAX_AGE_MS * 1_000_000
        ):
            raise RuntimeError(f"No fresh {view} image")
        stamp = frame.host_receive_monotonic_ns / 1e9
        cached = self.cache.get(view)
        if cached and cached[1] == stamp:
            return cached
        rgb = frame.color_rgb
        if rgb.dtype != np.uint8 or rgb.shape != (480, 640, 3):
            raise ValueError("Expected 640 x 480 RGB8")
        image = Image.fromarray(rgb).resize(SIZE, Image.Resampling.BILINEAR)
        classes = self.models[view](image)
        if (
            classes.shape != SIZE[::-1]
            or classes.dtype != np.uint8
            or classes.max() > 4
        ):
            raise ValueError("Invalid segmentation output")
        mask = np.asarray(
            Image.fromarray(classes).resize((480, 360), Image.Resampling.NEAREST)
        )
        self.cache[view] = (mask, stamp)
        return mask, stamp


def open_devices():
    import pyrealsense2 as rs
    from sg100_teleop.camera.realsense_camera import RealSenseCamera

    settings = HOME / "station.json"
    selected = identify(
        rs, json.loads(settings.read_text()) if settings.exists() else {}
    )
    devices = {
        role: RealSenseCamera(
            role=role,
            serial=serial,
            expected_model=name,
            enable_depth=False,
            ring_size=2,
        )
        for role, (serial, name) in selected.items()
    }

    return devices


def check_cameras():
    devices = open_devices()
    with ExitStack() as stack:
        for device in devices.values():
            stack.callback(device.stop)
            device.start()
        stamps = {view: set() for view in devices}
        start = time.monotonic()
        while time.monotonic() - start < 3:
            for view, device in devices.items():
                frame = device.latest_before(time.monotonic_ns())
                if frame is not None and frame.color_rgb.shape == (480, 640, 3):
                    stamps[view].add(frame.host_receive_monotonic_ns)
            time.sleep(0.005)
        elapsed = time.monotonic() - start
        for view, ticks in stamps.items():
            print(f"{view}: {len(ticks) / elapsed:.1f} FPS")
        if any(len(ticks) / elapsed < 20 for ticks in stamps.values()):
            raise RuntimeError("Camera delivery below 20 FPS")


if __name__ == "__main__":
    check_cameras()
