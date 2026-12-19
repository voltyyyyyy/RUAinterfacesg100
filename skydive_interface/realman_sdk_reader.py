"""Opt-in, read-only RealMan SDK state access. No motion commands."""

from threading import Lock

class RealManReadOnly:
    def __init__(self, sdk):
        self._sdk = sdk
        self._lock = Lock()
        self._connected = False

    def connect(self, host, port=8080):
        with self._lock:
            if self._connected:
                raise RuntimeError("RealMan reader already connected")
            handle = self._sdk.rm_create_robot_arm(host, port)
            if handle is None or getattr(handle, "id", -1) < 0:
                raise RuntimeError("RealMan SDK connection failed")
            self._connected = True

    def snapshot(self):
        with self._lock:
            if not self._connected:
                raise RuntimeError("RealMan reader is not connected")
            code, state = self._sdk.rm_get_current_arm_state()
            if code != 0 or not isinstance(state, dict):
                raise RuntimeError(f"RealMan state query failed: {code}")
            return state

    def close(self):
        with self._lock:
            if self._connected:
                self._connected = False
                self._sdk.rm_delete_robot_arm()

def create_reader(host, port=8080):
    from Robotic_Arm.rm_robot_interface import RoboticArm, rm_thread_mode_e
    reader = RealManReadOnly(RoboticArm(rm_thread_mode_e.RM_TRIPLE_MODE_E))
    reader.connect(host, port)
    return reader
