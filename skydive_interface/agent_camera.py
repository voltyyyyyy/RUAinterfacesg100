"""Read-only class cameras. This app never mounts the operator API or assets."""

import argparse
import asyncio
import socket
import threading
import time
import webbrowser
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path

import numpy as np
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from PIL import Image

from .adapter import Frame
from .perception import HOME, Perception
from .processed import PALETTE
from .video import Video

LUT = PALETTE.tobytes()


class ClassSource:
    def __init__(self, simulator):
        if type(simulator) is not Perception and (
            simulator.capabilities.mode != "simulator"
            or getattr(simulator, "live", False)
        ):
            raise ValueError("Motion-capable sources are forbidden")
        self.provider = simulator
        self.cache = {}
        self.on_timing = None

    def frame(self, view):
        start = time.perf_counter()
        classes, stamp = self.provider.render_classes(view)
        rendered = time.perf_counter()
        cached, jpeg = self.cache.get(view, (None, None))
        if classes is cached and cached is not None and not classes.flags.writeable:
            composed = rendered
        else:
            if (
                not isinstance(classes, np.ndarray)
                or classes.ndim != 2
                or classes.dtype != np.uint8
            ):
                raise ValueError("Expected a class plane")
            if not classes.size or classes.max() > 4:
                raise ValueError("Invalid class IDs")
            # Pillow applies the same palette in C without a NumPy RGB copy.
            indexed = Image.fromarray(classes)
            indexed.putpalette(LUT)
            rgb = indexed.convert("RGB")
            composed = time.perf_counter()
            buf = BytesIO()
            rgb.save(buf, "JPEG", quality=82, subsampling=0)
            jpeg = buf.getvalue()
            self.cache[view] = classes, jpeg
        if self.on_timing:
            self.on_timing(
                view,
                (rendered - start, composed - rendered, time.perf_counter() - composed),
            )
        return Frame(jpeg, captured_at=stamp)


class ClassVideo(Video):
    def __init__(self, source, camera):
        super().__init__(source, camera)
        self.changed = asyncio.Event()

    async def capture(self):
        await super().capture()
        # Duplicate timestamps are normal between simulation ticks. Video
        # retains that frame only until its original freshness deadline.
        if self.failed:
            # A failed render invalidates the previous frame immediately.
            self.latest = None
        event, self.changed = self.changed, asyncio.Event()
        event.set()

    async def stream(self):
        sent = 0
        while self.status().ok:
            event = self.changed
            if self.sequence != sent:
                sent = self.sequence
                frame = self.latest
                headers = (
                    f"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame.jpeg)}\r\n"
                    f"X-Frame-Sequence: {sent}\r\nX-Captured-At: {frame.captured_at}\r\n\r\n"
                )
                yield headers.encode() + frame.jpeg + b"\r\n"
            try:
                await asyncio.wait_for(event.wait(), self.camera.stale_after_ms / 1000)
            except TimeoutError:
                return


PAGE = """<!doctype html><meta charset=utf-8><title>Simulator</title>
<style>body{margin:0;background:black}img{width:100vw;height:100vh;object-fit:contain;display:block}</style>
<img alt="">
<script>
const img = document.querySelector('img'), base = '/processed/VIEW/';
function clearView() { img.removeAttribute('src'); }
img.onerror = clearView;
async function check() {
  try {
    const r = await fetch(base+'status', {signal:AbortSignal.timeout(250)});
    if (!r.ok || !(await r.json()).ok) clearView();
    else if (!img.hasAttribute('src')) img.src = base+'stream';
  } catch { clearView(); }
  setTimeout(check, 150);
}
check();
</script>"""


def create_agent_app(simulator, *, owns_simulator=True):
    physical = type(simulator) is Perception
    source = ClassSource(simulator)
    cameras = simulator.cameras if physical else simulator.capabilities.cameras
    videos = {
        c.id: ClassVideo(source, c.model_copy(update={"fps": 30, "depth": False}))
        for c in cameras
        if c.id != "overview"
    }

    @asynccontextmanager
    async def lifespan(app):
        if physical:
            await asyncio.to_thread(simulator.start)
        tasks = [asyncio.create_task(v.poll()) for v in videos.values()]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if physical or owns_simulator:
                simulator.close()

    app = FastAPI(lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)
    app.state.videos = videos
    app.state.source = source

    def camera(view):
        if view not in videos:
            raise HTTPException(404)
        return videos[view]

    @app.get("/")
    async def page(view: str = next(iter(videos))):
        camera(view)
        return HTMLResponse(
            PAGE.replace("VIEW", view).replace(
                "Simulator", "Live perception only" if physical else "Simulator"
            ),
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; img-src 'self'; connect-src 'self'; "
                "script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'",
            },
        )

    @app.get("/processed/{view}/status")
    async def status(view: str):
        return camera(view).status()

    @app.get("/processed/{view}/snapshot")
    async def snapshot(view: str):
        video = camera(view)
        data = video.snapshot()
        return Response(
            data,
            media_type="image/jpeg",
            headers={
                "Cache-Control": "no-store",
                "X-Frame-Sequence": str(video.sequence),
                "X-Captured-At": str(video.latest.captured_at),
            },
        )

    @app.get("/processed/{view}/stream")
    async def stream(view: str):
        video = camera(view)
        video.snapshot()
        return StreamingResponse(
            video.stream(),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store"},
        )

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--twin", action="store_true")
    parser.add_argument("--perception", action="store_true")
    parser.add_argument("--model", type=Path)
    parser.add_argument("--port", type=int, default=8797)
    parser.add_argument("--operator-port", type=int)
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    if args.perception and (args.operator_port is not None or args.twin):
        parser.error("Perception cannot start an operator server or simulator")
    if args.model and not args.perception:
        parser.error("--model requires --perception")

    def bind(port):
        sock = socket.socket()
        sock.bind(("127.0.0.1", port))
        return sock

    agent_socket = bind(args.port)
    operator_socket = (
        bind(args.operator_port) if args.operator_port is not None else None
    )
    if args.perception:
        sim = Perception.connect((args.model or HOME / "segmentation").expanduser())
    elif args.twin:
        from .simulator import Simulator

        sim = Simulator()
    else:
        from .sg100 import Simulation

        sim = Simulation()
    app = create_agent_app(sim, owns_simulator=operator_socket is None)
    server = uvicorn.Server(uvicorn.Config(app, access_log=False))
    if operator_socket:
        from .server import create_app

        operator = uvicorn.Server(uvicorn.Config(create_app(sim), access_log=False))
        worker = threading.Thread(
            target=operator.run, kwargs={"sockets": [operator_socket]}
        )
        worker.start()
    url = f"http://127.0.0.1:{agent_socket.getsockname()[1]}/"
    for view in app.state.videos:
        print(f"{url}?view={view}", flush=True)
    if args.open:

        def launch():
            while not server.started and not server.should_exit:
                time.sleep(0.05)
            if server.started:
                webbrowser.open(url)

        threading.Thread(target=launch, daemon=True).start()
    try:
        server.run(sockets=[agent_socket])
    finally:
        if operator_socket:
            operator.should_exit = True
            worker.join()


if __name__ == "__main__":
    main()
