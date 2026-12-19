import json
import math
from pathlib import Path
import struct
import unittest
import time
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from skydive_interface.adapter import AdapterError, JogRefused
from skydive_interface.direct import ArmJSON, ArmSDK, Direct, Hand, create_app


class DirectTest(unittest.TestCase):
    def setUp(self):
        self.arm = Mock(limits=[(-10, 10)] * 6)
        self.arm.read.return_value = [0] * 6
        self.hand = Mock(limits=[(-10, 10)] * 11)
        self.hand.read.return_value = [0] * 11
        self.devices = {"rm65": self.arm, "sg100": self.hand}
        self.adapter = Direct(self.devices, True)
        self.addCleanup(self.adapter.close)

    def test_api(self):
        with TestClient(create_app(self.adapter)) as client:
            for key, joint in (("rm65", 6), ("sg100", 11)):
                cmd = dict(arm=key, joint=joint, delta_deg=1)
                self.assertTrue(client.post("/api/joint", json=cmd).json()["accepted"])
                self.devices[key].move.assert_called_once_with(joint, [0]*(joint-1)+[1])
            self.assertEqual(client.post("/api/stop", json={"arm": "all"}).status_code, 200)
            for d in self.devices.values():
                d.stop.assert_called_once()

    def test_backbend_cannot_generate_negative_waypoint(self):
        hand = Mock(limits=[(0, 90)] * 11)
        hand.read.return_value = [-5] + [0] * 10
        adapter = Direct({"sg100": hand}, True)
        self.addCleanup(adapter.close)
        with self.assertRaises(JogRefused):
            adapter.set_joint("sg100", 1, 0)
        hand.move.assert_not_called()
        self.assertFalse(adapter.moving("sg100"))
        self.assertTrue(adapter.read("sg100").ready)

    def test_device_enable_is_independent(self):
        factories = {"rm65": lambda: self.arm, "sg100": lambda: self.hand}
        with TestClient(create_app(Direct(self.devices, factories=factories))) as client:
            def action(arm, name):
                return client.post("/api/device", json={"arm": arm, "action": name})
            self.hand.read.side_effect = TimeoutError()
            self.assertEqual(action("sg100", "enable").status_code, 503)
            self.assertEqual(action("rm65", "enable").status_code, 200)
            state = client.get("/api/state").json()["arms"]
            self.assertTrue(state["rm65"]["ready"])
            self.assertFalse(state["sg100"]["ready"])
            self.hand.read.side_effect = None
            self.assertEqual(action("sg100", "retry").status_code, 200)
            self.assertEqual(action("sg100", "enable").status_code, 200)
            self.assertEqual(client.post("/api/stop", json={"arm":"all"}).status_code, 200)
            self.assertFalse(any(a["ready"] for a in client.get("/api/state").json()["arms"].values()))
            for device in self.devices.values():
                device.move.assert_not_called()
                device.stop.assert_called_once()

    def test_hand_recovery_never_rearms_or_moves(self):
        replacement = Mock(limits=self.hand.limits)
        replacement.read.return_value = [1] * 11
        factory = Mock(return_value=replacement)
        adapter = Direct({"sg100": self.hand}, factories={"sg100": factory})
        adapter.configure("sg100", "enable")
        self.hand.read.side_effect = TimeoutError()
        with self.assertRaises(AdapterError):
            adapter.read("sg100")
        self.hand.stop.assert_called_once()
        with self.assertRaises(AdapterError):
            adapter.read("sg100")
        factory.assert_not_called()
        adapter.hand_retry_at = 0
        status = adapter.read("sg100")
        self.assertFalse(status.ready)
        self.assertEqual(status.measured.joints_deg, (1,)*11)
        self.hand.close.assert_called_once()
        replacement.move.assert_not_called()
        replacement.stop.assert_not_called()

    def test_preview(self):
        with TestClient(create_app(Direct(self.devices))) as client:
            response = client.post("/api/joint", json=dict(arm="rm65", joint=1, delta_deg=1))
            self.assertEqual(response.status_code, 409)
            self.arm.move.assert_not_called()
            self.arm.stop.assert_not_called()

    def test_expiry_and_fault(self):
        a = self.adapter
        with self.assertRaises(AdapterError):
            a.set_joint("rm65", 1, 11)
        a.set_joint("rm65", 1, 1)
        a.last_poll["rm65"] = 0
        self.wait_idle("rm65")
        self.arm.stop.assert_called_once()
        a.set_joint("sg100", 1, 1)
        self.hand.read.return_value = [math.nan] * 11
        with self.assertRaises(AdapterError):
            a.read("sg100")
        self.hand.stop.assert_called_once()
        self.hand.read.return_value = [0] * 11
        self.assertFalse(a.read("sg100").ready)

    def wait_idle(self, arm, poll=False):
        end = time.monotonic()+2
        while self.adapter.moving(arm) and time.monotonic() < end:
            if poll:
                self.adapter.read(arm)
            time.sleep(.015)
        self.assertFalse(self.adapter.moving(arm))

    def test_larger_jog_waits_for_feedback_and_does_not_stop_on_success(self):
        for arm, d in self.devices.items():
            d.move.side_effect = lambda joint, q: setattr(d.read, "return_value", q)
            self.adapter.set_joint(arm, 1, -10)
            self.wait_idle(arm, poll=True)
            self.assertEqual([c.args[1][0] for c in d.move.call_args_list], list(range(-1,-11,-1)))
            self.assertTrue(self.adapter.read(arm).ready)
            d.stop.assert_not_called()

    def test_rapid_clicks_and_hold_limit(self):
        a = Direct(self.devices, True, factories={"rm65": lambda: self.arm})
        with TestClient(create_app(a)) as client:
            cmd = dict(arm="rm65", joint=1, delta_deg=3)
            self.assertEqual(client.post("/api/hold", json=dict(cmd, kind="joint")).status_code, 422)
            self.assertEqual(client.post("/api/joint", json=cmd).status_code, 200)
            result = client.post("/api/joint", json=cmd)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["target"]["joints_deg"][0], 6)
            refused = client.post("/api/joint", json=dict(cmd, joint=2, delta_deg=5))
            self.assertEqual(refused.status_code, 200)
            self.assertFalse(refused.json()["accepted"])
            self.assertIn("pending travel", refused.json()["message"])
            self.assertTrue(client.get("/api/state").json()["arms"]["rm65"]["ready"])
            self.arm.move.assert_called_once()
            self.arm.stop.assert_not_called()

    def test_burst_combines_goals_and_handles_reversal(self):
        for key, d in self.devices.items():
            d.move.side_effect = lambda joint, q: setattr(d.read, "return_value", q)
            with self.adapter.lock:
                self.adapter.set_joint(key, 1, 3)
                self.adapter.set_joint(key, 1, 6)
                self.adapter.set_joint(key, 2, -2)
                self.adapter.set_joint(key, 1, -1)
                self.assertEqual(self.adapter.read(key).target.joints_deg[:2], (-1, -2))
            self.wait_idle(key, poll=True)
            self.assertEqual(self.adapter.read(key).measured.joints_deg[:2], (-1, -2))
            self.assertEqual([c.args[0] for c in d.move.call_args_list], [1,1,1,2,2])
            d.stop.assert_not_called()

    def test_no_queue_after_stop(self):
        self.adapter.set_joint("rm65", 1, 5)
        self.adapter.set_joint("rm65", 1, 10)
        self.adapter.stop("rm65")
        self.arm.read.return_value = [1]+[0]*5
        time.sleep(.12)
        self.arm.move.assert_called_once()
        self.arm.stop.assert_called_once()

    def test_stall_stops_without_repeating(self):
        self.adapter.set_joint("sg100", 3, 3)
        self.wait_idle("sg100", poll=True)
        self.hand.stop.assert_called_once()
        self.hand.move.assert_called_once()
        self.assertFalse(self.adapter.read("sg100").ready)
        self.assertNotIn("sg100", self.adapter.offline)

    def test_idle_hand_needs_explicit_probe(self):
        from skydive_interface.direct_hand import HandIdle
        self.hand.read.side_effect = [HandIdle("stopped"), HandIdle("stopped"), [0]*11]
        a = Direct({"sg100": self.hand}, factories={"sg100": lambda: self.hand})
        with self.assertRaises(HandIdle):
            a.read("sg100")
        self.assertFalse(a.offline)
        self.hand.probe.assert_not_called()
        a.configure("sg100", "enable")
        self.hand.probe.assert_called_once()
        self.hand.move.assert_not_called()

    def test_sdk(self):
        driver = ArmSDK.__new__(ArmSDK)
        driver.sdk = Mock()
        driver.sdk.rm_get_current_arm_state.return_value = (0, {"joint": [1]*6, "err": {"err_len": 0}})
        driver.sdk.rm_movej.return_value = 0
        driver.move(1, driver.read())
        driver.sdk.rm_movej.assert_called_once_with([1]*6, 5, 0, 0, 0)
        driver.sdk.rm_set_arm_stop.return_value = -1
        with self.assertRaises(AdapterError):
            driver.stop()

    @patch("socket.create_connection")
    def test_json(self, connect):
        driver = ArmJSON("fake", 8080)
        driver.sock.recv.return_value = (
            b'{"state":"current_arm_state","arm_state":{"joint":[500,0,0,0,0,0],"err":0}}\r\n'
            b'{"command":"movej","receive_state":true}\r\n')
        self.assertEqual(driver.read()[0], .5)
        driver.move(1, [-.25]+[0]*5)
        self.assertEqual(json.loads(driver.sock.sendall.call_args.args[0])["joint"][0], -250)


