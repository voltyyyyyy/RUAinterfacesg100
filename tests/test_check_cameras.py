import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from skydive_interface.check_cameras import identify


class CameraTests(unittest.TestCase):
    def test_select(self):
        rs = Mock()
        rs.camera_info.name = "name"
        rs.camera_info.serial_number = "serial"

        def device(model, serial):
            return SimpleNamespace(
                get_info={"name": "Intel RealSense " + model, "serial": serial}.get
            )

        devices = [device("D405", "1"), device("D455", "2")]
        rs.context.return_value.query_devices.return_value = devices
        self.assertEqual(identify(rs, {})["head"][0], "2")
        devices.append(device("D455", "3"))
        with self.assertRaises(RuntimeError):
            identify(rs, {})
        self.assertEqual(identify(rs, {"head_serial": "3"})["head"][0], "3")
