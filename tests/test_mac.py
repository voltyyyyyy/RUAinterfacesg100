from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from importlib.util import find_spec
import json

from skydive_interface.mac_station import choose, require_motion


class Discovery(TestCase):
    def test_ambiguous_device(self):
        self.assertIsNone(choose(["a", "b"]))
        self.assertIsNone(choose(["a"], "b"))
        self.assertEqual(choose(["a", "b"], "b"), "b")
        self.assertEqual(choose(["a"]), "a")

    def test_no_implicit_lease(self):
        with self.assertRaises(RuntimeError):
            require_motion()


@skipUnless(find_spec("sg100_teleop"), "requires station wheel")
class Transport(TestCase):
    def connect(self, model="RM65-B"):
        from skydive_interface.rm_json import Connection

        self.sock = Mock()
        self.reader = self.sock.makefile.return_value
        self.reader.readline.return_value = json.dumps({"Product_version": model}).encode() + b"\r\n"
        with patch("socket.create_connection", return_value=self.sock):
            return Connection("localhost")

    def test_stale_view(self):
        from skydive_interface.sg100_live import Hardware, AdapterError
        import time

        hardware = Hardware.__new__(Hardware)
        hardware.cameras = {"head": Mock(), "right_wrist": Mock()}
        for camera in hardware.cameras.values():
            camera.latest_before.return_value.host_receive_monotonic_ns = time.monotonic_ns()
        hardware.check_cameras()
        hardware.cameras["head"].latest_before.return_value.host_receive_monotonic_ns -= 600_000_000
        with self.assertRaisesRegex(AdapterError, "stale head"):
            hardware.check_cameras()

    def test_refuse_other_model(self):
        with self.assertRaises(ValueError):
            self.connect("RM75")
        self.sock.close.assert_called_once()

    def test_feedback_and_guarded_commands(self):
        arm = self.connect()
        self.reader.readline.return_value = b'{"arm_state":{"joint":[-12000,0,0,0,0,0],"err":0}}\r\n'
        self.assertEqual(arm.rm_get_joint_degree()[1][0], -12)
        args = ([0.125] * 6, False, 0, 0, 0)
        with self.assertRaises(RuntimeError):
            arm.rm_movej_canfd(*args)
        with patch("skydive_interface.mac_station.require_motion"):
            arm.rm_movej_canfd(*args)
        data = self.sock.sendall.call_args.args[0]
        self.assertTrue(data.endswith(b"\r\n"))
        self.assertEqual(json.loads(data)["joint"], [125] * 6)
        self.reader.readline.return_value = b'{"arm_stop":true}\r\n'
        self.assertEqual(arm.rm_set_arm_stop(), 0)
        self.reader.readline.return_value = b'{"arm_state":{"joint":[0,0,0,0,0,0],"err":1}}\r\n'
        with self.assertRaises(ConnectionError):
            arm.rm_get_joint_degree()
