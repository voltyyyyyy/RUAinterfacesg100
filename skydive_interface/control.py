"""HTTP command schemas and independent, expiring arm holds."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from threading import Event, RLock, Thread
import time
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import Field, model_validator

from .adapter import AdapterError, Arm, Direction, JogRefused, Model, Position, Reading, RobotAdapter

log = logging.getLogger(__name__)


class JointStep(Model):
    arm: str
    joint: int = Field(ge=1, strict=True, description="One-based index in the arm's joint list")
    delta_deg: float = Field(strict=True)


class GripperStep(Model):
    arm: str
    position_pct: float | None = Field(default=None, ge=0, le=100, strict=True)
    delta_pct: float | None = Field(default=None, strict=True)

    @model_validator(mode="after")
    def check_amount(self):
        if (self.position_pct is None) == (self.delta_pct is None):
            raise ValueError("Choose position_pct or delta_pct")
        return self


class CartesianStep(Model):
    arm: str
    direction: Direction
    distance_mm: float | None = Field(default=None, gt=0, strict=True)
    delta_deg: float | None = Field(default=None, strict=True)
    free_angle: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def check_units(self):
        rotate = self.direction in ("roll", "pitch", "yaw")
        if rotate and (self.delta_deg is None or self.distance_mm is not None or self.free_angle):
            raise ValueError("Rotations use signed delta_deg only")
        if not rotate and (self.distance_mm is None or self.delta_deg is not None):
            raise ValueError("Translations use a positive distance_mm")
        return self


class JointHold(JointStep):
    kind: Literal["joint"]


class GripperHold(GripperStep):
    kind: Literal["gripper"]
    delta_pct: float = Field(strict=True)
    position_pct: None = None


class CartesianHold(CartesianStep):
    kind: Literal["move"]


class Renew(Model):
    arm: str
    hold_id: str = Field(min_length=1)


class Selection(Model):
    arm: str = "all"


class Stop(Selection):
    hold_id: str | None = Field(default=None, min_length=1)


class Result(Model):
    arm: str
    accepted: bool
    target: Position
    hold_id: str | None = None
    message: str = ""


class ArmState(Model):
    ready: bool = False
    busy: bool = False
    holding: bool = False
    reason: str = ""
    message: str = ""
    target: Position | None = None
    measured: Position | None = None
    position_mm: tuple[float, float, float] | None = None
    rpy_deg: tuple[float, float, float] | None = None
    limit_joints: tuple[int, ...] = ()
    blocked_joints: tuple[int, ...] = ()
    blocked_directions: dict[int, Literal[-1, 1]] = Field(default_factory=dict)
    grip_limit: Literal["min", "max"] | None = None


Step = JointStep | GripperStep | CartesianStep


@dataclass
class Hold:
    request: Step
    token: str
    expires: float
    next_tick: float


def _validate(arm: Arm, reading: Reading):
    for state in (reading.target, reading.measured):
        if len(state.joints_deg) != len(arm.joints):
            raise AdapterError("Joint count disagrees with the adapter description")
        if arm.gripper and state.gripper_pct is None:
            raise AdapterError("Gripper reading unavailable")
        if arm.cartesian and state.cartesian is None:
            raise AdapterError("Cartesian pose unavailable")
    return reading


def _bound(value, low, high):
    return min(high, max(low, value))


class Control:
    """Serialize adapter operations so every nudge starts from a consistent target."""

    def __init__(self, adapter: RobotAdapter, clock=time.monotonic):
        self.adapter = adapter
        self.clock = clock
        caps = adapter.capabilities
        self.arms = {arm.id: arm for arm in caps.arms}
        self.repeat = caps.hold_repeat_ms / 1000
        self.timeout = caps.hold_timeout_ms / 1000
        self.holds: dict[str, Hold] = {}
        self.messages = dict.fromkeys(self.arms, "")
        self.lock = RLock()
        self.closed = Event()
        self.worker = Thread(target=self._run, name="skydive-holds", daemon=True)

    def arm(self, key):
        if key not in self.arms:
            raise HTTPException(404, "Unknown arm")
        return self.arms[key]

    def _read(self, arm: Arm, require_ready=False):
        try:
            reading = _validate(arm, self.adapter.read(arm.id))
        except AdapterError:
            raise
        except Exception as exc:
            log.exception("Could not read %s", arm.id)
            raise AdapterError("Arm reading unavailable") from exc
        if require_ready and not reading.ready:
            raise HTTPException(409, reading.reason or "Arm unavailable")
        return reading

    def state(self):
        with self.lock:
            result = {}
            for arm in self.arms.values():
                try:
                    r = self._read(arm)
                    grip = r.target.gripper_pct
                    pose = r.measured.cartesian
                    limits = [i for i, (x, spec) in enumerate(zip(r.target.joints_deg, arm.joints), 1)
                              if x <= spec.min_deg + 1e-6 or x >= spec.max_deg - 1e-6]
                    directions = dict(r.blocked_directions)
                    for i in limits:
                        spec = arm.joints[i-1]
                        directions[i] = -1 if r.target.joints_deg[i-1] <= spec.min_deg + 1e-6 else 1
                    result[arm.id] = ArmState(
                        blocked_directions=directions, blocked_joints=tuple(r.blocked_directions),
                        ready=r.ready, reason=r.reason, busy=arm.id in self.holds or self.adapter.moving(arm.id),
                        holding=arm.id in self.holds, message=self.messages[arm.id],
                        measured=r.measured, target=r.target, limit_joints=limits,
                        grip_limit=None if grip is None else "min" if grip <= 0 else "max" if grip >= 100 else None,
                        position_mm=pose.position_mm if pose else None, rpy_deg=pose.rpy_deg if pose else None,
                    )
                except AdapterError as exc:
                    result[arm.id] = ArmState(reason=str(exc))
            return result

    def _apply(self, req: Step) -> Result:
        arm = self.arm(req.arm)
        r = self._read(arm, require_ready=True)
        if isinstance(req, JointStep):
            if req.joint > len(arm.joints):
                raise HTTPException(422, "Joint index out of range")
            spec = arm.joints[req.joint - 1]
            before = r.target.joints_deg[req.joint - 1]
            requested = before + req.delta_deg
            target = _bound(requested, spec.min_deg, spec.max_deg)
            if getattr(self.adapter, "reject_joint_overshoot", False) and abs(requested - target) > 1e-9:
                message = (
                    f"J{req.joint} step refused. Allowed range "
                    f"{spec.min_deg:.2f}° to {spec.max_deg:.2f}°. Target unchanged."
                )
                self.messages[arm.id] = message
                return Result(arm=arm.id, accepted=False, target=r.target, message=message)
            if target == before or r.blocked_directions.get(req.joint, 0) * req.delta_deg > 0:
                message = f"J{req.joint} · No further travel in this direction"
                self.messages[arm.id] = message
                return Result(arm=arm.id, accepted=False, target=r.target, message=message)
            try:
                self.adapter.set_joint(arm.id, req.joint, target)
            except JogRefused as exc:
                self.messages[arm.id] = str(exc)
                return Result(arm=arm.id, accepted=False, target=r.target, message=str(exc))
        elif isinstance(req, GripperStep):
            if not arm.gripper:
                raise HTTPException(409, "This arm has no gripper")
            before = r.target.gripper_pct
            target = req.position_pct if req.delta_pct is None else _bound(before + req.delta_pct, 0, 100)
            if target != before:
                self.adapter.set_gripper(arm.id, target)
        else:
            if not arm.cartesian:
                raise HTTPException(409, "This arm has no Cartesian controls")
            amount = req.distance_mm if req.delta_deg is None else req.delta_deg
            if amount:
                self.adapter.move(arm.id, req.direction, amount, req.free_angle)
        updated = self._read(arm).target
        changed = updated != r.target
        self.messages[arm.id] = "" if changed else "At limit or already at target"
        return Result(arm=arm.id, accepted=changed, target=updated, message=self.messages[arm.id])

    def request(self, req: Step, hold=False) -> Result:
        with self.lock:
            if req.arm in self.holds or (hold and self.adapter.moving(req.arm)):
                raise HTTPException(409, "Arm already has an active jog")
            caps = self.adapter.capabilities
            if caps.single_step:
                if hold or not isinstance(req, JointStep) or abs(req.delta_deg) not in {p.deg for p in caps.presets.values()}:
                    raise HTTPException(422, "Choose a single joint step")
                maximum = self.arm(req.arm).max_step_deg
                if maximum is not None and abs(req.delta_deg) > maximum:
                    raise HTTPException(422, f"Maximum step is {maximum:g}°")
                if self.adapter.moving(req.arm):
                    raise HTTPException(409, "Wait for the current move to finish")
            elif caps.ui_control and isinstance(req, JointStep):
                if abs(req.delta_deg) > (1 if hold else 10):
                    raise HTTPException(422, "Maximum 1° per hold step or 10° per click")
            result = self._apply(req)
            if hold and result.accepted:
                now = self.clock()
                token = uuid4().hex
                self.holds[req.arm] = Hold(req, token, now + self.timeout, now + self.repeat)
                return result.model_copy(update={"hold_id": token})
            return result

    def renew(self, req: Renew):
        with self.lock:
            job = self.holds.get(req.arm)
            now = self.clock()
            if job is None or job.token != req.hold_id or now >= job.expires:
                raise HTTPException(409, "Hold has ended")
            job.expires = now + self.timeout
            return {"arm": req.arm, "holding": True, "hold_id": req.hold_id}

    def stop(self, key, hold_id=None, reset=False):
        with self.lock:
            arms = list(self.arms) if key in ("all", "both") else [self.arm(key).id]
            if hold_id and (len(arms) != 1 or key not in self.holds or self.holds[key].token != hold_id):
                raise HTTPException(409, "Hold has ended")
            if reset and not self.adapter.capabilities.reset:
                raise HTTPException(409, "Reset unavailable")
            if reset:
                # Validate the entire group before touching any adapter. A
                # read-only arm must never receive a reset through 'all'.
                for arm in arms:
                    self._read(self.arm(arm), require_ready=True)
            failures = []
            for arm in arms:
                self.holds.pop(arm, None)
                try:
                    if hold_id:
                        self.adapter.end_hold(arm)
                    else:
                        self.adapter.stop(arm)
                    self.messages[arm] = "Stopped"
                except Exception:
                    log.exception("Could not stop %s", arm)
                    failures.append(arm)
            if failures:
                raise AdapterError(f"Could not stop {', '.join(failures)}")
            if reset:
                for arm in arms:
                    self.adapter.reset(arm)
                    self.messages[arm] = ""
            return {"arm": key, ("reset" if reset else "stopped"): True}

    def tick(self):
        with self.lock:
            for key, job in list(self.holds.items()):
                now = self.clock()
                if now >= job.expires:
                    reason = "Hold expired"
                elif now < job.next_tick or self.adapter.moving(key):
                    continue
                else:
                    try:
                        result = self._apply(job.request)
                        if result.accepted:
                            job.next_tick = self.clock() + self.repeat
                            continue
                        reason = result.message
                        if isinstance(job.request, JointStep) and self.adapter.capabilities.ui_control:
                            # Already stationary at the limit. End the repeat lease
                            # without sending a device stop or dropping joint feedback.
                            self.holds.pop(key, None)
                            self.messages[key] = reason
                            continue
                    except (HTTPException, AdapterError) as exc:
                        reason = exc.detail if isinstance(exc, HTTPException) else str(exc)
                    except Exception:
                        log.exception("Adapter error during hold")
                        reason = "Adapter error"
                try:
                    self.stop(key)
                except AdapterError as exc:
                    reason = str(exc)
                self.messages[key] = reason

    def _run(self):
        while not self.closed.wait(min(0.02, self.repeat, self.timeout)):
            self.tick()

    def close(self):
        self.closed.set()
        if self.worker.is_alive():
            self.worker.join(timeout=2)
        try:
            with self.lock:
                for key in list(self.holds):
                    try:
                        self.stop(key)
                    except AdapterError:
                        log.warning("Stop failed during shutdown for %s", key)
        finally:
            self.adapter.close()
