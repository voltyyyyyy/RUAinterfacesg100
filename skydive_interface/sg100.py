"""Biyi RM65 + SG100 profile. Angles inside this module are canonical radians."""

import logging
import os
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from importlib.util import module_from_spec, spec_from_file_location
from io import BytesIO
from pathlib import Path
from threading import Event, RLock, Thread

import mujoco as mj
import numpy as np
from PIL import Image
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation
from sg100_teleop.robot import joint_trajectory_safety as trajectory
from sg100_teleop.robot.sg100_driver import SG100HardwareMap
from sg100_teleop.sim.camera_observations import validate_camera_observation_contract

from .adapter import (
    AdapterError,
    Arm,
    Camera,
    Capabilities,
    Frame,
    Joint,
    Pose,
    Position,
    Reading,
    RobotAdapter,
)

ASSETS = Path(trajectory.__file__).parents[1] / "assets"
PART = {"rm65": slice(0, 6), "sg100": slice(6, 17)}
OPEN = np.deg2rad([80, -110, 0, 0, 0, 0, 0, 0, 0, 0, 0])
CLOSED = np.deg2rad([90, -70, 55, 0, 85, 65, -85, 65, 0, 85, 65])
NAMES = [
    "Thumb CMC",
    "Thumb MCP",
    "Thumb IP",
    "Index lateral",
    "Index PIP",
    "Index DIP",
    "Middle PIP",
    "Middle DIP",
    "Ring lateral",
    "Ring PIP",
    "Ring DIP",
]


def opening(q):
    span = CLOSED - OPEN
    return float(np.clip(100 * (1 - (q - OPEN) @ span / (span @ span)), 0, 100))


class Manus:
    def __init__(self):
        root = (
            Path(os.getenv("GLOVESIM_ROOT", Path.home() / "gloveSim"))
            / "practical_operation"
        )
        spec = spec_from_file_location(
            "sg_retarget", root / "fixed_retarget_constrained.py"
        )
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        self.mapper = module.Retarget(root / "right_hand_constrained.json")
        self.mapping = SG100HardwareMap()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 5019))
        self.sock.setblocking(False)
        self.since = time.time()
        self.session = None
        self.seq = self.skeleton = -1
        self.last = None

    def poll(self):
        latest = None
        for _ in range(32):
            try:
                packet = self.sock.recv(8192)
            except BlockingIOError:
                break
            try:
                f = packet.decode("ascii").split()
                if (
                    len(f) != 33
                    or f[:2] != ["SGRIGHTCON4", self.mapper.fingerprint]
                    or f[5:7] != [str(self.mapper.config["glove_id"]), "R"]
                    or self.session not in (None, f[2])
                ):
                    continue
                seq, skeleton = int(f[3]), int(f[28])
                now = time.time()
                times = [float(f[4]), float(f[27])]
                if (
                    seq <= self.seq
                    or skeleton <= self.skeleton
                    or not all(t > self.since and 0 <= now - t < 0.1 for t in times)
                ):
                    continue
                q = self.mapper.direct(f[7:27])
                q[:3] = np.deg2rad(np.array(f[29:32], float))
                if not np.all(
                    (q >= self.mapper.lo - 1e-6) & (q <= self.mapper.hi + 1e-6)
                ):
                    continue
                # Invert outbound SDK goals only, never encoder feedback.
                latest = self.mapping.actual_to_canonical(q)
                self.seq, self.skeleton, self.session = seq, skeleton, f[2]
                self.last = time.monotonic() - (now - min(times))
            except (ValueError, OverflowError):
                continue
        return latest


VIEWS = {
    "head": "workstation_front",
    "right_wrist": "wrist_camera",
    "overview": "overview",
}


