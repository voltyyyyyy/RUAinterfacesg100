import ctypes as C
import unittest
from types import SimpleNamespace
from unittest.mock import Mock; from skydive_interface.sg100_sdk_reader import SG100ReadOnly

def fake_library():
    lib = SimpleNamespace()
    for name, value in (("joint_count", 2), ("create", 123), ("start", 0), ("disconnect", 0), ("destroy", None), ("snapshot", 1)):
        setattr(lib, "sg_ro_" + name, Mock(return_value=value))
    return lib

def fill_snapshot(handle, ids, modes, positions, count, age):
    ids[0], ids[1] = 3, 4
    modes[0], modes[1] = 1, 2
    positions[0], positions[1] = 1.5, -2.0
    C.cast(age, C.POINTER(C.c_uint64))[0] = 42
    return 0

class ReaderTests(unittest.TestCase):
    def test_lifecycle_and_snapshot(self):
        lib = fake_library()
        reader = SG100ReadOnly(lib, "fake-port")
        lib.sg_ro_start.assert_not_called()
        with self.assertRaises(RuntimeError): reader.snapshot()
        with self.assertRaisesRegex(RuntimeError, "startup disabled"):
            reader.connect()
        lib.sg_ro_start.assert_not_called()
        reader._started = True  # Exercise decoding with the fake handle only.
        self.assertIsNone(reader.snapshot())
        lib.sg_ro_snapshot.side_effect = fill_snapshot
        snap = reader.snapshot()
        self.assertEqual((snap.ids, snap.modes, snap.positions, snap.age_ms), ((3, 4), (1, 2), (1.5, -2.0), 42))
        reader.disconnect()
        with self.assertRaises(RuntimeError): reader.snapshot()
        reader.close()
        reader.close()
        lib.sg_ro_destroy.assert_called_once_with(123)

    def test_failure_is_not_connected(self):
        lib = fake_library()
        lib.sg_ro_start.return_value = -1
        reader = SG100ReadOnly(lib, "fake-port")
        with self.assertRaises(RuntimeError): reader.connect()
        lib.sg_ro_disconnect.assert_not_called()
        with self.assertRaises(RuntimeError): reader.snapshot()
        reader.close()
    def test_api_status(self):
        from fastapi.testclient import TestClient
        from skydive_interface.server import create_app
        lib = fake_library()
        reader = SG100ReadOnly(lib, "fake-port")
        reader._started = True  # Fake handle, no SDK startup.
        lib.sg_ro_snapshot.side_effect = fill_snapshot
        client = TestClient(create_app(sg100_reader=reader))
        self.assertEqual(client.get("/api/sg100-sdk").json()["positions"], [1.5, -2.0])
        reader.close()

    def test_realman_reader_and_api(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from fastapi.testclient import TestClient
        from skydive_interface.realman_sdk_reader import RealManReadOnly
        from skydive_interface.server import create_app
        sdk = Mock()
        sdk.rm_create_robot_arm.return_value = SimpleNamespace(id=1)
        sdk.rm_get_current_arm_state.return_value = (0, {"joint": [1, 2]})
        reader = RealManReadOnly(sdk)
        with self.assertRaises(RuntimeError): reader.snapshot()
        reader.connect("fake")
        self.assertEqual(reader.snapshot(), {"joint": [1, 2]})
        client = TestClient(create_app(realman_reader=reader))
        self.assertEqual(client.get("/api/realman-sdk").json()["state"]["joint"], [1, 2])
        reader.close()
        sdk.rm_delete_robot_arm.assert_called_once()