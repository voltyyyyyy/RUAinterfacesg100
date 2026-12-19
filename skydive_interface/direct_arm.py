"""RM65 joint control via the RealMan SDK or explicitly selected JSON transport."""
import json
import math
import socket
import time

from .adapter import AdapterError, JogRefused


def checked(code):
    if code != 0:
        raise AdapterError(f"RM65 SDK error {code}")


class ArmSDK:
    def __init__(self, host, port):
        try:
            from Robotic_Arm.rm_robot_interface import RoboticArm, rm_thread_mode_e
        except (ImportError, NameError, OSError) as exc:
            raise AdapterError("RealMan SDK unavailable on this platform") from exc
        self.sdk = RoboticArm(rm_thread_mode_e.RM_TRIPLE_MODE_E)
        handle = self.sdk.rm_create_robot_arm(host, port)
        if handle is None or handle.id < 0:
            raise AdapterError("RM65 connection failed")

    @property
    def limits(self):
        low, high = self.sdk.rm_get_joint_min_pos(), self.sdk.rm_get_joint_max_pos()
        checked(low[0])
        checked(high[0])
        return list(zip(low[1], high[1], strict=True))

    def read(self):
        code, state = self.sdk.rm_get_current_arm_state()
        checked(code)
        checked(state["err"]["err_len"])
        return state["joint"]

    def move(self, joint, target):
        checked(self.sdk.rm_movej(target, 5, 0, 0, 0))

    def stop(self):
        checked(self.sdk.rm_set_arm_stop())

    def close(self):
        self.sdk.rm_delete_robot_arm()


class ArmJSON:
    def __init__(self, host, port):
        self.sock = socket.create_connection((host, port), timeout=2)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.buffer = b""

    def request(self, command, **params):
        self.sock.settimeout(.15)
        self.sock.sendall(json.dumps(dict(command=command, **params)).encode() + b"\r\n")
        deadline = time.monotonic() + .15
        while time.monotonic() < deadline:
            if b"\n" not in self.buffer:
                self.sock.settimeout(max(.001, deadline - time.monotonic()))
                data = self.sock.recv(4096)
                if not data or len(self.buffer) > 65536:
                    break
                self.buffer += data
                continue
            line, self.buffer = self.buffer.split(b"\n", 1)
            reply = json.loads(line)
            if not isinstance(reply, dict):
                break
            if reply.get("state") == "current_trajectory_state":
                if reply.get("trajectory_state") is not True and command != "set_arm_stop":
                    raise AdapterError("RM65 trajectory failed")
                continue
            if command == "get_arm_software_info" and reply.get("command") == "arm_software_info":
                return reply
            if reply.get("command") == command or (
                command.startswith("get_") and reply.get("state") == command[4:]
            ):
                return reply
            break
        raise AdapterError("Unexpected RM65 response")

    @property
    def limits(self):
        def angles(key):
            reply = self.request("get_joint_" + key)
            return self.degrees(reply.get(key, reply.get("joint_" + key)))
        return list(zip(angles("min_pos"), angles("max_pos"), strict=True))

    @staticmethod
    def degrees(values):
        if not isinstance(values, list) or len(values) != 6 or any(type(v) is not int for v in values):
            raise AdapterError("Expected six RM65 angles in millidegrees")
        return [v / 1000 for v in values]

    def read(self):
        state = self.request("get_current_arm_state")["arm_state"]
        errors = state.get("err")
        if not isinstance(errors, list):
            errors = [errors]
        if not errors or any(type(code) is not int or code != 0 for code in errors):
            raise AdapterError("RM65 controller fault or unknown error format")
        return self.degrees(state.get("joint"))

    def move(self, joint, target):
        reply = self.request("movej", joint=[round(v * 1000) for v in target],
                             v=15, r=0, trajectory_connect=0)
        if reply.get("receive_state") is False and self.settled():
            raise JogRefused("RM65 declined move")
        if reply.get("receive_state") is not True:
            raise AdapterError("RM65 move rejected")

    def settled(self):
        return self.request("get_arm_current_trajectory").get("type") == "none"

    def stop(self):
        if self.request("set_arm_stop").get("arm_stop") is not True:
            raise AdapterError("RM65 stop unconfirmed")

    def close(self):
        self.sock.close()


class MacArm(ArmJSON):
    """RM65 jog adapter for macOS via RealMan TCP JSON, without the Linux binary."""

    max_delta = 1.1

    def __init__(self, host, port=8080):
        super().__init__(host, port)
        self._sample = None
        try:
            self._limits = tuple(super().limits)
            if any(lo >= hi for lo, hi in self._limits):
                raise AdapterError("Invalid RM65 controller limits")
        except Exception:
            self.close()
            raise

    @property
    def limits(self):
        return self._limits

    def read(self):
        self._sample = None
        start = time.monotonic()
        q = super().read()
        if any(not lo <= v <= hi for v, (lo, hi) in zip(q, self._limits)):
            raise AdapterError("RM65 feedback outside controller limits")
        self._sample = start, tuple(q)
        return q

    def move(self, joint, target):
        sample, self._sample = self._sample, None
        if not sample or time.monotonic() - sample[0] > .1:
            raise AdapterError("Fresh RM65 feedback required")
        if not 1 <= joint <= 6 or len(target) != 6:
            raise AdapterError("Invalid RM65 joint target")
        for i, (angle, measured, (lo, hi)) in enumerate(zip(target, sample[1], self._limits), 1):
            if not math.isfinite(angle) or not lo <= angle <= hi:
                raise AdapterError("RM65 target outside controller limits")
            if abs(angle - measured) > (self.max_delta + 1e-9 if i == joint else 0):
                raise AdapterError("Expected a single RM65 joint jog")
        super().move(joint, target)

    def stop(self):
        self._sample = None
        super().stop()
