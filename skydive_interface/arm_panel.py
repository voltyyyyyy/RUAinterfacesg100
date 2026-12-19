"""RM65 operator panel with optional independent SG100 control."""
import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import time
from threading import Thread

from .adapter import AdapterError, JogRefused, Preset
from .direct import Direct
from .direct_arm import MacArm


class PanelArm(MacArm):
    max_delta = 20


class ArmPanel(Direct):
    reject_joint_overshoot = True

    def __init__(self, factory, lease, hand_factory=None, *, feeds=None):
        self.lease = lease
        self.origins = {}
        factories = {"rm65": factory}
        if hand_factory:
            factories["sg100"] = hand_factory
        devices = {}
        try:
            for key, connect in factories.items():
                devices[key] = connect()
            super().__init__(devices, feeds=feeds, factories=factories)
        except Exception:
            for device in devices.values():
                device.close()
            raise
        if hand_factory:
            names = ("Thumb CMC", "Thumb MCP", "Thumb IP", "Index lateral", "Index PIP",
                     "Index DIP", "Middle PIP", "Middle DIP", "Ring lateral", "Ring PIP", "Ring DIP")
            hand = self.arms["sg100"]
            joints = tuple(j.model_copy(update={"name": f"J{i} · {name}"})
                           for i, (j, name) in enumerate(zip(hand.joints, names, strict=True), 1))
            self.arms["sg100"] = hand.model_copy(update={"joints": joints, "max_step_deg": 20})
        presets = dict(self.capabilities.presets)
        presets["XXL"] = Preset(mm=1, deg=20, grip=1)
        self.capabilities = self.capabilities.model_copy(update={
            "single_step": True, "presets": presets, "arms": tuple(self.arms.values()),
        })

    def read(self, arm):
        # Use the same measured origin as Control._apply, including encoder noise.
        reading = super().read(arm)
        self.origins[arm] = reading.measured.joints_deg
        return reading

    def set_joint(self, arm, joint, position_deg):
        with self.lock:
            if arm not in self.armed or arm in self.faults:
                raise AdapterError("Motion disabled")
            if arm in self.targets:
                raise JogRefused("Wait for the current move to finish")
            self.lease.check()
            device = self.devices[arm]
            if arm == "rm65" and not device.settled():
                raise JogRefused("Controller is busy")
            specs = self.arms[arm].joints
            if not 1 <= joint <= len(specs):
                raise AdapterError("Unknown joint")
            if time.monotonic() - self.last_poll.get(arm, 0) > .1:
                raise JogRefused("Refresh joint feedback")
            q = self.origins[arm]
            i = joint - 1
            if not specs[i].min_deg <= position_deg <= specs[i].max_deg:
                raise JogRefused("Joint limit exceeded")
            target = list(q)
            target[i] = round(position_deg, 3) if arm == "rm65" else position_deg
            if abs(target[i] - q[i]) > 20.000001:
                raise JogRefused("Feedback changed. Check the joint angle")
            goal = {i: target[i]}
            self.targets[arm] = goal
            self.messages.pop(arm, None)
            try:
                device.move(joint, target)
                Thread(target=self._monitor, args=(arm, goal, q), daemon=True).start()
            except JogRefused:
                self.targets.pop(arm, None)
                raise
            except Exception as exc:
                self._fault(arm, str(exc))
                raise AdapterError(f"{arm.upper()} command failed. Check controller") from exc

    # SDK V3 logical angles, before the SDK applies left/right motor signs.
    # Unlike the simulation, V3 uses positive flexion for middle PIP (J7).
    # Keep index lateral off its 0° stop during flexion and after unloading.
    poses = {
        "grasp": (90, -70, 55, -2, 85, 65, 85, 65, 0, 85, 65),
        "relax": (80, -110, 0, -2, 0, 0, 0, 0, 0, 0, 0),
    }

    def gesture(self, name):
        arm = "sg100"
        with self.lock:
            if arm not in self.armed or arm in self.faults or arm in self.targets:
                raise JogRefused("SG100 unavailable or busy")
            self.lease.check()
            pose = self.poses[name]
            for j, angle in zip(self.arms[arm].joints, pose, strict=True):
                if not j.min_deg <= angle <= j.max_deg:
                    raise JogRefused(f"{j.name} outside SDK range")
            # Keep every interpolated command inside the SDK limits.
            measured = self.sample(arm)
            origin = [max(j.min_deg, x) for j, x in zip(
                self.arms[arm].joints, measured, strict=True)]
            self.last_poll[arm] = time.monotonic()
            goal = dict(enumerate(pose))
            self.targets[arm] = goal
            self.messages.pop(arm, None)
            try:
                # A finger at -8° to -10° cannot reach the first positive
                # waypoint under the 8° lead cap. Request only the legal
                # starting pose once, then let feedback gate all further travel.
                if name == "grasp" and measured != origin:
                    self.devices[arm].move_pose(origin)
                Thread(target=self._monitor, args=(arm, goal, origin, pose), daemon=True).start()
            except Exception as exc:
                self._fault(arm, str(exc))
                raise AdapterError("SG100 gesture failed") from exc

    def _fault(self, arm, reason):
        self.messages[arm] = reason
        self.faults.add(arm)
        try:
            self.stop(arm)
        finally:
            self.armed.discard(arm)

    def _monitor(self, arm, goal, origin, pose=None):
        i, angle = next(iter(goal.items()))
        started = time.monotonic()
        interval = .025 if arm == "sg100" else .04
        if pose is not None:
            interval = .01
            travel = [end - x for x, end in zip(origin, pose, strict=True)]
            duration = max(.3, max(map(abs, travel)) / 60)
            elapsed = 0.
            previous = last_advance = started
            waypoint = origin
            remaining = list(map(abs, travel))
            progressed = [started] * len(pose)
        while True:
            time.sleep(interval)
            with self.lock:
                if self.targets.get(arm) is not goal:
                    return
                try:
                    self.lease.check()
                    now = time.monotonic()
                    if now - self.last_poll[arm] > .6 or now - started > 8:
                        raise AdapterError("Jog timed out")
                    q = self.sample(arm)
                    if pose is not None:
                        now = time.monotonic()
                        if now - self.last_poll[arm] > .6 or now - started > 8:
                            raise AdapterError("Gesture timed out")
                        # One smoothstep curve for all fingers. Drop lost time on
                        # slow reads or contact so we never jump ahead to catch up.
                        dt = min(now - previous, .035)
                        previous = now
                        error = max(abs(x - y) for x, y in zip(q, waypoint))
                        # A short-travel joint may stall without ever hitting the lead cap.
                        for k, x in enumerate(q):
                            gap = abs(pose[k] - x)
                            if abs(waypoint[k] - x) <= 2 or gap <= remaining[k] - .5:
                                remaining[k] = gap
                                progressed[k] = now
                        if elapsed == duration and error <= 2:
                            self.messages[arm] = "已到位 · 已卸力"
                        elif now - min(last_advance, min(progressed)) >= .6:
                            self.messages[arm] = "未到位 · 已停止并卸力"
                        elif error > 10:
                            self.messages[arm] = "跟随偏差过大 · 已停止并卸力"
                        elif elapsed < duration:
                            next_time = min(duration, elapsed + dt)
                            t = next_time / duration
                            blend = t * t * (3 - 2 * t)
                            target = [x + d * blend for x, d in zip(origin, travel)]
                            if next_time == duration:
                                target = list(pose)
                            # Bound the lead for every joint, including stalled ones.
                            if max(abs(x - y) for x, y in zip(q, target)) <= 8:
                                self.devices[arm].move_pose(target)
                                waypoint = target
                                elapsed = next_time
                                last_advance = now
                            continue
                        else:
                            continue
                        self.devices[arm].release()
                        self.targets.pop(arm)
                        return
                    if arm == "sg100":
                        # The SDK repeats the target until replaced. End the
                        # single jog without inferring limits from position error.
                        if time.monotonic() - started >= .6:
                            self.devices[arm].release()
                            self.targets.pop(arm)
                            return
                        continue
                    for k, measured in enumerate(q):
                        end = angle if k == i else origin[k]
                        if not min(origin[k], end) - .3 <= measured <= max(origin[k], end) + .3:
                            raise AdapterError("Unexpected joint travel")
                    if now - started >= .1 and self.devices[arm].settled():
                        if abs(q[i] - angle) > .1:
                            raise AdapterError("Stopped short of target")
                        self.targets.pop(arm)
                        return
                except Exception as exc:
                    self._fault(arm, str(exc))
                    return


