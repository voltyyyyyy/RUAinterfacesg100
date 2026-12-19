"""SG100 vendor SDK bindings for native and passive RS485."""
import ctypes as C
import json
import time

from .adapter import AdapterError


class HandIdle(AdapterError):
    """The palm is reachable but motor turns are not joint angles."""


def check_status(result):
    if result == 2:
        raise HandIdle("Hand stopped · Enable for joint feedback")
    if result < 0:
        kind, joint = divmod(-result, 100)
        if kind == 4:
            raise AdapterError("SG100 mixed stopped and position modes")
        reason = {1: "invalid joint ID", 2: "invalid mode", 3: "current limit"}.get(kind)
        if reason:
            raise AdapterError(f"SG100 J{joint} {reason}")
        raise AdapterError("Invalid SG100 status frame")


class SDK:
    def __init__(self, library, directory, side):
        mapping = json.loads((directory / "joint_angle_map_v3.0.json").read_text())
        entries = mapping["joint_angle_map"][side]
        if len(entries) != 11:
            raise ValueError("Expected 11 SG100 joints")
        self.limits = [(e["min_angle"], e["max_angle"]) for e in entries]
        self.lib = C.CDLL(str(library))


class NativeHand(SDK):
    def __init__(self, library, directory, side, port):
        super().__init__(library, directory, side)
        self.args = bytes(directory.resolve()), side == "L", port.encode()
        self.started = False
        lib = self.lib
        lib.sg_native_open.argtypes = [C.c_char_p, C.c_int, C.c_char_p]
        lib.sg_native_open.restype = C.c_void_p
        lib.sg_native_set.argtypes = [C.c_void_p, C.c_int, C.c_float]
        lib.sg_native_pose.argtypes = [C.c_void_p, C.POINTER(C.c_float)]
        lib.sg_native_read.argtypes = [C.c_void_p, C.POINTER(C.c_float)]
        lib.sg_native_start.argtypes = [C.c_void_p]
        lib.sg_native_close.argtypes = [C.c_void_p, C.c_int]
        self.handle = self._open()

    def _open(self):
        handle = self.lib.sg_native_open(*self.args)
        if not handle:
            raise AdapterError("SG100 SDK connection failed")
        return handle

    def probe(self):
        self.handle = self.handle or self._open()
        self.started = bool(self.lib.sg_native_start(self.handle))
        if not self.started:
            self.stop()
            raise AdapterError("SG100 SDK realtime mode failed")
        time.sleep(.03)

    def read(self):
        if not self.started:
            raise HandIdle("Hand stopped · Enable for joint feedback")
        q = (C.c_float * 11)()
        result = self.lib.sg_native_read(self.handle, q)
        if result == 2:
            self.stop()
            raise AdapterError("SG100 SDK reports stopped")
        if not result:
            raise AdapterError("SG100 SDK feedback timed out")
        check_status(result)
        return list(q)

    def move(self, joint, target):
        if not self.started or not self.lib.sg_native_set(self.handle, joint, target[joint-1]):
            raise AdapterError("SG100 SDK rejected joint command")

    def move_pose(self, angles):
        if not self.started or not self.lib.sg_native_pose(self.handle, (C.c_float * 11)(*angles)):
            raise AdapterError("SG100 SDK rejected hand pose")

    def release(self):
        if not self.started or not self.lib.sg_native_set(self.handle, -2, 0):
            raise AdapterError("SG100 SDK release failed")

    def stop(self):
        handle, self.handle = self.handle, None
        started, self.started = self.started, False
        if handle and not self.lib.sg_native_close(handle, started):
            raise AdapterError("SG100 SDK stop unconfirmed")

    close = stop


class Hand(SDK):
    def __init__(self, library, directory, side, port):
        import serial

        super().__init__(library, directory, side)
        lib = self.lib
        lib.sg_open.argtypes = [C.c_char_p, C.c_int]
        lib.sg_open.restype = C.c_void_p
        lib.sg_close.argtypes = [C.c_void_p]
        lib.sg_close.restype = None
        lib.sg_encode.argtypes = [C.c_void_p, C.c_int, C.c_float, C.c_void_p]
        lib.sg_decode.argtypes = [C.c_void_p, C.c_void_p, C.c_int, C.POINTER(C.c_float)]
        self.handle = lib.sg_open(bytes(directory.resolve()), side == "L")
        if not self.handle:
            raise AdapterError("SG100 passive codec or V3 map unavailable")
        try:
            self.port = serial.Serial(port, 1_000_000, timeout=.01, write_timeout=.05,
                                      exclusive=True)
        except Exception:
            lib.sg_close(self.handle)
            raise

    def send(self, joint, angle=0):
        data = C.create_string_buffer(186)
        size = self.lib.sg_encode(self.handle, joint, angle, data)
        if size <= 0 or self.port.write(data.raw[:size]) != size:
            raise AdapterError("SG100 frame failed")

    def release(self):
        self.send(-2)

    def probe(self):
        self.release()
        time.sleep(.03)

    def read(self):
        self.port.reset_input_buffer()
        q = (C.c_float * 11)()
        end = time.monotonic() + .08
        next_query = 0
        while time.monotonic() < end:
            if time.monotonic() >= next_query:
                # Retry status requests only, never a motion or stop frame.
                self.send(-1)
                next_query = time.monotonic() + .025
            packet = self.port.read(142)
            if packet:
                result = self.lib.sg_decode(self.handle, packet, len(packet), q)
                check_status(result)
                if result and time.monotonic() < end:
                    return list(q)
        raise AdapterError("SG100 feedback timed out")

    def move(self, joint, target):
        self.send(joint, target[joint-1])

    def stop(self):
        self.send(0)

    def close(self):
        try:
            self.port.close()
        finally:
            self.lib.sg_close(self.handle)
