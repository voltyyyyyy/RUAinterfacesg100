"""False-color simulator masks. No camera pixels enter this module."""

from concurrent.futures import ThreadPoolExecutor
from copy import copy
from threading import Lock

import numpy as np

BACKGROUND, TABLE, ARM, HAND, OBJECT = range(5)
PALETTE = np.zeros((256, 3), dtype=np.uint8)
PALETTE[:5] = [
    (16, 23, 39),
    (103, 122, 146),
    (40, 125, 245),
    (44, 225, 187),
    (255, 158, 38),
]
PALETTE.setflags(write=False)


def compose(classes):
    if classes.ndim != 2 or classes.dtype != np.uint8 or not classes.size:
        raise ValueError("Expected a nonempty uint8 class map")
    if classes.max() > OBJECT:
        raise ValueError("Invalid class ID")
    return np.take(PALETTE, classes, axis=0, mode="clip")


def geom_classes(model):
    """Station labels. The world plane is the floor, the other world boxes
    represent the tabletop and its markings. Follow ancestry for all digits.
    """
    import mujoco as mj

    labels = np.zeros(model.ngeom, np.uint8)
    for i in range(model.ngeom):
        body = int(model.geom_bodyid[i])
        names = [model.geom(i).name]
        while body:
            names.append(model.body(body).name)
            body = int(model.body_parentid[body])
        if any(n.startswith(("object", "workpiece", "cube", "block")) for n in names):
            labels[i] = OBJECT
        elif "sg100_base_link" in names:
            labels[i] = HAND
        elif "base_link" in names or names[0].startswith("rm65_visual_"):
            labels[i] = ARM
        elif len(names) == 1 and model.geom_type[i] == mj.mjtGeom.mjGEOM_BOX:
            labels[i] = TABLE
    return labels


# Serialize GL setup and teardown (especially GLFW), never camera rendering.
_context_lock = Lock()


class MaskCamera:
    """Own one context on a single dedicated thread for its entire lifetime."""

    def __init__(self, camera):
        self.camera = camera
        self.worker = ThreadPoolExecutor(1, thread_name_prefix=f"mask-{camera}")
        self.renderer = None
        self.pose = None

    def _init(self, source):
        import mujoco as mj

        # Never change the RGB renderer's antialiasing or model.
        self.model = copy(source.model)
        self.model.vis.quality.offsamples = 0
        self.model.vis.global_.offwidth = 240
        self.model.vis.global_.offheight = 180

        self.labels = geom_classes(self.model)
        self.data = mj.MjData(self.model)
        self.pixels = np.empty((180, 240, 2), np.int32)
        with _context_lock:
            self.renderer = mj.Renderer(self.model, height=180, width=240)
        self.renderer.enable_segmentation_rendering()

    def _render(self, source):
        import mujoco as mj

        if self.renderer is None:
            self._init(source)
        with source.lock:
            q = source.q.copy()
            stamp = source.stamp
            if not source.worker.is_alive():
                raise RuntimeError("Simulator stopped")
        if not np.array_equal(q, self.pose):
            self.data.qpos[:] = q
            mj.mj_fwdPosition(self.model, self.data)
            self.renderer.update_scene(self.data, self.camera)
            self.renderer.scene.flags[mj.mjtRndFlag.mjRND_CULL_FACE] = False
            ids = self.renderer.render(out=self.pixels)
            visible = ids[..., 1] == int(mj.mjtObj.mjOBJ_GEOM)
            # Exclude non-geom IDs before indexing the geom lookup table.
            labels = self.labels[np.where(visible, ids[..., 0], 0)]
            labels[~visible] = BACKGROUND
            mask = np.empty((360, 480), np.uint8)
            mask.reshape(180, 2, 240, 2)[:] = labels[:, None, :, None]
            mask.setflags(write=False)
            self.mask, self.pose = mask, q
        return self.mask, stamp

    def capture(self, source):
        return self.worker.submit(self._render, source).result()

    def _close(self):
        if self.renderer is not None:
            with _context_lock:
                self.renderer.close()
                self.renderer = None

    def close(self):
        try:
            self.worker.submit(self._close).result()
        finally:
            self.worker.shutdown()
