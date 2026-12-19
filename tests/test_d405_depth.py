from contextlib import nullcontext
import os
import struct
from threading import Event
import time
import unittest
from unittest.mock import MagicMock, patch

from skydive_interface.mac_cameras import DepthView, Feed

try:
    import numpy as np
except ImportError:
    np = None


class DepthFeedTest(unittest.TestCase):
    def test_paired_frames_keep_capture_time_and_ignore_truncated_pair(self):
        feed = Feed.__new__(Feed)
        feed.depth = DepthView()
        feed.closed = Event()
        stamp = time.monotonic()
        header = struct.pack("!dII", stamp, 3, 4)
        reader, writer = os.pipe()
        with os.fdopen(reader, "rb") as stream:
            feed.open_stream = lambda command: nullcontext(stream)
            with os.fdopen(writer, "wb") as out:
                out.write(header + b"rgbgrid" + header + b"new")
            feed.capture_depth()
        self.assertEqual(feed.latest.jpeg, b"rgb")
        self.assertEqual(feed.depth.latest.jpeg, b"grid")
        self.assertEqual(feed.latest.captured_at, stamp)
        self.assertEqual(feed.depth.latest.captured_at, stamp)

    @unittest.skipIf(np is None, "Mac depth worker needs numpy")
    def test_nine_labels_in_order_and_missing_center(self):
        from skydive_interface.d405_depth import depth_grid
        plane = np.repeat(np.repeat(np.arange(1, 10).reshape(3, 3)*100, 160, 0), 288, 1)
        plane[240, 432] = 0
        with patch("PIL.ImageDraw.ImageDraw.text") as draw:
            image = depth_grid(plane)
        self.assertEqual([c.args[1] for c in draw.call_args_list],
                         ["100", "200", "300", "400", "—", "600", "700", "800", "900"])
        self.assertGreater(image.getpixel((10, 10))[0], image.getpixel((950, 530))[0])

    @unittest.skipIf(np is None, "Mac depth worker needs numpy")
    def test_noise_and_insufficient_coverage(self):
        from skydive_interface.d405_depth import sample_mm
        plane = np.full((5, 5), 142)
        plane[0] = 999
        self.assertEqual(sample_mm(plane, 2, 2), 142)
        plane[:2] = plane[-1] = 0
        self.assertIsNone(sample_mm(plane, 2, 2))

    @unittest.skipIf(np is None, "Mac depth worker needs numpy")
    def test_worker_converts_sensor_units_and_stops(self):
        from io import BytesIO
        from skydive_interface import d405_depth

        rs = MagicMock()
        device = MagicMock()
        device.get_info.side_effect = ["Intel RealSense D405", "123"]
        rs.context.return_value.devices = [device]
        sensor = device.first_depth_sensor.return_value
        profiles = [MagicMock(), MagicMock()]
        for p, stream, fmt in zip(profiles, (rs.stream.depth, rs.stream.color), (rs.format.z16, rs.format.yuyv)):
            p.stream_type.return_value = stream
            p.format.return_value = fmt
            p.fps.return_value = 30
            p.as_video_stream_profile.return_value.width.return_value = 640
            p.as_video_stream_profile.return_value.height.return_value = 480
        sensor.get_stream_profiles.return_value = profiles
        pipeline = rs.syncer.return_value
        pipeline.wait_for_frames.side_effect = [object(), TimeoutError()]
        pair = rs.align.return_value.process.return_value
        decoded = rs.yuy_decoder.return_value.process.return_value.as_video_frame.return_value
        decoded.get_data.return_value = np.zeros((480, 640, 3), dtype='uint8')
        depth = pair.get_depth_frame.return_value
        depth.get_data.return_value = np.full((480, 640), 1420, dtype='uint16')
        depth.get_units.return_value = .0001
        output = BytesIO()
        with patch.dict("sys.modules", pyrealsense2=rs), patch("sys.stdout") as stdout, \
                patch.object(d405_depth, "depth_grid", wraps=d405_depth.depth_grid) as render:
            stdout.buffer = output
            with self.assertRaises(TimeoutError):
                d405_depth.main()
        self.assertTrue((render.call_args.args[0] == 142).all())
        packet = output.getvalue()
        _, size, grid = struct.unpack_from("!dII", packet)
        self.assertEqual(len(packet), 16 + size + grid)
        self.assertEqual(packet[16+size:18+size], b"\xff\xd8")
        sensor.stop.assert_called_once()
        sensor.close.assert_called_once()

    def test_fallback_rejects_striped_resolution(self):
        from io import BytesIO
        from PIL import Image

        feed = Feed.__new__(Feed)
        feed.camera = DepthView.camera.model_copy(update={"id": "d405"})
        feed.closed = Event()
        feed.latest = None
        for width, height in [(424, 240), (1280, 720)]:
            buf = BytesIO()
            Image.new("RGB", (width, height)).save(buf, "JPEG")
            buf.seek(0)
            with patch("skydive_interface.mac_cameras.select", return_value=([buf], [], [])):
                feed.drain(buf, MagicMock())
            self.assertEqual(feed.latest is not None, width == 1280)

    @unittest.skipIf(np is None, "Mac depth worker needs numpy")
    def test_reopens_after_usb_timeout(self):
        from skydive_interface import d405_depth
        with patch.object(d405_depth, "main", side_effect=[RuntimeError("lost USB"), None]) as capture, \
                patch.object(d405_depth.time, "sleep") as pause:
            d405_depth.run_camera()
        self.assertEqual(capture.call_count, 2)
        pause.assert_called_once_with(2)
