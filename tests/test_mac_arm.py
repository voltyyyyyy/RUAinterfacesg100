import json
import unittest
from unittest.mock import patch

from skydive_interface.adapter import AdapterError, JogRefused
from skydive_interface.direct_arm import MacArm


class MacArmTest(unittest.TestCase):
    def setUp(self):
        connection = patch("socket.create_connection")
        self.sock = connection.start().return_value
        self.addCleanup(connection.stop)
        self.sock.recv.side_effect = [
            b'{"state":"joint_min_pos","min_pos":[-170000,-110000,-170000,-110000,-170000,-110000]}\r\n',
            b'{"state":"joint_max_pos","max_pos":[170000,110000,170000,110000,170000,110000]}\r\n',
        ]
        self.arm = MacArm("offline")
        self.addCleanup(self.arm.close)
        self.state = b'{"state":"current_arm_state","arm_state":{"joint":[100,0,0,0,0,0],"err":0}}\r\n'

    def test_jog_and_stop(self):
        self.assertEqual(self.arm.limits[1], (-110, 110))
        self.sock.recv.side_effect = [
            self.state[:9], self.state[9:],
            b'{"command":"movej","receive_state":true}\r\n',
            b'{"state":"current_trajectory_state","trajectory_state":true}\r\n'
            b'{"command":"set_arm_stop","arm_stop":true}\r\n',
        ]
        target = self.arm.read()
        target[5] = -.25
        self.arm.move(6, target)
        self.arm.stop()
        sent = [json.loads(c.args[0]) for c in self.sock.sendall.call_args_list]
        self.assertEqual([d["command"] for d in sent], [
            "get_joint_min_pos", "get_joint_max_pos", "get_current_arm_state", "movej", "set_arm_stop"])
        self.assertEqual(sent[3]["joint"], [100, 0, 0, 0, 0, -250])

    def test_controller_array_errors(self):
        self.sock.recv.side_effect = [self.state.replace(b'"err":0', b'"err":[0]'),
                                      self.state.replace(b'"err":0', b'"err":[0,1]')]
        self.assertEqual(self.arm.read()[0], .1)
        with self.assertRaises(AdapterError):
            self.arm.read()

    def test_reject_invalid_jogs(self):
        self.sock.recv.side_effect = [self.state] * 3
        for target in [[2]*6, [.1, .5, .5, 0, 0, 0], [.1, float("nan"), 0, 0, 0, 0]]:
            self.arm.read()
            with self.assertRaises(AdapterError):
                self.arm.move(2, target)
        with self.assertRaises(AdapterError):
            self.arm.move(2, [.1, 1, 0, 0, 0, 0])
        self.assertEqual(self.sock.sendall.call_count, 5)

    def test_controller_error_and_missing_joint(self):
        self.sock.recv.side_effect = [self.state.replace(b'"err":0', b'"err":1'),
                                      self.state.replace(b'100,', b'')]
        for _ in range(2):
            with self.assertRaises(AdapterError):
                self.arm.read()

    def test_only_explicit_stationary_rejection_is_recoverable(self):
        for ack, trajectory, recoverable in [
            (b'"receive_state":false', b'none', True),
            (b'"receive_state":false', b'movej', False),
            (b'"unknown":false', b'none', False),
        ]:
            self.sock.recv.side_effect = [
                self.state, b'{"command":"movej",' + ack + b'}\r\n',
                b'{"command":"get_arm_current_trajectory","type":"' + trajectory + b'"}\r\n',
            ]
            target = self.arm.read()
            target[0] += 1
            with self.assertRaises(AdapterError) as error:
                self.arm.move(1, target)
            self.assertEqual(isinstance(error.exception, JogRefused), recoverable)
