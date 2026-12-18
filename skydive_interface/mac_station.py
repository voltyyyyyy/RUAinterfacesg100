"""Standalone Apple Silicon launcher. Discovery never sends motion commands."""
import json
import os
from pathlib import Path
import socket
import sys
import threading
import webbrowser

HOME = Path.home() / "Library/Application Support/RUA"
LOCK = Path("/tmp/rua-mac-station.lock")
_lease = None


class Lease:
    def __init__(self):
        import fcntl

        self.fd = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.pid = os.getpid()
            self.check()
        except Exception:
            os.close(self.fd)
            raise

    def check(self):
        if self.pid != os.getpid() or not os.path.samestat(os.fstat(self.fd), LOCK.lstat()):
            raise RuntimeError("Lost RUA station lock")


def require_motion():
    if _lease is None:
        raise RuntimeError("Start hardware from the Mac launcher")
    _lease.check()
    return _lease


def choose(values, configured=""):
    values = set(values)
    if configured:
        return configured if configured in values else None
    return next(iter(values)) if len(values) == 1 else None


def discover(config):
    from serial.tools import list_ports
    from .rm_json import Connection

    found = {}
    cameras = {"D405": [], "D455": []}
    try:
        import pyrealsense2 as rs

        ctx = rs.context()
        for device in ctx.query_devices():
            model = device.get_info(rs.camera_info.name).split()[-1]
            if model in cameras:
                cameras[model].append(device.get_info(rs.camera_info.serial_number))
    except Exception as exc:
        print("RealSense discovery:", exc)
    for model, key in (("D455", "head_serial"), ("D405", "wrist_serial")):
        found[key] = choose(cameras[model], config.get(key))
        print(model, cameras[model])
    ports = [p.device for p in list_ports.comports() if p.device.startswith("/dev/cu.")
             and (p.vid is not None or p.device == config.get("serial"))]
    print("USB serial candidates:", ports)
    found["serial"] = choose(ports, config.get("serial"))
    ip = config.get("ip", "192.168.1.18")
    try:
        arm = Connection(ip)
        try:
            arm.rm_get_joint_degree()
            print(arm.model, ip)
            found["ip"] = ip
        finally:
            arm.rm_delete_robot_arm()
    except Exception as exc:
        print("RM65 at", ip, exc)
        found["ip"] = None
    sdk = Path(config.get("sdk_dir", "~/SG100_SDK_Publish")).expanduser()
    required = ("lib/macos-arm64/libsg100_sdk.dylib", "include/sg100_device.h",
                "include/sg100_types.h", "include/sg100_angle_map.h",
                "joint_angle_map_v3.0.json")
    missing = [str(sdk / name) for name in required if not (sdk / name).is_file()]
    if missing:
        print("Missing SG100 SDK files:", *missing, sep="\n  ")
    found["sdk_dir"] = None if missing else str(sdk)
    feedback = HOME / "feedback.json"
    found["feedback_map"] = None
    if feedback.is_file():
        from sg100_teleop.robot.sg100_driver import SG100FeedbackMap

        try:
            mapping = SG100FeedbackMap(**json.loads(feedback.read_text()))
            if mapping.validated is True:
                found["feedback_map"] = str(feedback)
        except (ValueError, TypeError, OSError) as exc:
            print("Invalid hand calibration:", exc)
    return found


def main():
    global _lease
    import uvicorn
    from .server import create_app
    from .sg100 import Simulation

    HOME.mkdir(parents=True, exist_ok=True)
    config = HOME / "station.json"
    options = json.loads(config.read_text()) if config.exists() else {}
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    live = False
    if "--sim" not in sys.argv:
        devices = discover(options)
        missing = [k for k, v in devices.items() if not v]
        if missing:
            print("Simulator only. Missing or ambiguous:", ", ".join(missing))
        else:
            print("Verify SG100 port", devices["serial"], "and clear the workspace.")
            live = input("Type LIVE to connect read-only, or Return for simulation: ") == "LIVE"
    if live:
        from .sg100_live import Hardware

        if sys.platform != "darwin":
            raise RuntimeError("Mac station requires macOS")
        _lease = Lease()
        adapter = Hardware(**devices)
    else:
        adapter = Simulation()
    server = uvicorn.Server(uvicorn.Config(create_app(adapter), access_log=False))
    url = f"http://127.0.0.1:{sock.getsockname()[1]}"
    print("Live hardware" if live else "Simulator", url, flush=True)

    def open_ui():
        import time

        while not server.started and not server.should_exit:
            time.sleep(0.1)
        if server.started:
            webbrowser.open(url)

    threading.Thread(target=open_ui, daemon=True).start()
    server.run(sockets=[sock])
