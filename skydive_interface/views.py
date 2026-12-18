"""Generate simulator images directly from tool poses with no recorded media."""

from functools import lru_cache
from io import BytesIO
from math import cos, radians, sin

from PIL import Image, ImageDraw

STYLES = (("#54c9ff", "#16739b"), ("#ffc273", "#a9672a"))
W, H = 832, 468


def _workpiece(draw, depth, table_z, x, y, scale, colors):
    r = 36 * scale
    if depth is None:
        draw.ellipse((x - r, y - r, x + r, y + r), 4)
        bore = r * .52
        draw.ellipse((x - bore, y + 3 - bore, x + bore, y + 3 + bore), 1)
        return
    for dx, dy, radius, fill in [(8, 11, r + 3, "#121b28"), (0, 5, r, colors[1]),
                                  (0, 0, r, colors[0]), (0, 0, r * .6, colors[1]),
                                  (0, 3, r * .52, "#17212e")]:
        cx, cy = x + dx, y + dy
        draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill)
    depth.ellipse((x - r, y - r, x + r, y + r), table_z - 32)
    bore = r * .52
    depth.ellipse((x - bore, y + 3 - bore, x + bore, y + 3 + bore), table_z)


def _tool(draw, depth, tool_z, x, y, pose, scale, colors):
    roll, pitch, yaw = pose.cartesian.rpy_deg
    angle = radians(yaw)
    c, s = cos(angle), sin(angle)
    gap = pose.gripper_pct * .76

    def point(u, v):
        return (x + scale * (u * c - v * s), y + scale * (v * c + u * s))

    def box(u0, v0, u1, v1, fill):
        points = [point(u0, v0), point(u1, v0), point(u1, v1), point(u0, v1)]
        if depth is None:
            draw.polygon(points, 2 if v1 == 195 else 3)
            return
        draw.polygon(points, fill)
        depth.polygon(points, tool_z if v0 < 36 else tool_z - 28)

    box(-30, 74, 30, 195, "#384556")
    box(-18, 75, 18, 195, "#202d3b")
    box(-92, 47, 92, 86, "#8997a4")
    box(-90, 51, 90, 82, "#405064")
    box(-81, 60, 81, 73, "#192536")
    for sign in (-1, 1):
        edge = sign * gap
        end = -32 + sign * roll * .12 + pitch * .25
        box(edge, end, edge + sign * 19, 69, colors[1])
        box(edge, end, edge + sign * 16, 63, colors[0])
        box(edge, end + 4, edge + sign * 6, 22, "#293949")
        box(edge, 36, edge + sign * 16, 42, colors[1])


@lru_cache(maxsize=9)
def render(camera, left, right, *, classes=False):
    image = Image.new("L", (W, H), 1) if classes else Image.new("RGB", (W, H), "#172331")
    draw = ImageDraw.Draw(image)
    wrist = camera != "top"
    current = left if camera == "left" else right
    tx, ty, tz = current.cartesian.position_mm
    zoom = 390 / (100 + tz) if wrist else 1
    # A simple layered optical depth model. Reuse the exact RGB outlines so
    # probes land on the same workpiece in each view.
    table_z = round(100 + tz) if wrist else 760
    plane = None if classes else Image.new("I;16", (W, H), table_z)
    depth = None if classes else ImageDraw.Draw(plane)

    def project(x, y):
        if wrist:
            return W / 2 - (y - ty) * zoom, H * .57 - (x - tx) * zoom
        return W / 2 - y, H / 2 - (x - 270) * .85

    for i in (() if classes else range(-1200, 1201, 50)):
        gx, gy = project(i, i)
        color = "#324459" if i % 200 == 0 else "#253549"
        draw.line((gx, 0, gx, H), color)
        draw.line((0, gy, W, gy), color)
    for sign, colors in zip((1, -1), STYLES):
        x, y = project(317, sign * 155)
        _workpiece(draw, depth, table_z, x, y, zoom, colors)
    if wrist:
        _tool(draw, depth, 100, W / 2, H * .57, current, 1.85, STYLES[0 if camera == "left" else 1])
    else:
        for i, position in enumerate((left, right)):
            x, y, z = position.cartesian.position_mm
            u, v = project(x, y)
            base = 70 if i == 0 else W - 70
            connection = [(base, H + 45), (base, v + 155), (u, v + 155), (u, v + 87)]
            if classes:
                draw.line(connection, 2, width=52, joint="curve")
            else:
                depth.line(connection, table_z - 90, width=52, joint="curve")
                for line_width, fill in [(62, "#111b27"), (52, "#617186"), (36, "#39495d")]:
                    draw.line(connection, fill, width=line_width, joint="curve")
            _tool(draw, depth, table_z - round(z), u, v, position, .8 + z / 550, STYLES[i])
    if classes:
        import numpy as np

        return np.asarray(image)
    buffer = BytesIO()
    image.save(buffer, "JPEG", quality=88)
    return buffer.getvalue(), plane
