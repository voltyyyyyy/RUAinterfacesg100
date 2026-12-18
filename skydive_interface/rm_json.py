"""RM65 TCP JSON transport for Biyi's rate-limited low-follow sender."""
import json
import math
import socket

from sg100_teleop.robot.rm65_real import RM65RealBackend


class Connection:
    def __init__(self, host, timeout=0.6):
        self.sock = socket.create_connection((host, 8080), timeout=timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.stream = self.sock.makefile("rb")
        try:
            info = self.query("get_arm_software_info")
            self.model = info.get("Product_version", info.get("product_version", ""))
            if self.model.split("-")[0] != "RM65":
                raise ValueError("Expected RM65 controller")
            self.sock.settimeout(0.06)
        except Exception:
            self.rm_delete_robot_arm()
            raise

    def rm_delete_robot_arm(self):
        self.stream.close()
        self.sock.close()

    def send(self, command, **args):
        data = json.dumps(dict(command=command, **args), allow_nan=False)
        self.sock.sendall(data.encode() + b"\r\n")

    def query(self, command):
        self.send(command)
        line = self.stream.readline(8192)
        if not line.endswith(b"\n"):
            raise ConnectionError("Incomplete RM65 reply")
        return json.loads(line)

    def rm_get_current_arm_state(self):
        state = self.query("get_current_arm_state")["arm_state"]
        joints, err = state["joint"], state["err"]
        if len(joints) != 6 or any(type(x) is not int for x in joints):
            raise ValueError("Invalid RM65 joint feedback")
        if type(err) is not int:
            raise ValueError("Unsupported RM65 fault format")
        return 0, {"joint": [v / 1000 for v in joints], "err": {"err": [err]}}

    def rm_get_joint_degree(self):
        _, state = self.rm_get_current_arm_state()
        if state["err"]["err"][0]:
            raise ConnectionError("RM65 reports a fault")
        return 0, state["joint"]

    def rm_movej_canfd(self, joints, follow, expand, mode, radio):
        from .mac_station import require_motion

        require_motion().check()
        if follow or expand or mode or radio or len(joints) != 6:
            raise ValueError("Expected six low-follow joint targets")
        if not all(math.isfinite(x) for x in joints):
            raise ValueError("Nonfinite RM65 target")
        self.send("movej_canfd", joint=[round(x * 1000) for x in joints],
                  follow=False, trajectory_mode=0, radio=0)
        return 0  # Transport write only. Feedback comes from the polling thread.

    def stop(self, key):
        try:
            reply = self.query("set_" + key)
            return 0 if reply.get(key) is True else 1
        except (OSError, ValueError, AttributeError):
            return 1

    def rm_set_arm_slow_stop(self):
        return self.stop("arm_slow_stop")

    def rm_set_arm_stop(self):
        return self.stop("arm_stop")


class MacArm(RM65RealBackend):
    def _create_sdk(self):
        from .mac_station import require_motion

        require_motion().check()
        return Connection(self._ip)
