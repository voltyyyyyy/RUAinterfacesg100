"""The public adapter boundary. Hardware drivers implement RobotAdapter."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from PIL import Image

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]+$")]
Vector3 = tuple[float, float, float]
Direction = Literal["forward", "back", "left", "right", "up", "down", "roll", "pitch", "yaw"]


class Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class Joint(Model):
    name: str = Field(min_length=1)
    min_deg: float
    max_deg: float
    negative_label: str | None = None
    positive_label: str | None = None

    @model_validator(mode="after")
    def ordered(self):
        if self.min_deg >= self.max_deg:
            raise ValueError("Joint lower limit must be less than upper limit")
        return self


class Arm(Model):
    id: Identifier
    name: str = Field(min_length=1)
    joints: tuple[Joint, ...] = Field(min_length=1)
    gripper: bool = False
    cartesian: bool = False
    max_step_deg: float | None = Field(default=None, gt=0)


class Camera(Model):
    id: Identifier
    name: str = Field(min_length=1)
    depth: bool = False
    fps: float = Field(default=12, gt=0)
    stale_after_ms: int = Field(default=1500, gt=0)


class Preset(Model):
    mm: float = Field(gt=0)
    deg: float = Field(gt=0)
    grip: float = Field(gt=0, le=100)


class Capabilities(Model):
    name: str = Field(min_length=1)
    mode: Literal["live", "simulator"]
    arms: tuple[Arm, ...] = Field(min_length=1)
    cameras: tuple[Camera, ...] = ()
    reset: bool = False
    ui_control: bool = False
    single_step: bool = False
    diagnostics: bool = False
    hold_timeout_ms: int = Field(default=450, gt=0)
    hold_repeat_ms: int = Field(default=200, gt=0)
    presets: dict[str, Preset] = Field(default={
        "Fine": Preset(mm=1, deg=1, grip=5),
        "Normal": Preset(mm=5, deg=3, grip=10),
        "Large": Preset(mm=20, deg=10, grip=20),
        "XL": Preset(mm=40, deg=20, grip=20),
    }, min_length=1)

    @model_validator(mode="after")
    def identifiers(self):
        for group in (self.arms, self.cameras):
            if len({entry.id for entry in group}) != len(group):
                raise ValueError("Duplicate arm or camera ID")
        if any(a.id in {"all", "both"} for a in self.arms):
            raise ValueError("Arm IDs 'all' and 'both' are reserved for Stop")
        return self


class Pose(Model):
    position_mm: Vector3
    rpy_deg: Vector3


class Position(Model):
    joints_deg: tuple[float, ...]
    gripper_pct: float | None = None
    cartesian: Pose | None = None


class Reading(Model):
    blocked_directions: dict[int, Literal[-1, 1]] = Field(default_factory=dict)
    target: Position
    measured: Position
    ready: bool = True
    reason: str = ""


@dataclass(frozen=True)
class Frame:
    """JPEG and optional aligned I;16 optical depth in mm from the same capture."""

    jpeg: bytes
    captured_at: float = field(default_factory=time.monotonic)
    depth_mm: Image.Image | None = None


class AdapterError(RuntimeError):
    """Raise with a short, operator-facing explanation when a request cannot run."""


class JogRefused(AdapterError):
    """A jog was declined without a device fault."""


class RobotAdapter(ABC):
    """Synchronous adapter API. Each action updates the held target before returning."""

    capabilities: Capabilities

    @abstractmethod
    def read(self, arm: str) -> Reading:
        """Return held targets and current measurements in capability order."""

    @abstractmethod
    def set_joint(self, arm: str, joint: int, position_deg: float) -> None:
        """Accept a single absolute rotary target. Joint numbers start at 1."""

    @abstractmethod
    def stop(self, arm: str) -> None:
        """Cancel ongoing work for the specified arm. Must be idempotent."""

    def moving(self, arm: str) -> bool:
        return False

    def end_hold(self, arm: str) -> None:
        self.stop(arm)

    def set_gripper(self, arm: str, position_pct: float) -> None:
        """Accept an absolute opening percentage from 0 (closed) to 100 (open)."""
        raise AdapterError("Gripper unavailable")

    def move(self, arm: str, direction: Direction, amount: float, free_angle: bool) -> None:
        """Translate by positive mm or rotate by signed degrees in the base frame."""
        raise AdapterError("Cartesian controls unavailable")

    def frame(self, camera: str) -> Frame | None:
        """Return the latest frame without waiting, or None while disconnected."""
        return None

    def reset(self, arm: str) -> None:
        """Optional explicit per-arm reset, available only if declared by capabilities."""
        raise AdapterError("Reset unavailable")

    def close(self) -> None:
        """Release resources owned by this adapter."""
