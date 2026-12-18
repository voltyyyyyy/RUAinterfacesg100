"""Biyi station-only live profile. Uses native interlocks and the restricted hand sender."""

import json
import sys
import time
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image
from sg100_teleop.camera.realsense_camera import RealSenseCamera
from sg100_teleop.robot.rm65_real import RM65RealBackend
from sg100_teleop.robot.sg100_driver import SG100FeedbackMap
from sg100_teleop.robot.sg100_restricted_avp_backend import SG100RestrictedAVPBackend
from sg100_teleop.robot.sg100_sdk_driver import SG100SDKDriver

from .adapter import Frame
from .sg100 import PART, AdapterError, Simulation


class Hardware(Simulation):
    live = True

    def __init__(self, ip, serial, sdk_dir, feedback_map, head_serial, wrist_serial):
        if not head_serial or not wrist_serial or head_serial == wrist_serial:
            raise ValueError("Two distinct RealSense serials are required")
        self.cameras = {
            role: RealSenseCamera(
                role=role,
                serial=number,
                expected_model="RealSense " + model,
                enable_depth=False,
                ring_size=4,
            )
            for role, number, model in (
                ("head", head_serial, "D455"),
                ("right_wrist", wrist_serial, "D405"),
            )
        }
        from sg100_teleop.control.station_authority import require_motion

        mapping = (
            SG100FeedbackMap(**json.loads(Path(feedback_map).read_text()))
            if feedback_map
            else None
        )
        self.verified = mapping is not None and mapping.validated is True
        self.lease = require_motion()
        if sys.platform == "darwin":
            from .rm_json import MacArm

            self.arm = MacArm(ip)
        else:
            self.arm = RM65RealBackend(ip)
        self.hand = SG100SDKDriver(
            serial,
            sdk_dir=sdk_dir,
            feedback_map=mapping,
            mode7_hardware_validated=self.verified,
        )
        self.active = set()
        self.valid = set()
        self.sending = set()
        self.deadline = 0
        self.gate = None
        try:
            for camera in self.cameras.values():
                camera.start()
            self.arm.connect()
            self.arm.start()
            self.hand.connect()
            self.hand.start()
            self.hand.enter_realtime()
            if self.verified and self.hand.send_mode7_feedback_probe() is None:
                raise AdapterError("Zero-output probe rejected")
            super().__init__()
        except Exception:
            self.disconnect()
            raise

    @property
    def enabled(self):
        return self.active == set(PART)

    def disconnect(self):
        try:
            self.hand.disconnect()
        finally:
            try:
                self.arm.disconnect()
            finally:
                for camera in self.cameras.values():
                    camera.stop()

    def reason(self, arm):
        if arm not in self.active:
            return "Read only — enable hardware"
        return super().reason(arm)

    def read(self, arm):
        with self.lock:
            if arm not in self.valid:
                raise AdapterError(self.fault or "Waiting for verified feedback")
            return super().read(arm)

    def frame(self, camera):
        if camera == "overview":
            return super().frame(camera)
        sample = self.cameras[camera].latest_before(time.monotonic_ns())
        if sample is None:
            return None
        buf = BytesIO()
        Image.fromarray(sample.color_rgb).save(buf, "JPEG", quality=88)
        return Frame(
            jpeg=buf.getvalue(), captured_at=sample.host_receive_monotonic_ns / 1e9
        )

    def render(self, view):
        with self.lock:
            if len(self.valid) != 2 or time.monotonic() - self.stamp > 0.1:
                return None
        return super().render(view)

    def check_cameras(self):
        now = time.monotonic_ns()
        for role, camera in self.cameras.items():
            frame = camera.latest_before(now)
            if frame is None or not 0 <= now - frame.host_receive_monotonic_ns < 500_000_000:
                raise AdapterError(f"Missing or stale {role} camera")

    def enable(self):
        with self.lock:
            if not self.worker.is_alive() or self.enabled:
                raise AdapterError("Hardware unavailable or already enabled")
            if not self.verified:
                raise AdapterError("Validated SG100 feedback map required")
            if len(self.valid) != 2 or time.monotonic() - self.stamp > 0.1:
                if (
                    "sg100" not in self.active
                    and self.hand.send_mode7_feedback_probe() is None
                ):
                    raise AdapterError("Zero-output probe failed")
                raise AdapterError("Waiting for verified feedback — retry enable")
            self.lease.check()
            if sys.platform == "darwin":
                self.check_cameras()
            if "sg100" not in self.active:
                self.goal[6:] = self.q[6:]
                self.candidate = self.q[6:].copy()
                if self.manus:
                    self.manus.since = time.time()
                    self.manus.last = None
                self.gate = SG100RestrictedAVPBackend(
                    self.hand,
                    joint_allowlist=self.hand.hardware_map.software_joint_order,
                )
                if not self.gate.anchor(self.q[6:]).accepted:
                    raise AdapterError("SG100 anchor rejected")
                self.gate.set_enabled(True)
            self.active = set(PART)
            if self.default_pose is None:
                self.default_pose = self.q.copy()
            self.deadline = time.monotonic() + 0.6
            self.fault = ""

    def return_default(self, confirmed=False):
        with self.lock:
            if (
                not confirmed
                or not self.enabled
                or not self.verified
                or self.default_pose is None
            ):
                raise AdapterError("Enable and confirm return to the session default")
            if self.fault or time.monotonic() >= self.deadline:
                raise AdapterError("Check hardware status and heartbeat")
            self.lease.check()
            try:
                self.arm.validate_runtime_return_target(self.default_pose[:6])
                limited = self.gate.command_limit_contract.apply(self.default_pose[6:])
                if not np.allclose(
                    limited.effective_canonical_rad,
                    self.default_pose[6:],
                    atol=1e-8,
                    rtol=0,
                ):
                    raise ValueError("Hand target would be clamped")
            except ValueError as exc:
                raise AdapterError("Default pose exceeds hardware limits") from exc
            # Use the regular guarded senders and keep Stop all interruptible.
            super().return_default(confirmed)
            self.sending.update(PART)

    def check(self, arm):
        super().check(arm)
        if arm not in self.valid or time.monotonic() - self.stamp > 0.1:
            raise AdapterError("Stale hardware feedback")

    def command(self, arm, target):
        # Validate the entire proposed pose before changing the running sender.
        self.check(arm)
        try:
            if arm == "rm65":
                self.arm.validate_runtime_return_target(target)
            else:
                limits = self.gate.command_limit_contract.apply(target)
                if not np.allclose(
                    limits.effective_canonical_rad, target, atol=1e-8, rtol=0
                ):
                    raise ValueError("Hand target would be clamped")
        except ValueError as exc:
            raise AdapterError(
                f"{arm} SDK limit — target unchanged. Try a smaller step."
            ) from exc
        super().command(arm, target)
        self.sending.add(arm)
        self.deadline = time.monotonic() + 0.6

    def advance(self):
        now = time.monotonic()
        samples = (self.arm.joint_state(), self.hand.read_feedback())
        self.valid.clear()
        for key, sample in zip(PART, samples):
            if (
                sample is None
                or not sample.valid
                or not 0
                <= time.monotonic_ns() - sample.received_monotonic_ns
                < 100_000_000
            ):
                continue
            if key == "sg100":
                if self.hand.fault_active:
                    raise AdapterError("SG100 hardware fault")
                if not sample.canonical_valid or sample.currents is None:
                    continue
                if not np.all(np.abs(sample.currents) < 1):
                    raise AdapterError("SG100 current fault")
            elif sample.controller_error:
                raise AdapterError("RM65 controller fault")
            s = PART[key]
            if not np.all((sample.q_rad >= self.lo[s]) & (sample.q_rad <= self.hi[s])):
                continue
            self.valid.add(key)
            self.q[s] = sample.q_rad
            if key not in self.sending and not (
                key == "sg100" and self.manus and self.manus.last
            ):
                self.goal[s] = sample.q_rad

        if len(self.valid) != 2:
            self.fault = (
                "Waiting for valid, in-range RM65 and SG100 feedback"
                if self.verified
                else "SG100 feedback map required"
            )
            if not self.active.issubset(self.valid):
                raise AdapterError("Invalid device feedback")
            if not self.active:
                return
        elif self.fault.startswith("Waiting for valid"):
            self.fault = ""
        previous = getattr(self, "last_cycle", now)
        self.last_cycle = now
        self.stamp = (
            min(
                s.received_monotonic_ns
                for k, s in zip(PART, samples)
                if k in self.valid
            )
            / 1e9
        )
        if not self.active:
            return
        self.lease.check()
        if sys.platform == "darwin":
            self.check_cameras()
        if now > self.deadline:
            raise AdapterError("Control heartbeat expired")
        if "rm65" in self.sending:
            if not self.arm.enabled:
                if getattr(self, "started", False):
                    raise AdapterError("RM65 disarmed")
                self.arm.send_joint_target(self.q[:6].copy())
                self.arm.set_enabled(True)
                self.started = True
            self.arm.send_joint_target(self.goal[:6].copy())
        if self.manus and self.manus.last and "sg100" in self.active:
            self.sending.add("sg100")
        if "sg100" in self.sending:
            tracking = self.manus.last if self.manus else now
            dt = min(0.02, max(0.001, now - previous))
            if self.manus:
                self.candidate = self.goal[6:].copy()
            else:
                self.candidate += np.clip(
                    self.goal[6:] - self.candidate, -0.4 * dt, 0.4 * dt
                )
            result = self.gate.submit(
                self.candidate.copy(), tracking_received_ns=int(tracking * 1e9), dt_s=dt
            )
            if not result.accepted:
                raise AdapterError(result.reason)

    def heartbeat(self):
        with self.lock:
            if self.active:
                self.deadline = time.monotonic() + 0.6

    def stop(self, arm):
        with self.lock:
            super().stop(arm)
            self.active.discard(arm)
            self.sending.discard(arm)
            if arm == "rm65":
                self.started = False
                self.arm.set_enabled(False)
                if self.arm.stop_smooth() and self.arm.stop_immediate():
                    raise AdapterError("RM65 stop failed")
            else:
                self.hand.stop()

    def close(self):
        try:
            try:
                self.stop("rm65")
            finally:
                super().close()
        finally:
            self.disconnect()
