"""Flat palette and station segmentation tests."""

import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec

if find_spec("numpy"):
    import numpy as np

    from skydive_interface import processed as p


@unittest.skipUnless(find_spec("numpy"), "requires NumPy")
class PaletteTests(unittest.TestCase):
    def test_classes(self):
        plane = np.arange(5, dtype=np.uint8)[None]
        rgb = p.compose(plane)
        np.testing.assert_array_equal(rgb[0], p.PALETTE[:5])
        self.assertEqual(np.unique(rgb[0], axis=0).shape, (5, 3))
        for invalid in (rgb, plane.astype(float), plane + 1, plane[:, :0]):
            with self.assertRaises(ValueError):
                p.compose(invalid)


@unittest.skipUnless(
    all(find_spec(m) for m in ("numpy", "mujoco", "sg100_teleop", "scipy")),
    "requires station dependencies",
)
class MaskTests(unittest.TestCase):
    def test_station_masks(self):
        from skydive_interface.sg100 import AdapterError, Simulation

        sim = Simulation()
        self.addCleanup(sim.close)
        labels = p.geom_classes(sim.model)
        self.assertEqual(labels[0], p.BACKGROUND)
        self.assertEqual(labels[1], p.TABLE)
        self.assertEqual(labels[sim.model.geom("rm65_visual_3").id], p.ARM)
        self.assertEqual(labels[sim.model.geom("thumb_link1_visual").id], p.HAND)
        with ThreadPoolExecutor(2) as pool:
            (head, stamp), (wrist, _) = pool.map(
                sim.render_classes, ("head", "right_wrist")
            )
        self.assertEqual(head.shape, (360, 480))
        self.assertFalse(head.flags.writeable)
        self.assertEqual(set(np.unique(head)), {0, 1, 2, 3})
        self.assertIn(p.HAND, wrist)
        self.assertFalse(sim.cache)
        self.assertIsNone(sim.renderer)
        self.assertIsNot(
            sim.mask_cameras["head"].renderer, sim.mask_cameras["right_wrist"].renderer
        )
        time.sleep(0.05)
        same, later = sim.render_classes("head")
        self.assertIs(same, head)
        self.assertGreater(later, stamp)
        with sim.lock:
            sim.q[0] += 0.2
            sim.goal[:] = sim.q
            sim.limiter.reset(sim.q[:6])
        changed, _ = sim.render_classes("head")
        self.assertFalse(np.array_equal(changed, head))
        sim.live = True
        with self.assertRaises(AdapterError):
            sim.render_classes("head")
        sim.live = False
