"""Fit a per-camera color lookup from operator-supplied RGB and label PNG pairs."""

import argparse
from pathlib import Path

import numpy as np
from PIL import Image
from scipy.ndimage import distance_transform_edt


def train(folder):
    counts = np.zeros((32, 32, 32, 5), dtype=np.int64)
    for path in sorted(folder.glob("*.rgb.png")):
        labels = path.with_name(path.name.removesuffix(".rgb.png") + ".labels.png")
        with Image.open(path) as image, Image.open(labels) as mask:
            if image.size != mask.size or mask.mode not in ("L", "P"):
                raise ValueError(f"{labels}: expected aligned indexed or grayscale PNG")
            rgb = np.asarray(
                image.convert("RGB").resize((320, 240), Image.Resampling.BILINEAR)
            )
            plane = np.asarray(mask.resize((320, 240), Image.Resampling.NEAREST))
        if not np.isin(plane, (0, 1, 2, 3, 4, 255)).all():
            raise ValueError(f"{labels}: invalid class ID")
        valid = plane != 255
        r, g, b = (rgb[valid] >> 3).T
        np.add.at(counts, (r, g, b, plane[valid]), 1)
    winners = counts.argmax(axis=-1).astype(np.uint8)
    empty = counts.sum(axis=-1) == 0
    if set(np.unique(winners[~empty])) != set(range(5)):
        raise ValueError(f"{folder}: need distinct examples of all five classes")
    distance, nearest = distance_transform_edt(empty, return_indices=True)
    table = winners[tuple(nearest)]
    table[distance > 2] = 0
    return table


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("samples", type=Path)
    parser.add_argument(
        "--out",
        type=Path,
        default=Path.home() / "Library/Application Support/RUA/segmentation",
    )
    args = parser.parse_args()
    models = {role: train(args.samples / role) for role in ("head", "right_wrist")}
    args.out.mkdir(parents=True, exist_ok=True)
    for role, table in models.items():
        np.save(args.out / (role + ".npy"), table, allow_pickle=False)
    print("Calibrated both cameras in", args.out)
