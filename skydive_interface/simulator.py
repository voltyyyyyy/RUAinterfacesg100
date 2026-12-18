"""A software-only, six-axis cartesian test rig with procedural camera views."""

from dataclasses import dataclass
from threading import Lock
from time import monotonic

from .adapter import Arm, Camera, Capabilities, Frame, Joint, Pose, Position, Reading, RobotAdapter
from .views import render

AXES = (
    ("back", "forward", 110),
    ("right", "left", 120),
    ("down", "up", 120),
    ("−roll", "roll", 175),
    ("−pitch", "pitch", 90),
    ("−yaw", "yaw", 180),
)
JOINTS = tuple(Joint(name=f"J{i}", min_deg=-limit, max_deg=limit,
                     negative_label=negative.title(), positive_label=positive.title())
               for i, (negative, positive, limit) in enumerate(AXES, 1))
# An invertible mapping for testing units and direction buttons, not robot IK.
MM_PER_DEG = (2, 1.5, 1)


@dataclass(frozen=True)
class Rig:
    angles: tuple[float, ...] = (0.,) * 6
    grip: float = 65.

    def position(self, arm):
        origin = (260, 145 if arm == "left" else -145, 135)
        xyz = tuple(base + q * scale for base, q, scale in zip(origin, self.angles, MM_PER_DEG))
        return Position(joints_deg=self.angles, gripper_pct=self.grip,
                        cartesian=Pose(position_mm=xyz, rpy_deg=self.angles[3:]))


class Simulator(RobotAdapter):
    capabilities = Capabilities(
        name="Twin arm simulator", mode="simulator", reset=True,
        arms=tuple(Arm(id=s, name=f"{s.title()} arm", joints=JOINTS, gripper=True, cartesian=True)
                   for s in ("left", "right")),
        cameras=(Camera(id="left", name="Left wrist", depth=True),
                 Camera(id="top", name="Top camera", depth=True),
                 Camera(id="right", name="Right wrist", depth=True)),
    )

    def __init__(self):
        self.rigs = {arm.id: Rig() for arm in self.capabilities.arms}
        self.lock = Lock()

    def read(self, arm):
        with self.lock:
            pos = self.rigs[arm].position(arm)
        return Reading(target=pos, measured=pos)

    def set_joint(self, arm, joint, position_deg):
        with self.lock:
            rig = self.rigs[arm]
            values = list(rig.angles)
            values[joint - 1] = position_deg
            self.rigs[arm] = Rig(tuple(values), rig.grip)

    def set_gripper(self, arm, position_pct):
        with self.lock:
            self.rigs[arm] = Rig(self.rigs[arm].angles, position_pct)

    def move(self, arm, direction, amount, free_angle):
        for i, (negative, positive, limit) in enumerate(AXES):
            if direction in (negative, positive):
                delta = amount / MM_PER_DEG[i] if i < 3 else amount
                value = self.rigs[arm].angles[i] + (delta if direction == positive else -delta)
                self.set_joint(arm, i + 1, min(limit, max(-limit, value)))
                return

    def stop(self, arm):
        # Positions update instantaneously. Only the server's hold can repeat.
        pass

    def reset(self, arm):
        with self.lock:
            self.rigs[arm] = Rig()

    def render_classes(self, camera):
        with self.lock:
            stamp = monotonic()
            poses = tuple(self.rigs[arm].position(arm) for arm in ("left", "right"))
        return render(camera, *poses, classes=True), stamp

    def frame(self, camera):
        with self.lock:
            poses = tuple(self.rigs[arm].position(arm) for arm in ("left", "right"))
        jpeg, depth = render(camera, *poses)
        return Frame(jpeg, depth_mm=depth)
