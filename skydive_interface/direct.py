"""Local joint jog console for one RM65 and/or one SG100."""
import argparse
from contextlib import ExitStack
import logging
import sys
from pathlib import Path
from threading import RLock, Thread
import time

import uvicorn

from .adapter import AdapterError, Arm, Capabilities, JogRefused, Joint, Position, Preset, Reading, RobotAdapter
from .direct_arm import ArmJSON, ArmSDK, MacArm
from .direct_hand import Hand, HandIdle
from .server import create_app


class Direct(RobotAdapter):
    def __init__(self, devices, enabled=False, feeds=None, factories=None):
        self.feeds = feeds or {}
        self.devices = devices
        self.factories = factories or {}
        self.armed = set(devices) if enabled else set()
        self.targets = {}
        self.messages = {}
        self.blocked = {key: {} for key in devices}
        self.last_poll = {}
        self.lock = RLock()
        self.faults = set()
        self.offline = {}
        self.hand_retry_at = 0
        self.arms = {}
        for key, device in devices.items():
            limits = device.limits
            if len(limits) != {"rm65": 6, "sg100": 11}[key]:
                raise AdapterError(f"Unexpected {key} joint count")
            self.arms[key] = Arm(id=key, name=key.upper(), joints=tuple(
                Joint(name=f"J{i}", min_deg=lo, max_deg=hi)
                for i, (lo, hi) in enumerate(limits, 1)))
        if not devices:
            # Only joint labels are displayed. No limits or measurements are available.
            for key, count in (("rm65", 6), ("sg100", 11)):
                self.arms[key] = Arm(id=key, name=key.upper(), joints=tuple(
                    Joint(name=f"J{i+1}", min_deg=-180, max_deg=180) for i in range(count)))
        self.capabilities = Capabilities(
            cameras=tuple(feed.camera for feed in self.feeds.values()),
            name=("Joint control · " if enabled or factories else "Preview · ") + " + ".join(a.name for a in self.arms.values()),
            mode="live", ui_control=bool(self.factories), arms=tuple(self.arms.values()),
            presets={name: Preset(mm=1, deg=angle, grip=1) for name, angle in
                     (("Fine", .25), ("Normal", 1), ("Medium", 3), ("Large", 5), ("XL", 10))})

    def configure(self, arm, action):
        with self.lock:
            if arm not in self.factories:
                raise AdapterError("Device not configured")
            if action == "enable":
                if arm in self.faults or arm in self.offline:
                    raise AdapterError("Reconnect after fault")
                try:
                    self.sample(arm)
                except HandIdle:
                    self.devices[arm].probe()
                    try:
                        self.sample(arm)
                    except Exception:
                        self.devices[arm].stop()
                        raise
                self.messages.pop(arm, None)
                self.armed.add(arm)
                return
            self.stop(arm)
            self.armed.discard(arm)
            self.offline.pop(arm, None)
            if action == "retry":
                self.faults.add(arm)
                previous = self.devices.pop(arm, None)
                if previous:
                    previous.close()
                try:
                    device = self.factories[arm]()
                    self.devices[arm] = device
                    expected = [(j.min_deg, j.max_deg) for j in self.arms[arm].joints]
                    if list(device.limits) != expected:
                        raise AdapterError("Limits changed. Restart required")
                    try:
                        self.sample(arm)
                    except HandIdle:
                        pass  # Connected, but only an explicit Enable may probe the hand.
                    self.faults.discard(arm)
                except Exception as exc:
                    raise AdapterError(f"Reconnect failed: {exc}") from exc

    def frame(self, camera):
        return self.feeds[camera].latest

    def sample(self, arm):
        if arm not in self.devices:
            raise AdapterError("Disconnected · Retry" if self.factories else "Disconnected · Camera preview")
        start = time.monotonic()
        try:
            q = list(self.devices[arm].read())
            specs = self.arms[arm].joints
            if time.monotonic() - start > .1 or len(q) != len(specs):
                raise AdapterError("Stale or incomplete joint feedback")
            for i, (j, v) in enumerate(zip(specs, q), 1):
                # Relaxed fingers can be pushed back past zero without a command.
                low = -10 if arm == "sg100" and j.min_deg == 0 else j.min_deg
                if not low <= v <= j.max_deg:
                    raise AdapterError(f"J{i} feedback {v:.3f}° outside {low:g}° to {j.max_deg:g}°")
            return q
        except HandIdle:
            if arm in self.targets:
                self.stop(arm)
            self.armed.discard(arm)
            raise
        except Exception as exc:
            if arm in self.armed:
                self.messages[arm] = str(exc)
                self.faults.add(arm)
                self.stop(arm)
                self.armed.discard(arm)
            raise AdapterError(f"{arm} feedback unavailable: {exc}") from exc

    def read(self, arm):
        with self.lock:
            if arm in self.offline:
                # Reopen only the configured serial port. Never replay a target or enable.
                if (arm != "sg100" or self.armed or self.targets or
                        time.monotonic() < self.hand_retry_at):
                    raise AdapterError(self.offline[arm])
                try:
                    self.configure(arm, "retry")
                except AdapterError as exc:
                    self.offline[arm] = str(exc)
                    self.hand_retry_at = time.monotonic() + 3
                    raise
            try:
                q = self.sample(arm)
                self.last_poll[arm] = time.monotonic()
            except HandIdle as exc:
                if arm in self.faults:
                    reason = self.messages.get(arm, "Hand fault")
                    raise AdapterError(f"{reason} · Retry before Enable") from exc
                raise
            except AdapterError as exc:
                if self.factories:
                    self.offline[arm] = str(exc)
                    if arm == "sg100":
                        self.hand_retry_at = time.monotonic() + 3
                raise
            ready = arm in self.armed and arm not in self.faults
            reason = "Reconnect after fault" if arm in self.faults else "Motion disabled"
            if not ready and arm in self.messages:
                reason = self.messages[arm] + " · " + reason
            target = q.copy()
            for i, angle in self.targets.get(arm, {}).items():
                target[i] = angle
            return Reading(blocked_directions=self.blocked[arm], measured=Position(joints_deg=q),
                           target=Position(joints_deg=target),
                           ready=ready, reason=self.messages.get(arm, "") if ready else reason)

    def moving(self, arm):
        with self.lock:
            return arm in self.targets

    def set_joint(self, arm, joint, position_deg):
        with self.lock:
            if arm not in self.armed or arm in self.faults:
                raise AdapterError("Motion disabled")
            specs = self.arms[arm].joints
            if not 1 <= joint <= len(specs):
                raise AdapterError("Unknown joint")
            i = joint - 1
            q = self.sample(arm)
            if self.blocked[arm].get(joint, 0) * (position_deg - q[i]) > 0:
                raise JogRefused("Move away from the limit first")
            if not specs[i].min_deg <= position_deg <= specs[i].max_deg:
                raise JogRefused("Joint limit exceeded")
            # One latest target per joint, never a backlog of relative commands.
            # Limit the total outstanding travel across the device, including
            # other joints already requested in the same burst.
            goal = self.targets.get(arm)
            outstanding = sum(abs(v-q[k]) for k, v in (goal or {}).items() if k != i)
            if outstanding + abs(position_deg-q[i]) > 10.05:
                raise JogRefused("Wait for feedback · 10° pending travel limit")
            if goal is not None:
                goal[i] = position_deg
                return
            goal = {i: position_deg}
            self.targets[arm] = goal
            self.messages.pop(arm, None)
            self.last_poll[arm] = time.monotonic()
            try:
                waypoint = self._send(arm, joint, q, position_deg)
                Thread(target=self._track, args=(arm, joint, goal, waypoint, q[i]), daemon=True).start()
            except JogRefused:
                raise
            except Exception as exc:
                self.faults.add(arm)
                self.stop(arm)
                raise AdapterError(f"{arm} command failed: {exc}") from exc

    def _send(self, arm, joint, measured, destination):
        i = joint - 1
        waypoint = measured.copy()
        waypoint[i] = min(measured[i]+1, max(measured[i]-1, destination))
        if waypoint[i] < self.arms[arm].joints[i].min_deg:
            self.targets.pop(arm, None)
            if isinstance(self.devices[arm], Hand):
                self.devices[arm].release()
            raise JogRefused("Let the finger return within 1° of its minimum")
        try:
            self.devices[arm].move(joint, waypoint)
        except JogRefused as exc:
            # Only an explicit rejection with no active trajectory reaches here.
            # Verify fresh, fault-free feedback before leaving control enabled.
            after = self.sample(arm)
            if any(abs(a-b) > .1 for a, b in zip(after, measured)):
                raise AdapterError("RM65 moved during rejection") from exc
            direction = 1 if waypoint[i] > measured[i] else -1
            self._block_direction(arm, joint, direction, str(exc))
            raise JogRefused(self.messages[arm]) from exc
        return waypoint[i]

    def _block_direction(self, arm, joint, direction, reason):
        if self.blocked[arm].get(joint) == -direction:
            raise AdapterError(f"J{joint} cannot retreat")
        self.targets.pop(arm)
        self.blocked[arm][joint] = direction
        self.messages[arm] = f"J{joint} {reason} · Reverse available"

    def _track(self, arm, joint, goal, waypoint, origin):
        # The goal object is the cancellation token. Stop invalidates it under
        # the same lock used for the final feedback check and each SDK write.
        i = joint - 1
        device = self.devices.get(arm)
        started = sent = time.monotonic()
        while True:
            time.sleep(.025)
            with self.lock:
                if self.targets.get(arm) is not goal:
                    return
                try:
                    now = time.monotonic()
                    if now - self.last_poll[arm] > .6 or now - started > 8:
                        raise AdapterError("Jog timed out")
                    q = self.sample(arm)
                    error = abs(q[i] - waypoint)
                    if error > 1.1:
                        raise AdapterError("Tracking error exceeded 1.1°")
                    spec = self.arms[arm].joints[i]
                    direction = 1 if waypoint > origin else -1
                    boundary = spec.max_deg if direction > 0 else spec.min_deg
                    at_limit = waypoint == boundary
                    settled = error <= .1 and now - sent >= .06
                    if settled and isinstance(device, ArmJSON):
                        settled = device.settled()
                    if not settled:
                        if now - sent <= .6:
                            continue
                        logging.warning("%s J%d target %.3f°, measured %.3f°, limit %.3f°",
                                        arm, joint, waypoint, q[i], boundary)
                        # Never push through a short step. Cancel pending motion,
                        # then require fresh, stationary feedback before retreat.
                        progressed = (q[i] - origin) * direction > .1
                        if at_limit or progressed or isinstance(device, (ArmJSON, Hand)):
                            if isinstance(device, Hand):
                                device.release()
                            else:
                                device.stop()
                            time.sleep(.03)
                            after = self.sample(arm)
                            stable = max(abs(a-b) for a, b in zip(after, q)) <= .1
                            if stable and (not isinstance(device, ArmJSON) or device.settled()):
                                self._block_direction(arm, joint, direction, "stopped short")
                                return
                        raise AdapterError(f"J{joint} did not reach target")
                    if at_limit or (goal[i] == boundary and abs(q[i]-boundary) <= .1):
                        self.blocked[arm][joint] = direction
                    elif (q[i]-origin) * self.blocked[arm].get(joint, 0) < 0:
                        self.blocked[arm].pop(joint, None)
                    if waypoint == goal[i] or abs(q[i]-goal[i]) <= .1:
                        del goal[i]
                        if not goal:
                            if isinstance(device, Hand):
                                device.release()
                            self.targets.pop(arm)
                            return
                        i = next(iter(goal))
                        joint = i + 1
                    # Read again after a controller query to keep the next
                    # single-joint command anchored to fresh measured angles.
                    if isinstance(device, ArmJSON):
                        q = self.sample(arm)
                    if sum(abs(v-q[k]) for k, v in goal.items()) > 10.1:
                        raise AdapterError("Feedback moved outside pending travel limit")
                    if time.monotonic() - self.last_poll[arm] > .6:
                        raise AdapterError("Dashboard feedback expired")
                    origin = q[i]
                    waypoint = self._send(arm, joint, q, goal[i])
                    sent = time.monotonic()
                except JogRefused:
                    return  # _send already cancelled the entire burst.
                except Exception as exc:
                    logging.warning("%s jog stopped: %s", arm, exc)
                    self.messages[arm] = str(exc)
                    if self.targets.get(arm) is goal:
                        try:
                            self.stop(arm)
                            self.armed.discard(arm)
                        except AdapterError:
                            logging.exception("Stop failed")
                    return

    def end_hold(self, arm):
        with self.lock:
            if arm not in self.targets:
                return
            if isinstance(self.devices[arm], Hand):
                try:
                    self.devices[arm].release()
                    self.targets.pop(arm)
                    return
                except Exception:
                    logging.exception("Zero-output release failed")
            self.stop(arm)

    def stop(self, arm):
        with self.lock:
            self.targets.pop(arm, None)
            if arm in self.armed:
                try:
                    self.devices[arm].stop()
                except Exception as exc:
                    self.faults.add(arm)
                    raise AdapterError(f"{arm} stop failed") from exc

    def close(self):
        with self.lock:
            for arm in list(self.targets):
                try:
                    self.stop(arm)
                except Exception:
                    logging.exception("Shutdown stop failed")
            self.armed.clear()



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rm65-host")
    parser.add_argument("--rm65-port", type=int, default=8080)
    parser.add_argument("--transport", choices=("sdk", "json", "mac"), default="mac" if sys.platform == "darwin" else "sdk")
    parser.add_argument("--sg100-port")
    parser.add_argument("--side", choices=("L", "R"))
    parser.add_argument("--sdk-dir", type=Path, default=Path.home() / "Desktop/SG100_SDK")
    parser.add_argument("--library", type=Path, default=Path("build/libsg100_control.dylib"))
    motion = parser.add_mutually_exclusive_group()
    motion.add_argument("--ui-control", action="store_true", help="Require per-device Enable in the dashboard")
    motion.add_argument("--enable-motion", action="store_true",
                        help="Allow physical joint jogs and stop commands")
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--mac-cameras", action="store_true", help="Show DH Camera and D405")
    args = parser.parse_args()
    if not (args.rm65_host or args.sg100_port) and (args.enable_motion or args.ui_control or not args.mac_cameras):
        parser.error("Specify --rm65-host and/or --sg100-port")
    if bool(args.sg100_port) != bool(args.side):
        parser.error("Specify both --sg100-port and --side")
    factories = {}
    if args.rm65_host:
        driver = {"sdk": ArmSDK, "json": ArmJSON, "mac": MacArm}[args.transport]
        factories["rm65"] = lambda: driver(args.rm65_host, args.rm65_port)
    if args.sg100_port:
        factories["sg100"] = lambda: Hand(args.library, args.sdk_dir, args.side, args.sg100_port)
    with ExitStack() as stack:
        from .mac_cameras import external_feeds
        feeds = external_feeds(stack) if args.mac_cameras else {}
        devices = {}
        def cleanup(key):
            device = devices.pop(key, None)
            if device:
                device.close()

        for key, factory in factories.items():
            devices[key] = factory()
            stack.callback(cleanup, key)
        adapter = Direct(devices, args.enable_motion, feeds, factories if args.ui_control else None)
        stack.callback(adapter.close)
        uvicorn.run(create_app(adapter), host="127.0.0.1", port=args.port, access_log=False, timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()
