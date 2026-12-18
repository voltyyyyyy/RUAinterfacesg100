"""Build an executable macOS archive without machine-specific configuration."""

import hashlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

dest = Path("dist/RUA-Mac.zip")
dest.parent.mkdir(exist_ok=True)
files = [
    Path("Start RUA.command"),
    Path("Start Agent Cameras.command"),
    Path("Start Camera Perception.command"),
    Path("tools/train_colors.py"),
    Path("README.md"),
    Path("tools/bench_processed.py"),
    *Path("docs").glob("*"),
    *Path("skydive_interface").glob("*.py"),
    *Path("web").glob("*"),
    *Path("wheels").rglob("*"),
]
with ZipFile(dest, "w", ZIP_DEFLATED) as archive:
    for path in files:
        if not path.is_file():
            continue
        info = ZipInfo.from_file(path, "RUA/" + path.as_posix())
        info.create_system = 3
        info.external_attr = (0o100755 if path.suffix == ".command" else 0o100644) << 16
        archive.writestr(info, path.read_bytes(), compress_type=ZIP_DEFLATED)
with ZipFile(dest) as archive:
    assert archive.testzip() is None
    for line in archive.read("RUA/wheels/SHA256SUMS").decode().splitlines():
        digest, name = line.split()
        assert hashlib.sha256(archive.read("RUA/" + name)).hexdigest() == digest
print(dest.resolve())
