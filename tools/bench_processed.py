"""Benchmark concurrent simulator MJPEG streams through local HTTP, including transfer."""

import argparse
import asyncio
import socket
import sys
import time
from email.parser import BytesParser
from pathlib import Path
from urllib.request import urlopen

import numpy as np
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from skydive_interface.agent_camera import create_agent_app


def consume(url, start, seconds):
    received, gaps, previous = [], 0, None
    with urlopen(url, timeout=10) as response:
        while time.monotonic() < start + seconds:
            if response.readline() != b"--frame\r\n":
                raise RuntimeError("Lost MJPEG stream")
            lines = [response.readline() for _ in range(5)]
            headers = BytesParser().parsebytes(b"".join(lines))
            data = response.read(int(headers["Content-Length"]))
            now = time.monotonic()
            if not data.endswith(b"\xff\xd9") or response.read(2) != b"\r\n":
                raise RuntimeError("Truncated JPEG")
            if start <= now < start + seconds:
                seq = int(headers["X-Frame-Sequence"])
                if previous is not None:
                    gaps += seq - previous - 1
                previous = seq
                received.append(now - float(headers["X-Captured-At"]))
    return received, gaps


async def bench(args):
    from skydive_interface.sg100 import Simulation

    sim = Simulation()
    app = create_agent_app(sim)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{sock.getsockname()[1]}/processed"
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
    serving = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            if serving.done():
                raise RuntimeError("Server startup failed")
            await asyncio.sleep(0.01)
        videos = app.state.videos
        deadline = time.monotonic() + 20
        while not all(v.status().ok for v in videos.values()):
            if time.monotonic() >= deadline:
                raise RuntimeError("Segmentation unavailable")
            await asyncio.sleep(0.05)
        start = time.monotonic() + 1
        stages = {name: [] for name in videos}

        def record(view, times):
            if start <= time.monotonic() < start + args.seconds:
                stages[view].append(times)

        app.state.source.on_timing = record
        streams = [
            asyncio.create_task(
                asyncio.to_thread(consume, f"{url}/{name}/stream", start, args.seconds)
            )
            for name in videos
        ]
        while time.monotonic() < start + args.seconds:
            if not args.static:
                sim.set_joint("rm65", 1, -12 + 12 * np.sin(time.monotonic()))
            await asyncio.sleep(0.015)
        passed = True
        for name, task in zip(videos, streams):
            delays, gaps = await task
            if not delays or not stages[name]:
                raise RuntimeError(f"No samples from {name}")
            fps = len(delays) / args.seconds
            print(f"{name}: {fps:.2f} FPS, skipped {gaps}, {args.seconds:g} s")
            for label, values in zip(
                ("HTTP", "mask", "compose", "JPEG"),
                [delays, *np.asarray(stages[name]).T],
            ):
                p50, p95 = np.percentile(values, [50, 95]) * 1000
                print(f"  {label}: p50 {p50:.2f} ms, p95 {p95:.2f} ms")
                if label == "HTTP":
                    passed &= fps >= 24 and p95 <= 40
        print("PASS" if passed else "BELOW TARGET")
        return passed
    finally:
        server.should_exit = True
        await serving


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=600)
    parser.add_argument("--static", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.seconds <= 0:
        parser.error("Duration must be positive")
    if not asyncio.run(bench(args)) and args.check:
        sys.exit(1)