def compact_visuals(spec, root):
    """Cluster nearby STL vertices for display. Leave joint frames and colliders alone."""
    triangle = np.dtype([("normal", "<f4", 3), ("xyz", "<f4", (3, 3)), ("attr", "<u2")])
    for mesh in spec.meshes:
        if not mesh.name.startswith("sg100_") or not mesh.file.lower().endswith(".stl"):
            continue
        path = root / mesh.file
        xyz = np.fromfile(path, dtype=triangle, offset=84)["xyz"].reshape(-1, 3)
        cells = np.rint(xyz / 0.0013).astype(np.int64)
        keys = cells @ np.array([1, 4096, 4096**2])
        _, indices, ids = np.unique(keys, return_index=True, return_inverse=True)
        faces = ids.reshape(-1, 3)
        a, b, c = faces.T
        faces = faces[(a != b) & (a != c) & (b != c)]
        mesh.file = ""
        mesh.content_type = ""
        mesh.uservert = xyz[indices].ravel()
        mesh.userface = faces.ravel()


def station_model():
    root = ASSETS / "rm65_sg100/mjcf"
    spec = mj.MjSpec.from_file(str(root / "rm65_sg100_realworld_teleop_scene.xml"))
    compact_visuals(spec, root)
    spec.worldbody.add_camera(
        name="overview",
        pos=[0.98, -1.12, 0.87],
        xyaxes=[1.12, 0.72, 0, -0.52, 0.809, 1.7728],
        fovy=45,
    )
    spec.worldbody.add_geom(
        type=mj.mjtGeom.mjGEOM_PLANE,
        pos=[0, 0, -0.65],
        size=[0, 0, 0.1],
        rgba=[0.065, 0.09, 0.13, 1],
        contype=0,
        conaffinity=0,
    )
    # A 10 cm reference grid and a tabletop edge give the overview scale.
    for i in range(-5, 6):
        for pos, size in [
            ([0.25 + i * 0.1, 0, 0], [0.0006, 0.5, 0.0002]),
            ([0.25, i * 0.1, 0], [0.5, 0.0006, 0.0002]),
        ]:
            pos[2] = 0.001
            spec.worldbody.add_geom(
                type=mj.mjtGeom.mjGEOM_BOX,
                pos=pos,
                size=size,
                rgba=[0.25, 0.32, 0.4, 1],
                contype=0,
                conaffinity=0,
            )
    spec.worldbody.add_geom(
        type=mj.mjtGeom.mjGEOM_BOX,
        pos=[0.25, 0, -0.02],
        size=[0.5, 0.5, 0.02],
        rgba=[0.17, 0.21, 0.26, 1],
        contype=0,
        conaffinity=0,
    )
    model = spec.compile()
    model.vis.quality.offsamples = 2
    validate_camera_observation_contract(model)
    model.vis.headlight.ambient[:] = 0.12
    model.vis.headlight.diffuse[:] = 0.45
    model.light_ambient[:] = 0.18
    model.light_diffuse[:] = 0.42
    return model


