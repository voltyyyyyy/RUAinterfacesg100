"""A minimal two-joint adapter for verifying a new integration without hardware."""

from skydive_interface import Arm, Capabilities, Joint, Position, Reading, RobotAdapter


class BenchArm(RobotAdapter):
    capabilities = Capabilities(
        name="Bench simulator",
        mode="simulator",
        arms=(
            Arm(
                id="bench",
                name="Bench arm",
                joints=(
                    Joint(name="Pan", min_deg=-90, max_deg=90),
                    Joint(name="Tilt", min_deg=-45, max_deg=60),
                ),
            ),
        ),
        reset=True,
    )

    def __init__(self):
        self.angles = [0., 0.]

    def read(self, arm):
        # A driver can read separate commanded and measured values here.
        position = Position(joints_deg=tuple(self.angles))
        return Reading(target=position, measured=position)

    def set_joint(self, arm, joint, position_deg):
        self.angles[joint - 1] = position_deg

    def stop(self, arm):
        # This adapter applies a single update immediately and queues no work.
        pass

    def reset(self, arm):
        self.angles[:] = [0., 0.]


def create_adapter():
    return BenchArm()
