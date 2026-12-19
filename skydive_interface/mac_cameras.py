"""Named external cameras only. Drain FFmpeg continuously to avoid buffered video."""
from contextlib import ExitStack, contextmanager
from subprocess import PIPE, Popen, TimeoutExpired
from threading import Event, Thread
from select import select
from io import BytesIO
from PIL import Image
import logging
import os
import socket
from pathlib import Path
import struct
import sys
import time

from .adapter import Camera, Frame


class DepthView:
    camera = Camera(id="d405_depth", name="D405 · Depth (mm)", fps=10, stale_after_ms=750)
    latest = None


class Feed:
    def __init__(self, key, label, device, fps, *, rotate_180=False):
        self.camera = Camera(id=key, name=label, fps=10)
        self.latest = None
        self.closed = Event()
        # Avoid enlarging the D405's misaligned 424x240 fallback frames.
        size, pixel, filters = "640x480", "uyvy422", "fps=10,scale=960:-2"
        if key == "d405":
            self.depth = DepthView()
            size, pixel, filters = "1280x720", "yuyv422", "fps=10"
            fps = "30000030/1000000"  # Exact AVFoundation frame rate on this D405.
        if rotate_180:
            filters += ",hflip,vflip"
        self.command = [
            "ffmpeg", "-nostdin", "-loglevel", "error", "-f", "avfoundation",
            "-framerate", str(fps), "-video_size", size, "-pixel_format", pixel,
            "-i", device + ":none", "-an", "-vf", filters,
            "-c:v", "mjpeg", "-q:v", "4", "-f", "image2pipe", "-"
        ]
        self.thread = Thread(target=self.capture, daemon=True)
        self.thread.start()

    @contextmanager
    def open_stream(self, command=None):
        with Popen(command or self.command, stdout=PIPE) as process:
            try:
                yield process.stdout
            finally:
                process.terminate()
                try:
                    process.wait(timeout=1)
                except TimeoutExpired:
                    process.kill()

    @contextmanager
    def depth_stream(self, command):
        # A separately authorized worker can connect once via a private session directory.
        path = os.environ.get("SKYDIVE_D405_SOCKET")
        if not path:
            with self.open_stream(command) as stream:
                yield stream
            return
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(path)
            listener.listen(1)
            try:
                deadline = time.monotonic() + 120
                while not self.closed.is_set() and time.monotonic() < deadline:
                    if select([listener], [], [], .25)[0]:
                        conn, _ = listener.accept()
                        break
                else:
                    raise TimeoutError("D405 worker unavailable")
            finally:
                os.unlink(path)
            with conn, conn.makefile("rb") as stream:
                yield stream

    def capture_depth(self):
        # The direct launcher can run in a lighter venv without the macOS SDK.
        python = Path(__file__).resolve().parents[1] / "local/mac-venv/bin/python"
        command = [str(python) if python.exists() else sys.executable,
                   str(Path(__file__).with_name("d405_depth.py"))]
        # Keep the transport open while the worker reopens a disconnected camera.
        # Video.status still expires old frames independently of this timeout.
        with self.depth_stream(command) as stream:
            buf = bytearray()
            deadline = time.monotonic() + 75
            while not self.closed.is_set() and time.monotonic() < deadline:
                if not select([stream], [], [], .25)[0]:
                    continue
                chunk = stream.read1(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                while len(buf) >= 16:
                    stamp, rgb, grid = struct.unpack_from("!dII", buf)
                    end = 16 + rgb + grid
                    if end > 8_000_000:
                        raise ValueError("Invalid D405 frame length")
                    if len(buf) < end:
                        break
                    self.latest = Frame(bytes(buf[16:16+rgb]), stamp)
                    self.depth.latest = Frame(bytes(buf[16+rgb:end]), stamp)
                    del buf[:end]
                    deadline = time.monotonic() + 75

    def capture(self):
        if self.camera.id == "d405":
            try:
                self.capture_depth()
            except (OSError, ValueError):
                logging.exception("D405 worker failed")
            if self.closed.is_set():
                return
            self.depth.latest = None
            logging.warning("D405 depth unavailable. Using RGB only until restart.")

        # A USB reconnect can leave AVFoundation alive but no longer producing frames.
        while not self.closed.is_set():
            with ExitStack() as warmup:
                if self.camera.id == "d405":
                    # The first AVFoundation client can receive striped frames.
                    # Keep it open until the second client delivers a JPEG.
                    first = warmup.enter_context(self.open_stream())
                    select([first], [], [], 2)
                    if self.closed.is_set():
                        return
                with self.open_stream() as stream:
                    self.drain(stream, warmup)
            self.closed.wait(1)

    def drain(self, stream, warmup):
        buf = bytearray()
        deadline = time.monotonic() + 8
        while not self.closed.is_set() and time.monotonic() < deadline:
            if not select([stream], [], [], .25)[0]:
                continue
            chunk = stream.read1(65536)
            if not chunk:
                return
            buf.extend(chunk)
            while (end := buf.find(b"\xff\xd9")) >= 0:
                jpeg = bytes(buf[:end+2])
                if self.camera.id == "d405":
                    # AVFoundation sometimes silently renegotiates to striped 424x240.
                    try:
                        with Image.open(BytesIO(jpeg)) as image:
                            if image.size != (1280, 720):
                                return
                    except OSError:
                        return
                self.latest = Frame(jpeg)
                warmup.close()
                deadline = time.monotonic() + 3
                del buf[:end+2]
            if len(buf) > 8_000_000:
                return

    def close(self):
        self.closed.set()
        self.thread.join()


def external_feeds(stack):
    feeds = {}
    for args in (("dh", "Overhead · DH Camera", "DH Camera", 10),
                 ("d405", "RealSense D405", "Intel(R) RealSense(TM) Depth Camera 405  Depth", 30)):
        feed = Feed(*args)
        stack.callback(feed.close)
        feeds[feed.camera.id] = feed
    feeds["d405_depth"] = feeds["d405"].depth
    return feeds
