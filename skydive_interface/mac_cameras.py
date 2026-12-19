"""Named external cameras only. Drain FFmpeg continuously to avoid buffered video."""
from subprocess import PIPE, Popen, TimeoutExpired
from threading import Event, Thread
from select import select
import time

from .adapter import Camera, Frame


class Feed:
    def __init__(self, key, label, device, fps, *, rotate_180=False):
        self.camera = Camera(id=key, name=label, fps=10)
        self.latest = None
        self.closed = Event()
        # Avoid enlarging the D405's misaligned 424x240 fallback frames.
        size, pixel, filters = "640x480", "uyvy422", "fps=10,scale=960:-2"
        if key == "d405":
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

    def capture(self):
        # A USB reconnect can leave AVFoundation alive but no longer producing frames.
        while not self.closed.is_set():
            with Popen(self.command, stdout=PIPE) as process:
                try:
                    self.drain(process.stdout)
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=1)
                    except TimeoutExpired:
                        process.kill()
            self.closed.wait(1)

    def drain(self, stream):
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
                self.latest = Frame(bytes(buf[:end+2]))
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
    return feeds
