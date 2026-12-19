import time
import unittest
from unittest.mock import Mock

from fastapi.testclient import TestClient

from skydive_interface.adapter import JogRefused
from skydive_interface.direct import ArmJSON, Direct, Hand, create_app


class JogLimits(unittest.TestCase):
    def setUp(self):
        self.arm = Mock(limits=[(-10, 10)] * 6)
        self.hand = Mock(limits=[(-10, 10)] * 11)
        devices = {"rm65": self.arm, "sg100": self.hand}
        for key, d in devices.items():
            d.read.return_value = [0.] * len(d.limits)
            d.move.side_effect = lambda j, q, device=d: setattr(device.read, "return_value", q)
        self.adapter = Direct(devices, True, factories=devices)
        self.client = self.enterContext(TestClient(create_app(self.adapter)))

    def step(self, key, delta, hold=False):
        data = dict(arm=key, joint=1, delta_deg=delta)
        if hold:
            data["kind"] = "joint"
        response = self.client.post("/api/hold" if hold else "/api/joint", json=data)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def idle(self, key):
        end = time.monotonic() + 2
        while time.monotonic() < end:
            s = self.client.get("/api/state").json()["arms"][key]
            self.assertTrue(s["ready"], s)
            if not s["busy"]:
                return s
            time.sleep(.025)
        self.fail("Jog did not finish")

    def test_partial_step_hold_and_reverse(self):
        for key, d, sign in [("rm65", self.arm, 1), ("sg100", self.hand, -1)]:
            d.read.return_value[0] = sign * 9.7
            result = self.step(key, sign, hold=True)
            self.assertEqual(result["target"]["joints_deg"][0], sign*10)
            self.assertEqual(self.idle(key)["blocked_directions"], {"1": sign})
            self.assertFalse(self.step(key, sign*10)["accepted"])
            d.move.assert_called_once()
            d.stop.assert_not_called()
            self.assertTrue(self.step(key, -sign)["accepted"])
            self.assertEqual(self.idle(key)["blocked_directions"], {})
            self.assertEqual(d.read.return_value[0], sign*9)
            d.stop.assert_not_called()

    def test_short_final_step_releases_only_that_direction(self):
        self.arm.read.return_value[0] = 9.7
        self.arm.move.side_effect = None
        self.step("rm65", 5)
        state = self.idle("rm65")
        self.assertEqual(state["blocked_directions"], {"1": 1})
        self.assertEqual(state["measured"]["joints_deg"][0], 9.7)
        self.assertFalse(self.step("rm65", 1)["accepted"])
        self.arm.move.assert_called_once()
        self.arm.stop.assert_called_once()
        self.arm.move.side_effect = lambda j, q: setattr(self.arm.read, "return_value", q)
        self.assertTrue(self.step("rm65", -1)["accepted"])
        self.assertEqual(self.idle("rm65")["blocked_directions"], {})

    def test_controller_must_confirm_stop_before_retreat(self):
        for stationary in (True, False):
            device = Mock(spec=ArmJSON)
            device.read.return_value = [0.] * 6
            device.settled.return_value = stationary
            self.adapter.devices["rm65"] = device
            self.step("rm65", 3)
            for _ in range(40):
                self.adapter.read("rm65")
                if not self.adapter.moving("rm65"):
                    break
                time.sleep(.025)
            self.assertFalse(self.adapter.moving("rm65"))
            self.assertEqual(self.adapter.read("rm65").ready, stationary)
            device.move.assert_called_once()
            # When standstill is unconfirmed the fault handler also issues a stop.
            self.assertEqual(device.stop.call_count, 1 if stationary else 2)
            if stationary:
                self.assertFalse(self.step("rm65", 1)["accepted"])
                self.assertTrue(self.step("rm65", -1)["accepted"])
                self.adapter.stop("rm65")
                self.adapter.blocked["rm65"].clear()

    def test_large_step_clipped_at_last_waypoint(self):
        self.hand.read.return_value[0] = -7.7
        self.step("sg100", -10)
        self.idle("sg100")
        self.assertEqual([c.args[1][0] for c in self.hand.move.call_args_list], [-8.7,-9.7,-10])
        self.hand.stop.assert_not_called()

    def test_stationary_hand_refuses_hold_then_retreats(self):
        hand = Mock(spec=Hand)
        hand.read.return_value = [0.] * 11
        self.adapter.devices["sg100"] = hand
        token = self.step("sg100", 1, hold=True)["hold_id"]
        for _ in range(4):
            time.sleep(.1)
            renew = self.client.post("/api/hold", json=dict(arm="sg100", hold_id=token))
            self.assertEqual(renew.status_code, 200)
        state = self.idle("sg100")
        self.assertEqual(state["blocked_directions"], {"1": 1})
        hand.release.assert_called_once()
        for _ in range(5):
            self.assertFalse(self.step("sg100", 1)["accepted"])
        hand.move.assert_called_once()
        hand.stop.assert_not_called()
        hand.move.side_effect = lambda j, q: setattr(hand.read, "return_value", q)
        self.step("sg100", -1)
        self.assertEqual(self.idle("sg100")["blocked_directions"], {})

    def test_rejected_first_or_later_waypoint_cancels_burst(self):
        for first in (True, False):
            device = Mock(spec=ArmJSON)
            device.settled.return_value = True
            device.read.return_value = [0.] * 6
            self.adapter.devices["rm65"] = device

            def move(j, q):
                if first or q[0] > 1:
                    raise JogRefused("RM65 declined move")
                device.read.return_value = q

            device.move.side_effect = move
            result = self.step("rm65", 5)
            self.assertEqual(result["accepted"], not first)
            self.assertEqual(self.idle("rm65")["blocked_directions"], {"1": 1})
            for _ in range(5):
                self.assertFalse(self.step("rm65", 1)["accepted"])
            self.assertEqual(device.move.call_count, 1 if first else 2)
            device.stop.assert_not_called()
            device.move.side_effect = lambda j, q: setattr(device.read, "return_value", q)
            self.step("rm65", -1)
            self.assertEqual(self.idle("rm65")["blocked_directions"], {})

    def test_rejection_with_unexpected_motion_still_faults(self):
        self.arm.move.side_effect = JogRefused("declined")
        self.arm.read.side_effect = [[0.] * 6, [0.] * 6, [.3] * 6]
        response = self.client.post("/api/joint", json=dict(arm="rm65", joint=1, delta_deg=1))
        self.assertEqual(response.status_code, 503)
        self.arm.stop.assert_called_once()
        self.assertIn("rm65", self.adapter.faults)
