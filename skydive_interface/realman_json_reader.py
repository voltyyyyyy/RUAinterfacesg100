# RealMan JSON state reader: read only, no motion or enable commands.
import json
import socket
from threading import Lock

class RealManJSONReadOnly:
    def __init__(self, host, port=8080, timeout=2.0):
        self._lock = Lock()
        self._socket = socket.create_connection((host, port), timeout)
        self._socket.settimeout(timeout)
        self._buffer = b""
    def snapshot(self):
        with self._lock:
            if self._socket is None:
                raise RuntimeError("RealMan JSON reader is closed")
            try:
                self._socket.sendall(b'{"command":"get_current_arm_state"}\r\n')
                while b"\n" not in self._buffer:
                    chunk = self._socket.recv(4096)
                    if not chunk:
                        raise ConnectionError("RealMan connection closed")
                    self._buffer += chunk
                    if len(self._buffer) > 65536:
                        raise ValueError("RealMan response too large")
                line, self._buffer = self._buffer.split(b"\n", 1)
                response = json.loads(line.decode("utf-8"))
                if not isinstance(response, dict) or response.get("state") != "current_arm_state":
                    raise ValueError("unexpected RealMan response")
                state = response.get("arm_state")
                if not isinstance(state, dict):
                    raise ValueError("missing arm state")
                return state
            except (OSError, ValueError, UnicodeError) as exc:
                self._socket.close()
                self._socket = None
                self._buffer = b""
                raise RuntimeError("RealMan JSON state unavailable") from exc
    def close(self):
        with self._lock:
            if self._socket is not None:
                self._socket.close()
                self._socket = None
def create_reader(host, port=8080):
    return RealManJSONReadOnly(host, port)