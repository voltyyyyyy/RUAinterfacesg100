import time
import unittest
from unittest.mock import Mock

from fastapi.testclient import TestClient

from skydive_interface.arm_panel import ArmPanel, PanelArm
from skydive_interface.server import create_app


class ArmPanelTest(unittest.TestCase):
    def setUp(self):
        self.device = Mock(limits=[(-178, 178)] * 6)
        self.device.read.return_value = [0.] * 6
        self.device.settled.return_value = True
        self.panel = ArmPanel(lambda: self.device, Mock())
        self.client = self.enterContext(TestClient(create_app(self.panel)))
        self.cmd = dict(arm='rm65', joint=2, delta_deg=20)
        self.assertEqual(self.jog().status_code, 409)
        self.device.move.assert_not_called()
        self.assertEqual(self.client.post('/api/device', json=dict(arm='rm65', action='enable')).status_code, 200)

    def jog(self, **params):
        return self.client.post('/api/joint', json=self.cmd | params)

    def test_steps(self):
        def move(joint, q):
            self.device.read.return_value = q
        self.device.move.side_effect = move
        for step in [.25, -1, 3, -5, 10, -20, 20]:
            self.device.move.reset_mock()
            before = self.device.read.return_value.copy()
            self.assertTrue(self.jog(delta_deg=step).json()['accepted'])
            before[1] += step
            self.device.move.assert_called_once_with(2, before)
            deadline = time.monotonic() + 1
            while self.panel.moving('rm65'):
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.02)
            self.assertTrue(self.panel.read('rm65').ready)
        self.device.stop.assert_not_called()

    def test_guard_and_stop(self):
        self.assertEqual(self.jog(delta_deg=21).status_code, 422)
        self.assertEqual(self.client.post('/api/hold', json=dict(self.cmd, kind='joint')).status_code, 422)
        self.device.read.return_value[1] = 160
        self.assertFalse(self.jog().json()['accepted'])
        self.device.move.assert_not_called()
        self.assertTrue(self.jog(delta_deg=-20).json()['accepted'])
        self.assertEqual(self.jog().status_code, 409)
        self.client.post('/api/stop', json={'arm':'all'}).raise_for_status()
        self.assertEqual(self.jog().status_code, 409)
        self.device.stop.assert_called_once()
        self.device.move.assert_called_once()

    def test_timeout(self):
        self.device.move.side_effect = lambda *args: setattr(self.device.settled, 'return_value', False)
        self.jog().raise_for_status()
        self.panel.last_poll['rm65'] = 0
        time.sleep(.15)
        self.device.stop.assert_called_once()
        self.assertFalse(self.panel.read('rm65').ready)

    def test_real_transport_message(self):
        device = PanelArm.__new__(PanelArm)
        device._limits = [(-178, 178)] * 6
        device._sample = time.monotonic(), (0.,)*6
        device.request = Mock(return_value={'receive_state': True})
        device.move(2, [0., 20., 0., 0., 0., 0.])
        device.request.assert_called_once_with('movej', joint=[0,20000,0,0,0,0], v=5, r=0, trajectory_connect=0)


class CombinedPanelTest(unittest.TestCase):
    def test_j8_reversal_after_short_travel(self):
        hand = Mock(limits=[(-60, 90)] * 11)
        q = hand.read.return_value = [0.] * 11
        panel = ArmPanel(lambda: Mock(limits=[(-178, 178)] * 6), Mock(), lambda: hand)
        panel.configure('sg100', 'enable')

        def jog(delta, measured):
            panel.read('sg100')
            hand.move.side_effect = lambda *_: q.__setitem__(7, measured)
            panel.set_joint('sg100', 8, q[7] + delta)
            deadline = time.monotonic() + 1.5
            while panel.moving('sg100'):
                self.assertLess(time.monotonic(), deadline)
                panel.read('sg100')
                time.sleep(.02)

        # SDK feedback can settle short in both directions.
        q[7] = 59.625
        jog(10, 68.895)
        jog(-10, 59.518)
        self.assertTrue(panel.read('sg100').ready)
        self.assertFalse(panel.blocked['sg100'])
        hand.stop.assert_not_called()
        self.assertEqual(hand.move.call_count, 2)
        self.assertEqual(hand.release.call_count, 2)

    def test_hand_feedback_timeout(self):
        hand = Mock(limits=[(-90, 90)] * 11)
        hand.read.return_value = [0.] * 11
        panel = ArmPanel(lambda: Mock(limits=[(-178, 178)] * 6), Mock(), lambda: hand)
        panel.configure('sg100', 'enable')
        panel.read('sg100')
        panel.set_joint('sg100', 1, 5)
        panel.last_poll['sg100'] = 0
        time.sleep(.15)
        hand.stop.assert_called_once()
        self.assertNotIn('sg100', panel.armed)

    def test_independent_devices_and_steps(self):
        arm = Mock(limits=[(-178, 178)] * 6)
        arm.read.return_value = [2.] * 6
        arm.settled.return_value = True
        hand = Mock(limits=[(-90, 90)] * 11)
        hand.read.return_value = [15.] * 11
        panel = ArmPanel(lambda: arm, Mock(), lambda: hand)
        with TestClient(create_app(panel)) as client:
            def action(key, command):
                client.post('/api/device', json=dict(arm=key, action=command)).raise_for_status()
            def step(key, joint, deg):
                return client.post('/api/joint', json=dict(arm=key, joint=joint, delta_deg=deg))
            action('sg100', 'enable')
            self.assertEqual(step('rm65', 1, 1).status_code, 409)
            self.assertEqual(step('sg100', 1, 21).status_code, 422)
            hand.move.assert_not_called()
            self.assertEqual(panel.arms['sg100'].max_step_deg, 20)
            def wait_hand():
                deadline = time.monotonic() + 1.5
                while panel.moving('sg100'):
                    self.assertLess(time.monotonic(), deadline)
                    client.get('/api/state').raise_for_status()
                    time.sleep(.03)
            hand.read.return_value[10] = 75.
            self.assertFalse(step('sg100', 11, 20).json()['accepted'])
            hand.move.assert_not_called()
            for delta in (-20, 20, -10, -5, 3, 1, .25):
                hand.move.reset_mock()
                hand.release.reset_mock()
                goal = hand.read.return_value.copy()
                goal[10] += delta
                self.assertTrue(step('sg100', 11, delta).json()['accepted'])
                self.assertEqual(step('sg100', 1, 1).status_code, 409)
                hand.read.return_value[10] += delta / 2
                time.sleep(.08)
                self.assertTrue(panel.moving('sg100'))
                hand.read.return_value = goal
                wait_hand()
                hand.move.assert_called_once_with(11, goal)
                hand.release.assert_called_once()
            self.assertTrue(step('sg100', 11, 20).json()['accepted'])
            wait_hand()
            self.assertFalse(panel.blocked['sg100'])
            self.assertTrue(panel.read('sg100').ready)
            self.assertTrue(step('sg100', 11, -20).json()['accepted'])
            arm.move.assert_not_called()
            action('sg100', 'disable')
            action('rm65', 'enable')
            client.get('/api/state').raise_for_status()
            self.assertTrue(step('rm65', 2, 20).json()['accepted'])
            arm.move.assert_called_once_with(2, [2., 22., 2., 2., 2., 2.])
            client.post('/api/stop', json={'arm': 'all'}).raise_for_status()
            self.assertFalse(panel.armed)
