"""Package the MIT Biyi station subset from the pinned checkout."""
import sys
import subprocess
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile, ZIP_DEFLATED
from hashlib import sha256
from base64 import urlsafe_b64encode

root = Path(sys.argv[1]).resolve()
rev = "ae18312f9243a9d3bbb66d15662bbbf630262dd2"
pkg = root / "sg100_teleop"
scene = pkg / "assets/rm65_sg100/mjcf"
name = "rua_biyi_sim-0.1.0"
info = name + ".dist-info/"
records = []


def source(path):
    return subprocess.check_output(
        ["git", "-C", root, "show", rev + ":" + path.resolve().relative_to(root).as_posix()]
    )


def add(path, data):
    digest = urlsafe_b64encode(sha256(data).digest()).decode().rstrip("=")
    records.append(f"{path},sha256={digest},{len(data)}\n")
    archive.writestr(path, data)


files = {pkg / path for path in [
    "camera/realsense_camera.py", "robot/sg100_sdk_driver.py",
    "robot/sg100_restricted_avp_backend.py", "robot/sg100_c_wrapper.cpp",
    "robot/rm65_real.py", "robot/arm_backend.py", "robot/latest_target_buffer.py",
    "robot/rm65_sim.py", "robot/safety_monitor.py",
    "robot/arm_state.py", "robot/joint_trajectory_safety.py", "robot/sg100_driver.py",
    "sim/camera_observations.py", "config/sg100_hardware_map.yaml",
    "config/sg100_joint_semantics.yaml"
]}
for part in ("robot", "scene"):
    xml = scene / f"rm65_sg100_realworld_teleop_{part}.xml"
    files.add(xml)
    for node in ElementTree.fromstring(source(xml)).iter("mesh"):
        if "file" in node.attrib:
            files.add((scene / node.attrib["file"]).resolve())

with ZipFile(f"wheels/{name}-py3-none-any.whl", "w", ZIP_DEFLATED) as archive:
    for path in sorted(files):
        data = source(path)
        if path.name == "sg100_sdk_driver.py":
            # Keep the MSVC path restriction specific to Windows.
            data = data.replace(b'and " " in str(sdk_dir) or', b'and (" " in str(sdk_dir) or')
            data = data.replace(b'or " " in str(WRAPPER_SOURCE):', b'or " " in str(WRAPPER_SOURCE)):')
        add(path.relative_to(root).as_posix(), data)
    add("sg100_teleop/control/station_authority.py",
        b"from skydive_interface.mac_station import require_motion\n")
    add(info + "LICENSE", source(root / "LICENSE"))
    add(info + "METADATA", b"Metadata-Version: 2.1\nName: rua-biyi-sim\nVersion: 0.1.0\n")
    add(info + "WHEEL", b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
    archive.writestr(info + "RECORD", "".join(records) + info + "RECORD,,\n")
