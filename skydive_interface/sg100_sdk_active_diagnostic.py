# Active diagnostic: connect may send cached zero-degree targets. Not read-only or a control interface.
from __future__ import annotations

import ctypes as C
from dataclasses import dataclass
from threading import RLock


@dataclass(frozen=True)
class Snapshot:
    ids: tuple[int, ...]
    modes: tuple[int, ...]
    positions: tuple[float, ...]
    age_ms: int

def _bind(lib, name, result, args):
    fn = getattr(lib, name)
    fn.restype = result
    fn.argtypes = args

class SG100ActiveDiagnostic:
    """Library is injected explicitly; construction does not connect the device."""
    def __init__(self, lib, port: str, baud: int = 1_000_000):
        if not port or "\x00" in port or baud <= 0: raise ValueError("Explicit port and positive baud required")
        self._lock = RLock()
        self._lib = lib
        _bind(lib, "sg_diag_joint_count", C.c_int, [])
        _bind(lib, "sg_diag_create", C.c_void_p, [C.c_char_p, C.c_ulong])
        _bind(lib, "sg_diag_start", C.c_int, [C.c_void_p])
        _bind(lib, "sg_diag_disconnect", C.c_int, [C.c_void_p])
        _bind(lib, "sg_diag_destroy", None, [C.c_void_p])
        _bind(lib, "sg_diag_snapshot", C.c_int, [C.c_void_p, C.POINTER(C.c_uint8), C.POINTER(C.c_uint8), C.POINTER(C.c_float), C.c_int, C.POINTER(C.c_uint64)])
        self._count = lib.sg_diag_joint_count()
        if not 1 <= self._count <= 256: raise RuntimeError("Invalid SDK joint count")
        self._handle = lib.sg_diag_create(port.encode("utf-8"), baud)
        if not self._handle: raise RuntimeError("SG100 reader creation failed")
        self._started = False

    def connect(self, *, acknowledge_zero_targets: bool = False):
        if not acknowledge_zero_targets: raise RuntimeError("Active startup acknowledgement required")
        with self._lock:
            if not self._handle: raise RuntimeError("Reader is closed")
            if self._started: raise RuntimeError("Reader is already connected")
            if self._lib.sg_diag_start(self._handle) != 0: self.close(); raise RuntimeError("SG100 diagnostic start failed")
            self._started = True

    def disconnect(self):
        with self._lock:
            if not self._handle: raise RuntimeError("Reader is closed")
            if self._started and self._lib.sg_diag_disconnect(self._handle) != 0: raise RuntimeError("SG100 disconnect failed")
            self._started = False

    def close(self):
        with self._lock:
            if self._handle: self._lib.sg_diag_destroy(self._handle); self._handle = None; self._started = False

    def snapshot(self) -> Snapshot | None:
        with self._lock:
            if not self._handle or not self._started: raise RuntimeError("Reader is not connected")
            ids = (C.c_uint8 * self._count)()
            modes = (C.c_uint8 * self._count)()
            positions = (C.c_float * self._count)()
            age = C.c_uint64()
            result = self._lib.sg_diag_snapshot(self._handle, ids, modes, positions, self._count, C.byref(age))
            if result == 1: return None
            if result != 0: raise RuntimeError("SG100 snapshot failed")
            return Snapshot(tuple(ids), tuple(modes), tuple(positions), age.value)