"""Share one latest JPEG per camera across HTTP clients."""

import asyncio
from base64 import b64encode
from collections import deque
from io import BytesIO
import logging
import time

from fastapi import HTTPException
from PIL import Image, ImageOps

from .adapter import Camera, Frame, Model, RobotAdapter


class VideoStatus(Model):
    ok: bool
    depth: bool
    sequence: int
    fps: float
    age_ms: int | None


class DepthCapture(Model):
    sequence: int
    width: int
    height: int
    rgb_url: str
    depth_url: str
    depth_mm: str


def _encode_depth(frame: Frame, sequence: int) -> DepthCapture:
    """Use a single reference for the image, visualization and exact optical Z."""
    plane = frame.depth_mm
    low, high = plane.getextrema()
    scale = 255 / max(1, high - low)
    grey = plane.convert("I").point(lambda x: (x - low) * scale).convert("L")
    preview = ImageOps.colorize(grey, black="#ffdf65", mid="#2cc8b9", white="#372768")
    if low == 0:
        invalid = plane.convert("L").point([255] + [0] * 255)
        preview.paste((0, 0, 0), mask=invalid)
    buffer = BytesIO()
    preview.save(buffer, "PNG", compress_level=2)
    return DepthCapture(
        sequence=sequence, width=plane.width, height=plane.height,
        rgb_url="data:image/jpeg;base64," + b64encode(frame.jpeg).decode("ascii"),
        depth_url="data:image/png;base64," + b64encode(buffer.getvalue()).decode("ascii"),
        depth_mm=b64encode(plane.tobytes()).decode("ascii"),
    )


class Video:
    def __init__(self, source: RobotAdapter, camera: Camera):
        self.source = source
        self.camera = camera
        self.interval = 1 / camera.fps
        self.latest: Frame | None = None
        self.sequence = 0
        self.times = deque(maxlen=32)
        self.failed = False

    async def capture(self):
        # A blocked or offline camera must not delay HTTP stop or hold expiry.
        try:
            frame = await asyncio.to_thread(self.source.frame, self.camera.id)
            if frame is None:
                return
            if self.latest and frame.captured_at <= self.latest.captured_at:
                return
            if not (0 <= time.monotonic() - frame.captured_at and
                    frame.jpeg.startswith(b"\xff\xd8") and frame.jpeg.endswith(b"\xff\xd9")):
                raise ValueError("Expected a monotonic timestamp and JPEG bytes")
            if self.camera.depth and frame.depth_mm is not None:
                with Image.open(BytesIO(frame.jpeg)) as rgb:
                    if frame.depth_mm.mode != "I;16" or frame.depth_mm.size != rgb.size:
                        raise ValueError("Expected an aligned I;16 depth image at the RGB resolution")
            self.failed = False
            self.latest = frame
            self.sequence += 1
            self.times.append(frame.captured_at)
        except Exception:
            if not self.failed:
                logging.getLogger(__name__).exception("Camera %s unavailable", self.camera.id)
            self.failed = True

    async def poll(self):
        while True:
            started = time.monotonic()
            await self.capture()
            await asyncio.sleep(max(0, self.interval - (time.monotonic() - started)))

    def status(self):
        age = round((time.monotonic() - self.latest.captured_at) * 1000) if self.latest else None
        ok = age is not None and age <= self.camera.stale_after_ms
        fps = 0.0
        if ok and len(self.times) > 1:
            fps = (len(self.times) - 1) / (self.times[-1] - self.times[0])
        has_depth = ok and self.camera.depth and self.latest.depth_mm is not None
        return VideoStatus(ok=ok, depth=has_depth, sequence=self.sequence, age_ms=age, fps=round(fps, 1))

    async def depth(self):
        if not self.camera.depth:
            raise HTTPException(409, "This camera has no depth channel")
        if not self.status().depth:
            raise HTTPException(503, "Waiting for an aligned depth frame")
        return await asyncio.to_thread(_encode_depth, self.latest, self.sequence)

    def snapshot(self):
        if not self.status().ok:
            raise HTTPException(503, "Waiting for a fresh camera frame")
        return self.latest.jpeg

    async def stream(self):
        sent = 0
        while True:
            if self.sequence > sent and self.status().ok:
                sent = self.sequence
                data = self.latest.jpeg
                yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(data)).encode() + b"\r\n\r\n" + data + b"\r\n")
            await asyncio.sleep(self.interval / 2)