def main():
    import uvicorn
    from .mac_station import Lease
    from .server import create_app

    def connect():
        device = PanelArm(os.environ.get("RM65_HOST", "192.168.1.18"))
        try:
            info = device.request("get_arm_software_info")
            if info.get("Product_version", "").split("-")[0] != "RM65":
                raise AdapterError("Expected RM65")
            device.read()
            if not device.settled():
                raise AdapterError("Controller is busy")
            return device
        except Exception:
            device.close()
            raise

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mac-cameras", action="store_true")
    parser.add_argument("--sg100-port")
    parser.add_argument("--side", choices=("L", "R"))
    args = parser.parse_args()
    if bool(args.sg100_port) != bool(args.side):
        parser.error("Specify both --sg100-port and --side")

    def connect_hand():
        from .direct_hand import NativeHand
        sdk = Path(os.environ.get("SG100_SDK_DIR", Path.home() / "Desktop/SG100_SDK"))
        return NativeHand(Path("build/libsg100_control.dylib"), sdk, args.side, args.sg100_port)

    from .mac_cameras import external_feeds
    with ExitStack() as stack:
        lease = Lease()
        feeds = external_feeds(stack) if args.mac_cameras else {}
        adapter = ArmPanel(connect, lease, connect_hand if args.sg100_port else None, feeds=feeds)
        try:
            uvicorn.run(create_app(adapter), host="127.0.0.1", port=8780, access_log=False)
        finally:
            adapter.close()
            for device in adapter.devices.values():
                device.close()


if __name__ == "__main__":
    main()