LIB = Path("build/libsg100_control.dylib")
SDK = Path.home() / "Desktop/SG100_SDK"


@unittest.skipUnless(LIB.exists() and SDK.exists(), "requires local SG100 SDK and bridge")
class CodecTest(unittest.TestCase):
    def test_passive_codec(self):
        with patch("serial.Serial") as serial:
            hand = Hand(LIB, SDK, "R", "fake")
        self.addCleanup(hand.close)
        port = serial.return_value
        port.write.side_effect = len
        port.write.assert_not_called()
        frame = b"HM\x84\xfe\xfd\x26" + b"".join(
            struct.pack("<BBfHHH", i, 7, .01, 0, 0, 0) for i in range(1, 12))
        crc = 0xffffffff
        for byte in frame:
            crc ^= byte << 24
            for _ in range(8):
                crc = ((crc << 1) ^ (0x04c11db7 if crc >> 31 else 0)) & 0xffffffff
        port.read.return_value = frame + struct.pack("<I", crc ^ 0xffffffff)
        self.assertAlmostEqual(hand.read()[0], math.degrees(.01), places=5)
        self.assertEqual(port.write.call_args.args[0], bytes.fromhex("484d00fdfe269d850448"))
        hand.move(1, [1]+[0]*10)
        data = port.write.call_args.args[0]
        self.assertEqual(data[7:-4:16], bytes([7]*11))
        self.assertAlmostEqual(struct.unpack_from("<f", data, 8)[0], math.radians(1))
        for i in range(1,11):
            self.assertEqual(data[8+i*16:22+i*16], bytes(14))
        hand.release()
        released = port.write.call_args.args[0]
        self.assertEqual(released[7:-4:16], bytes([7]*11))
        for i in range(11):
            self.assertEqual(released[8+i*16:22+i*16], bytes(14))
        hand.stop()
        self.assertEqual(port.write.call_args.args[0][7:-4:16], bytes(11))