class Simulation(RobotAdapter):
    live = False
    reject_joint_overshoot = True

    def __init__(self):
        self.model = station_model()
        self.data = mj.MjData(self.model)
        self.tcp = self.model.body("sg100_base_link").id
        names = [self.model.joint(i).name for i in range(self.model.nq)]
        if names != [f"joint_{i}" for i in range(1, 7)] + list(
            SG100HardwareMap().software_joint_order
        ):
            raise ValueError("Unexpected RM65 or SG100 model order")
        self.lo, self.hi = self.model.jnt_range.T.copy()
        self.hi[7] = np.deg2rad(-65)
        self.lo[9], self.lo[14] = 0, np.deg2rad(-15)
        self.hi[9] = np.deg2rad(15)
        self.lo[[8, 11, 13, 16]] = np.deg2rad([-30, 0, 0, 0])
        joints = tuple(
            Joint(name=n, min_deg=np.rad2deg(a), max_deg=np.rad2deg(b))
            for n, a, b in zip([f"J{i}" for i in range(1, 7)] + NAMES, self.lo, self.hi)
        )
        self.capabilities = Capabilities(
            name="RM65 + SG100",
            mode="live" if self.live else "simulator",
            arms=(
                Arm(id="rm65", name="RM65 arm", joints=joints[:6], cartesian=True),
                Arm(
                    id="sg100", name="SG100 right hand", joints=joints[6:], gripper=True
                ),
            ),
            cameras=(
                Camera(id="head", name="Tabletop", fps=24),
                Camera(id="right_wrist", name="Wrist", fps=24),
                Camera(
                    id="overview", name="MuJoCo · Overview", fps=20, stale_after_ms=750
                ),
            ),
        )
        self.q = np.r_[np.deg2rad([-12, -42, -88, 0, 35, 90]), OPEN]
        self.default_pose = None if self.live else self.q.copy()
        self.goal = self.q.copy()
        self.limiter = trajectory.JointTrajectorySafetyLimiter(
            self.lo[:6], self.hi[:6], 0.8, 3, 0
        )
        self.limiter.reset(self.q[:6])
        self.lock = RLock()
        self.manus = None
        self.fault = ""
        self.stamp = time.monotonic()
        self.ended = Event()
        self.pool = ThreadPoolExecutor(1)
        self.renderer = None
        self.cache = {}
        self.mask_cameras = {}
        self.worker = Thread(target=self.run, daemon=True)
        self.worker.start()

    def run(self):
        while not self.ended.wait(0.01):
            with self.lock:
                try:
                    if self.manus:
                        if (
                            self.manus.last
                            and time.monotonic() - self.manus.last >= 0.1
                        ):
                            self.stop("sg100")
                            self.fault = "MANUS stale — select MANUS again"
                        elif (q := self.manus.poll()) is not None:
                            self.goal[6:] = q.clip(self.lo[6:], self.hi[6:])
                    self.advance()
                except Exception as exc:
                    logging.getLogger(__name__).exception("Control loop stopped")
                    self.fault = (
                        str(exc)
                        if isinstance(exc, AdapterError)
                        else type(exc).__name__
                    ) + " — control stopped"
                    for key in PART:
                        try:
                            self.stop(key)
                        except Exception:
                            logging.getLogger(__name__).exception(
                                "Failed to stop %s", key
                            )
                            self.fault = "Stop failed — check devices"
                    return

    def advance(self):
        now = time.monotonic()
        dt = min(0.04, now - self.stamp)
        if dt <= 0:
            return
        self.q[:6] = self.limiter.update(self.goal[:6], dt)
        self.q[6:] += np.clip(self.goal[6:] - self.q[6:], -dt * 1.5, dt * 1.5)
        self.stamp = now

    def fk(self, q):
        self.data.qpos[:6] = q
        mj.mj_forward(self.model, self.data)
        return self.data.xpos[self.tcp].copy(), Rotation.from_matrix(
            self.data.xmat[self.tcp].reshape(3, 3)
        )

    def position(self, arm, q):
        if arm == "sg100":
            return Position(joints_deg=np.rad2deg(q), gripper_pct=opening(q))
        p, r = self.fk(q)
        return Position(
            joints_deg=np.rad2deg(q),
            cartesian=Pose(
                position_mm=p * 1000, rpy_deg=r.as_euler("xyz", degrees=True)
            ),
        )

    def reason(self, arm):
        if not self.worker.is_alive():
            return self.fault or "Stopped"
        if arm == "sg100" and self.manus:
            return "MANUS tracking" if self.manus.last else "Waiting for MANUS"
        return ""

    def read(self, arm):
        with self.lock:
            reason = self.reason(arm)
            s = PART[arm]
            return Reading(
                target=self.position(arm, self.goal[s]),
                measured=self.position(arm, self.q[s]),
                ready=not reason,
                reason=reason,
            )

    def check(self, arm):
        reason = self.reason(arm)
        if reason:
            raise AdapterError(reason)

    def command(self, arm, target):
        self.check(arm)
        self.goal[PART[arm]] = target

    def set_joint(self, arm, joint, position_deg):
        with self.lock:
            candidate = self.goal[PART[arm]].copy()
            candidate[joint - 1] = np.deg2rad(position_deg)
            self.command(arm, candidate)

    def set_gripper(self, arm, position_pct):
        with self.lock:
            self.command(arm, CLOSED + (OPEN - CLOSED) * position_pct / 100)

    def move(self, arm, direction, amount, free_angle):
        with self.lock:
            self.check(arm)
            seed = self.goal[:6].copy()
            p, r = self.fk(seed)
            if direction in ("roll", "pitch", "yaw"):
                axis = {"roll": "x", "pitch": "y", "yaw": "z"}[direction]
                r = Rotation.from_euler(axis, amount, degrees=True) * r
                free_angle = False
            else:
                i = ("forward", "back", "left", "right", "up", "down").index(direction)
                p[i // 2] += (-1) ** i * amount / 1000

            def error(q):
                pos, rot = self.fk(q)
                return np.r_[
                    pos - p,
                    np.zeros(3) if free_angle else 0.2 * (rot * r.inv()).as_rotvec(),
                    0.0001 * (q - seed),
                ]

            result = least_squares(
                error, seed, bounds=(self.lo[:6], self.hi[:6]), max_nfev=30
            )
            if (
                np.linalg.norm(result.fun[:6]) > 0.0002
                or max(abs(result.x - seed)) > 0.35
            ):
                raise AdapterError(
                    "Unreachable or discontinuous move — try a smaller step"
                )
            self.command(arm, result.x)

    def switch(self, source):
        with self.lock:
            if not self.worker.is_alive():
                raise AdapterError("Restart the stopped controller")
            if source == "manus":
                try:
                    self.manus = Manus()
                except Exception as exc:
                    raise AdapterError(
                        "Check gloveSim and local UDP port 5019"
                    ) from exc
            self.fault = ""

    def status(self):
        with self.lock:
            return {
                "source": "manus" if self.manus else "manual",
                "fault": self.fault,
                "age_ms": round((time.monotonic() - self.stamp) * 1000),
                "enabled": not self.live or self.enabled,
            }

    def return_default(self, confirmed=False):
        with self.lock:
            if self.default_pose is None or (self.live and not confirmed):
                raise AdapterError("Default pose unavailable or unconfirmed")
            for arm in PART:
                self.check(arm)
            self.goal[:] = self.default_pose

    def stop(self, arm):
        with self.lock:
            self.goal[PART[arm]] = self.q[PART[arm]]
            if arm == "rm65":
                self.limiter.reset(self.q[:6])
            elif self.manus:
                self.manus.sock.close()
                self.manus = None

    def render(self, view):
        with self.lock:
            q = self.q.copy()
            stamp = self.stamp
        cached = self.cache.get(view)
        if cached and np.array_equal(q, cached[0]):
            # Reconfirm a stationary pose without re-rendering or streaming duplicates.
            if stamp - cached[1].captured_at < 0.35:
                return cached[1]
            frame = Frame(jpeg=cached[1].jpeg, captured_at=stamp)
            self.cache[view] = (q, frame)
            return frame
        if self.renderer is None:
            from .processed import context_lock

            with context_lock:
                self.renderer = mj.Renderer(self.model, height=360, width=480)
            self.scene = mj.MjData(self.model)
        self.scene.qpos[:] = q
        mj.mj_forward(self.model, self.scene)
        self.renderer.update_scene(self.scene, VIEWS[view])
        self.renderer.scene.flags[mj.mjtRndFlag.mjRND_CULL_FACE] = False
        buf = BytesIO()
        Image.fromarray(self.renderer.render()).save(buf, "JPEG", quality=82)
        frame = Frame(jpeg=buf.getvalue(), captured_at=stamp)
        self.cache[view] = (q, frame)
        return frame

    def render_classes(self, view):
        from .processed import MaskCamera

        if self.live:
            raise AdapterError("Class rendering requires simulation")
        with self.lock:
            if self.ended.is_set():
                raise AdapterError("Simulator closed")
            if view not in self.mask_cameras:
                self.mask_cameras[view] = MaskCamera(VIEWS[view])
            camera = self.mask_cameras[view]
        return camera.capture(self)

    def frame(self, camera):
        return self.pool.submit(self.render, camera).result()

    def close(self):
        self.ended.set()
        self.worker.join()
        self.stop("sg100")
        if self.renderer:
            self.pool.submit(self.renderer.close).result()
        self.pool.shutdown()
        for camera in self.mask_cameras.values():
            camera.close()
        self.mask_cameras.clear()
