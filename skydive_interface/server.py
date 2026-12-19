"""SkyDive's local API and web dashboard. No robot is contacted by default."""

import asyncio
from typing import Literal
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .adapter import AdapterError, Capabilities, Model, RobotAdapter
from .control import (
    ArmState, CartesianHold, CartesianStep, Control, GripperHold, GripperStep,
    JointHold, JointStep, Renew, Result, Selection, Stop,
)
from .video import DepthCapture, Video, VideoStatus

WEB = Path(__file__).resolve().parent.parent / "web"


class DeviceAction(Model):
    arm: Literal["rm65", "sg100"]
    action: Literal["enable", "disable", "retry"]


class HandGesture(Model):
    arm: Literal["sg100"]
    gesture: Literal["grasp", "relax"]


class InputSource(Model):
    source: Literal["manual", "manus"]


class ReturnDefault(Model):
    confirmed: Literal[True]


class State(Model):
    mode: str
    arms: dict[str, ArmState]
    cameras: dict[str, VideoStatus]


def create_app(adapter: RobotAdapter | None = None, sg100_reader=None, realman_reader=None) -> FastAPI:
    if adapter is None:
        from .simulator import Simulator
        adapter = Simulator()
    control = Control(adapter)
    videos = {c.id: Video(adapter, c) for c in adapter.capabilities.cameras}

    @asynccontextmanager
    async def lifespan(app):
        control.worker.start()
        tasks = [asyncio.create_task(v.poll()) for v in videos.values()]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            control.close()

    app = FastAPI(title="SkyDive Robot Use Agent Interface", version="1.0.0", lifespan=lifespan)

    @app.get("/api/sg100-sdk")
    def sg100_sdk_status():
        if sg100_reader is None: return {"status": "not configured"}
        try:
            sample = sg100_reader.snapshot()
            if sample is None: return {"status": "waiting for callback"}
            return {"status": "sample", "ids": sample.ids, "modes": sample.modes, "positions": sample.positions, "age_ms": sample.age_ms}
        except RuntimeError:
            return {"status": "unavailable"}
    @app.get("/api/realman-sdk")
    def realman_sdk_status():
        if realman_reader is None: return {"status": "not configured"}
        try:
            return {"status": "sample", "state": realman_reader.snapshot()}
        except RuntimeError:
            return {"status": "unavailable"}


    @app.exception_handler(AdapterError)
    async def unavailable(request: Request, exc: AdapterError):
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.exception_handler(RequestValidationError)
    async def bad_request(request: Request, exc: RequestValidationError):
        return JSONResponse(status_code=422, content={"detail": exc.errors()[0]["msg"]})

    @app.middleware("http")
    async def same_origin(request: Request, call_next):
        # The local browser UI and CLI/API clients share the same surface.
        origin = request.headers.get("origin")
        if request.method == "POST" and origin and origin != str(request.base_url).rstrip("/"):
            return JSONResponse(status_code=403, content={"detail": "Use a same-origin request"})
        return await call_next(request)

    if adapter.capabilities.ui_control:
        @app.post("/api/device")
        def device(command: DeviceAction):
            with control.lock:
                control.arm(command.arm)
                if command.action != "enable":
                    control.holds.pop(command.arm, None)
                adapter.configure(command.arm, command.action)
                control.messages[command.arm] = ""
                return {"accepted": True}

    if hasattr(adapter, "gesture") and "sg100" in control.arms:
        @app.post("/api/hand/gesture")
        def gesture(command: HandGesture):
            with control.lock:
                if adapter.moving(command.arm):
                    raise HTTPException(409, "Wait for the current move to finish")
                adapter.gesture(command.gesture)
                control.messages[command.arm] = ""
                return {"accepted": True}

    @app.get("/api/capabilities")
    def capabilities() -> Capabilities:
        return adapter.capabilities.model_copy(update={
            "diagnostics": sg100_reader is not None or realman_reader is not None,
        })

    if hasattr(adapter, "switch") and "sg100" in control.arms:
        @app.post("/api/station/default")
        def return_default(request: ReturnDefault):
            with control.lock:
                if control.holds:
                    raise HTTPException(409, "Release active holds before returning")
                adapter.return_default(request.confirmed)
                for key in control.messages:
                    control.messages[key] = ""
                return {"accepted": True}

        @app.get("/api/hand")
        def hand_status():
            return adapter.status()

        @app.get("/api/station")
        def station():
            # One coherent observation for both dashboard and automation clients.
            with control.lock:
                return {"mode": adapter.capabilities.mode, "arms": control.state(),
                        "hand": adapter.status(), "cameras": {k: v.status() for k, v in videos.items()}}

        @app.post("/api/hand/source")
        def hand_source(request: InputSource):
            with control.lock:
                control.stop("sg100")
                adapter.switch(request.source)
                return adapter.status()

        if adapter.capabilities.mode == "live":
            @app.post("/api/hand/heartbeat")
            def heartbeat():
                adapter.heartbeat()
                return adapter.status()

            @app.post("/api/hand/enable")
            def enable():
                with control.lock:
                    adapter.enable()
                    return adapter.status()

    @app.get("/api/state")
    async def state() -> State:
        arms = await asyncio.to_thread(control.state)
        return State(mode=adapter.capabilities.mode, arms=arms, cameras={k: v.status() for k, v in videos.items()})

    @app.post("/api/joint")
    def joint(step: JointStep) -> Result:
        """Jog one rotary joint by signed degrees, clamped to its declared bounds."""
        return control.request(step)

    @app.post("/api/gripper")
    def gripper(step: GripperStep) -> Result:
        """Set absolute opening or jog by percentage points."""
        return control.request(step)

    @app.post("/api/move")
    def move(step: CartesianStep) -> Result:
        """Request a base-frame translation in mm or a rotation in degrees."""
        return control.request(step)

    @app.post("/api/hold")
    def hold(step: JointHold | GripperHold | CartesianHold | Renew) -> Result | dict:
        """Start a repeating jog or renew its lease with the returned hold_id."""
        if isinstance(step, Renew):
            return control.renew(step)
        return control.request(step, hold=True)

    @app.post("/api/stop")
    def stop(selection: Stop = Stop()):
        """Stop an arm or all arms. A hold_id selects only the corresponding hold."""
        with control.lock:
            result = control.stop(selection.arm, selection.hold_id)
            if adapter.capabilities.ui_control and not selection.hold_id:
                keys = control.arms if selection.arm in ("both", "all") else [selection.arm]
                with adapter.lock:
                    adapter.armed.difference_update(keys)
            return result

    @app.post("/api/reset")
    def reset(selection: Selection = Selection()):
        """Reset one or all arms when supported by the adapter."""
        return control.stop(selection.arm, reset=True)

    def camera(key):
        if key not in videos:
            raise HTTPException(404, "Unknown camera")
        return videos[key]

    @app.get("/api/camera/{camera_id}/depth")
    async def depth(camera_id: str, response: Response) -> DepthCapture:
        """Return matched RGB, a depth preview and base64 little-endian uint16 optical Z in mm."""
        response.headers["Cache-Control"] = "no-store"
        return await camera(camera_id).depth()

    @app.get("/api/camera/{camera_id}/snapshot", response_class=Response,
             responses={200: {"content": {"image/jpeg": {}}}})
    async def snapshot(camera_id: str):
        source = camera(camera_id)
        return Response(source.snapshot(), media_type="image/jpeg", headers={
            "Cache-Control": "no-store", "X-Frame-Sequence": str(source.sequence),
        })

    @app.get("/api/camera/{camera_id}/stream", response_class=StreamingResponse,
             responses={200: {"content": {"multipart/x-mixed-replace": {}}}})
    async def stream(camera_id: str):
        return StreamingResponse(camera(camera_id).stream(),
                                 media_type="multipart/x-mixed-replace; boundary=frame",
                                 headers={"Cache-Control": "no-store"})

    @app.get("/", include_in_schema=False)
    def dashboard():
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})

    app.mount("/web", StaticFiles(directory=WEB), name="web")
    return app
