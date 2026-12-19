"""Check RealSense RGB delivery without starting robot drivers."""
import json
import time
from contextlib import ExitStack

from .mac_station import HOME

ROLES = {"head": "D455", "right_wrist": "D405"}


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
