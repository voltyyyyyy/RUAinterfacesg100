"""Isolated RealSense worker. Only paired JPEGs cross into the control process."""
from functools import lru_cache
from io import BytesIO
import struct
import sys
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFont


@lru_cache
def grid_font():
    try:
        return ImageFont.truetype("/System/Library/Fonts/Monaco.ttf", 35)
    except OSError:
        return ImageFont.load_default(size=35)


def sample_mm(plane, x, y):
    # Avoid reporting a background distance through a hole on an object edge.
    patch = plane[y-2:y+3, x-2:x+3]
    valid = patch[patch > 0]
    if not plane[y, x] or valid.size < 13:
        return None
    return int(np.median(valid))


def depth_grid(plane):
    # Fixed contrast across frames. Black is reserved for missing depth.
    grey = np.clip(255 - (plane.astype(np.float32) - 70) * .4, 32, 255).astype('uint8')
    grey[plane == 0] = 0
    h, w = plane.shape
    size = (960, 2 * round(480 * h / w))
    image = Image.fromarray(grey).resize(size, Image.Resampling.NEAREST).convert("RGB")
    draw = ImageDraw.Draw(image)
    for row in (7, 15, 23):
        y = round(row * image.height / 30)
        for x in (160, 480, 800):
            mm = sample_mm(plane, int((x + .5) * w / image.width), int((y + .5) * h / image.height))
            draw.rounded_rectangle((x-80, y+10, x+80, y+60), 10, fill="#201b16")
            draw.text((x, y+34), str(mm) if mm else "—", font=grid_font(),
                      fill="white", anchor="mm", stroke_width=1)
            draw.ellipse((x-8, y-8, x+8, y+8), "#ff8a27", "#201b16", width=3)
    return image


def jpeg(image):
    buf = BytesIO()
    image.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def run_camera():
    # Keep the same dashboard connection through a brief USB outage.
    failed_since = None
    while True:
        started = time.monotonic()
        try:
            main()
            return
        except RuntimeError as error:
            now = time.monotonic()
            if failed_since is None or last_sent >= started:
                failed_since = now
            if now - failed_since >= 60:
                raise
            print(f"D405 reconnecting: {error}", file=sys.stderr, flush=True)
            time.sleep(2)


last_sent = 0.0


def main():
    import pyrealsense2 as rs

    context = rs.context()
    devices = [d for d in context.devices if "D405" in d.get_info(rs.camera_info.name)]
    if len(devices) != 1:
        raise RuntimeError("Expected one D405")
    sensor = devices[0].first_depth_sensor()
    profiles = [p for p in sensor.get_stream_profiles()
                if p.is_video_stream_profile() and p.fps() == 30
                and p.as_video_stream_profile().width() == 640
                and p.as_video_stream_profile().height() == 480]
    def profile(stream, fmt):
        return next(p for p in profiles if p.stream_type() == stream and p.format() == fmt)

    sensor.open([profile(rs.stream.depth, rs.format.z16), profile(rs.stream.color, rs.format.yuyv)])
    sync = rs.syncer()
    try:
        sensor.start(sync)
        try:
            stream_frames(sync, rs.align(rs.stream.color), rs.yuy_decoder())
        finally:
            sensor.stop()
    finally:
        sensor.close()


def stream_frames(sync, align, decoder):
    global last_sent
    while True:
        frames = sync.wait_for_frames(3000)
        now = time.monotonic()
        if now - last_sent < .095:
            continue
        pair = align.process(frames)
        color, depth = pair.get_color_frame(), pair.get_depth_frame()
        if not color or not depth:
            continue
        decoded = decoder.process(color).as_video_frame()
        rgb = Image.fromarray(np.asanyarray(decoded.get_data()).reshape(480, 640, 3))
        mm = np.rint(np.asanyarray(depth.get_data()) * (depth.get_units() * 1000))
        if mm.shape != (rgb.height, rgb.width):
            raise RuntimeError("Unaligned D405 frames")
        a, b = jpeg(rgb), jpeg(depth_grid(mm))
        sys.stdout.buffer.write(struct.pack("!dII", now, len(a), len(b)) + a + b)
        sys.stdout.buffer.flush()
        last_sent = now


if __name__ == "__main__":
    run_camera()
