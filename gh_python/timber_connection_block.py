# -*- coding: utf-8 -*-
"""Rhino/Grasshopper Script Mode (Python 3 or GhPython), XY detail.

Inputs (Item Access, No Type Hint): angle_1, angle_2, h_1, h_2, end_1,
end_2, n, m. Use List Access (No Type Hint) for min_dist_1, min_dist_2,
choice_dist_1 and choice_dist_2, each from a separate Panel. Choice inputs
are optional and accept up to three exact distances per beam (e.g. a1 40).
Invalid choices fall back to automatic spacing with a warning; util describes
the displayed grid. At 0°/0°, at least one end must be left/right; n is
longitudinal, m is transverse, and opposite ends bound a centered lap.
The total lap length is dimensioned above the beams.
The update input is ignored.
Optional Item inputs (No Type Hint):
design (JSON text from drawing_design_block.py; local inputs take precedence),
border_enabled (Boolean Toggle for baked frame; legacy input border also accepted),
show (Boolean Toggle; False hides this block's drawing, True restores it),
diameter (fastener circle diameter in mm),
width, height (total timber crop in mm, centered at the connection; default 1000 each),
offset_x, offset_y (crop center relative to connection, mm),
glob_offset_x, glob_offset_y (world translation of both views, mm),
t_1, t_2, count_1, count_2, top, gap, length, side (lower plan view),
Plan bands use their own beam's X extent; beams cut at the bottom continue
in projection toward the side frame. Only upper cuts are hatched.
Plan dimensions turn inward near the frame. Plan fasteners are diameter-wide
rectangles, filled with cfill_c when baked.
All Settings inputs are also optional local inputs. dimension_size and header_size
are 0–10 sliders (twice the value in mm); blank headers or header_size=0 hide them.
dimdist_1 (mm from dimension line to center of low overflow labels),
dimdist_2 (mm from dimension line to center of high overflow labels;
choose enough separation from the low level for the text height),
dimdist_3 (mm between detail and overall dimension lines).
At right angles, only the offset crosswise chains and overall dimensions are drawn.
Rhino colors, print weights, solid fills and linetypes are applied with bake=True.
Outputs: geo (drawing curves without frame), border (one closed export frame),
util (minimum / actual spacing per beam),
out (standard Grasshopper script output for warnings and errors),
timber, fasteners, dashed_curves, dimensions,
labels (text outlines), notes (messages), baked (Rhino object IDs).
Use either geo or the individual geometry outputs downstream, not both.

All lengths are input in mm, even when the Rhino model uses other units.
This is a schematic detail; it checks the entered spacings, not capacity,
code compliance or fastener diameter. Bake only synchronizes valid drawings.
"""

import hashlib
import json
import math
import re

import Rhino
import Rhino.Geometry as rg
from Grasshopper.Kernel import GH_RuntimeMessageLevel
from System import Guid
from System.Drawing import Color

EPS = 1e-7
ROOT = "GH_TimberConnection"
OWNER = "gh.timber.owner"
STAMP = "gh.timber.signature"
LAYERS = {
    "timber": ("01_Holz", (55, 39, 28), 0.35),
    "fasteners": ("02_Verbindungsmittel", (25, 25, 25), 0.30),
    "dashed": ("03_Raster", (105, 91, 76), 0.13),
    "dimensions": ("04_Massketten", (30, 30, 30), 0.18),
    "labels": ("05_Masstext", (30, 30, 30), 0.18),
    "warning": ("06_Warnung", (185, 40, 30), 0.25),
    "infill": ("07_Holzfuellung", (220, 197, 170), 0.0),
    "cfill": ("08_Verbindungsmittelfuellung", (25, 25, 25), 0.0),
    "hatch": ("10_Schnittschraffur", (30,30,30), 0.18),
    "plan_fasteners": ("11_Draufsicht_Verbindungsmittel", (25,25,25), 0.30),
    "headers": ("12_Ueberschriften", (30, 30, 30), 0.18),
    "border": ("09_Ausschnittrahmen", (55, 39, 28), 0.35),
}


def unwrap(value):
    return getattr(value, "Value", value)


def number(value, name):
    try:
        result = float(str(unwrap(value)).strip().replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError("{}: Zahl erwartet.".format(name))
    if math.isnan(result) or math.isinf(result):
        raise ValueError("{}: endliche Zahl erwartet.".format(name))
    return result


def end_mode(value, name):
    mode = str(unwrap(value)).strip().lower()
    if mode not in ("left", "right", "through"):
        raise ValueError('{}: "left", "right" oder "through" erwartet.'.format(name))
    return mode


def distances(value, name, optional=False):
    value = unwrap(value)
    if isinstance(value, (list, tuple)) or hasattr(value, "GetEnumerator"):
        value = "\n".join(str(unwrap(item)) for item in value if unwrap(item) is not None)
    rows = [] if value is None else str(value).strip().splitlines()
    result = {}
    for row in rows:
        if not row.strip():
            continue
        match = re.match(r"^\s*a_?([1-4])\s*[:=]?\s*(\S+)\s*$", row, re.I)
        if not match:
            raise ValueError("{}: eine Angabe je Zeile, z. B. a1 40.".format(name))
        key = int(match.group(1))
        if key in result:
            raise ValueError("{}: a{} ist doppelt.".format(name, key))
        result[key] = number(match.group(2), "{}.a{}".format(name, key))
    if optional:
        if len(result) > 3 or any(value <= 0 for value in result.values()):
            raise ValueError(name + ": maximal drei positive Wunschabstaende angeben.")
        return result
    if len(result) != 4 or min(result.values()) <= 0:
        raise ValueError("{}: a1 bis a4 jeweils einmal und > 0 angeben.".format(name))
    return tuple(result[i] for i in range(1, 5))


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def perp(v):
    return -v[1], v[0]


def shift(p, v, amount):
    return p[0] + v[0] * amount, p[1] + v[1] * amount


def sub(a, b):
    return a[0] - b[0], a[1] - b[1]


def unit_vector(v):
    length = math.hypot(*v)
    return v[0] / length, v[1] / length


def cut_side(mode, slope):
    if mode == "through":
        return 0
    return 1 if (mode == "left") == (slope > 0) else -1


def axis_grid(width, count, own, other, sine, cut):
    """Offsets along the own normal; other axial distances project by sin(theta)."""
    a4 = own[3]
    cut_margin = other[2] * sine
    low = max(a4, cut_margin) if cut == -1 else a4
    high = max(a4, cut_margin) if cut == 1 else a4
    step = max(own[1], other[0] * sine)
    required = low + high + (count - 1) * step
    factor = min(1.0, width / required)
    start, stop = -width / 2 + low * factor, width / 2 - high * factor
    if count == 1:
        # Prefer the center, unless an asymmetric end constraint excludes it.
        values = [max(start, min(stop, 0.0))]
    else:
        values = [start + (stop - start) * i / (count - 1) for i in range(count)]
    return values, required


class ChoiceError(ValueError):
    pass


def chosen_grid(width, count, own, other, sine, cut, own_choice, other_choice, name):
    if not (2 in own_choice or 4 in own_choice or 1 in other_choice or 3 in other_choice):
        return axis_grid(width, count, own, other, sine, cut)
    pitch = own_choice.get(2)
    if 1 in other_choice:
        pitch = other_choice[1] * sine
    side = own_choice.get(4)
    end = other_choice.get(3)
    side_min = own[3] if side is None else side
    end_min = other[2] * sine if cut else 0
    step_min = max(own[1], other[0] * sine)
    margins = [side_min, side_min]
    fixed = [side is not None, side is not None]
    if cut:
        i = 0 if cut < 0 else 1
        margins[i] = max(side_min, end_min) if end is None else end * sine
        fixed[i] = end is not None
    if (pitch is not None and (count == 1 or pitch + EPS < step_min)
            or min(margins) + EPS < side_min):
        raise ChoiceError(name + ": Wunschabstand nicht anwendbar oder unter einem gekoppelten Mindestabstand.")
    step = step_min if pitch is None else pitch
    required = sum(margins) + (count - 1) * step
    spare = width - required
    free = [i for i in (0, 1) if not fixed[i]]
    if spare < -EPS or (spare > EPS and not free and (pitch is not None or count == 1)):
        raise ChoiceError(name + ": exakte Wunschabstaende passen nicht zur Balkenhoehe.")
    if pitch is None and count > 1:
        step += spare / (count - 1)
    elif free:
        for i in free:
            margins[i] += spare / len(free)
    start = -width / 2 + margins[0]
    return [start + i * step for i in range(count)], required


def spacing_utilization(ts, ss, widths, cuts, sine, minimums):
    def measured(across, along, width, other_width, cut):
        sides = (width / 2 + across[0], width / 2 - across[-1])
        ends = (other_width / 2 + along[0], other_width / 2 - along[-1])
        return ((along[1] - along[0]) / sine if len(along) > 1 else None,
                across[1] - across[0] if len(across) > 1 else None,
                ends[0 if cut < 0 else 1] / sine if cut else None, min(sides))

    h1, h2 = widths
    actual = (measured(ts, ss, h1, h2, cuts[0]), measured(ss, ts, h2, h1, cuts[1]))
    return format_utilization(minimums, actual)


def format_utilization(minimums, actual):
    lines = []
    for beam, (limits, values) in enumerate(zip(minimums, actual), 1):
        lines.append("Holz {}".format(beam))
        for k, (limit, value) in enumerate(zip(limits, values), 1):
            ratio = ("{:.2f}".format(limit / value).replace(".", ",")
                     if value is not None and value > 0 else "n. a.")
            lines.append("a{}: {}".format(k, ratio))
    return "\n".join(lines)


def validate_choices(choices, minimums, modes, horizontal=False):
    for i, j in (((1, 1), (2, 2)) if horizontal else ((1, 2), (2, 1))):
        if i in choices[0] and j in choices[1]:
            raise ValueError("Konflikt: Holz 1 a{} und Holz 2 a{} bestimmen denselben Rasterabstand."
                             .format(i, j))
    for beam, (choice, limits, mode) in enumerate(zip(choices, minimums, modes), 1):
        if 3 in choice and mode == "through":
            raise ValueError("Holz {}: a3 ist ohne Hirnholzende nicht anwendbar.".format(beam))
        for k, value in sorted(choice.items()):
            if value + EPS < limits[k - 1]:
                raise ValueError("Holz {} a{}: Wunschabstand unterschreitet Mindestabstand.".format(beam, k))


def frame(angle):
    angle = math.radians(angle)
    u = math.cos(angle), math.sin(angle)
    return u, perp(u)


def crossing(v1, v2):
    det = v1[0] * v2[1] - v1[1] * v2[0]

    def at(t1, t2):
        return ((t1 * v2[1] - t2 * v1[1]) / det,
                (v1[0] * t2 - v2[0] * t1) / det)

    return at


def clip_halfplane(points, normal, limit):
    result = []
    for a, b in zip(points, points[1:] + points[:1]):
        da, db = dot(a, normal) - limit, dot(b, normal) - limit
        if da <= 0:
            result.append(a)
        if (da < 0 < db) or (db < 0 < da):
            result.append(shift(a, sub(b, a), da / (da - db)))
    return result


def beam_outline(rectangle, u, v, half_height, mode, other_v, other_half, slope, cross):
    points = clip_halfplane(rectangle, v, half_height)
    points = clip_halfplane(points, shift((0, 0), v, -1), half_height)
    if mode == "through":
        return points
    direction = 1 if mode == "left" else -1
    if cross:
        normal = shift((0, 0), other_v, direction if slope > 0 else -direction)
        return clip_halfplane(points, normal, other_half)
    return clip_halfplane(points, shift((0, 0), u, direction), 0)


def mm(value, show_unit=True):
    text = ("< 0,1" if 0 < value < 0.1 else
            "{:.1f}".format(value).rstrip("0").rstrip(".").replace(".", ","))
    return text + (" mm" if show_unit else "")


class Detail(object):
    def __init__(self, scale, size, textsize, offset=(0.0, 0.0)):
        self.scale = scale
        self.offset = offset
        self.show_unit = True
        self.symbol_size = max(3.0, min(10.0, size * 0.042))
        self.text_height = self.symbol_size if textsize is None else max(0.1, textsize * 2)
        self.show_text = textsize != 0
        self.fills = {key: [] for key in ("infill", "cfill")}
        self.curves = {key: [] for key in LAYERS}
        self.texts = {key: [] for key in ("labels", "warning", "headers")}
        self.label_boxes = []
        self.check_crop = True
        self.crop_center = (0.0, 0.0)
        self.crop_half = (500.0, 500.0)
        self.crop_warning = None

    def outside_crop(self, p, radius=0.0):
        return any(abs(coord - center) + radius > half + EPS
                   for coord, center, half in zip(p, self.crop_center, self.crop_half))

    def warn_crop(self):
        self.crop_warning = "Ausschnitt zu klein fuer das gesamte Raster oder die Bemassung; nur die Balken wurden zugeschnitten."

    def point(self, p):
        return rg.Point3d((p[0] + self.offset[0]) * self.scale,
                          (p[1] + self.offset[1]) * self.scale, 0)

    def line(self, key, a, b):
        if math.hypot(*sub(b, a)) > EPS:
            self.curves[key].append(rg.LineCurve(self.point(a), self.point(b)))
            if (self.check_crop and key in ("dashed", "dimensions")
                    and (self.outside_crop(a) or self.outside_crop(b))):
                self.warn_crop()

    def polygon(self, points):
        for a, b in zip(points, points[1:] + points[:1]):
            self.line("timber", a, b)
        boundary = rg.PolylineCurve([self.point(p) for p in points + points[:1]])
        self.fills["infill"].append(boundary)

    def dash(self, a, b):
        self.line("dashed", a, b)

    def mark(self, p, radius):
        if self.outside_crop(p, radius):
            self.warn_crop()
        circle = rg.Circle(self.point(p), radius * self.scale).ToNurbsCurve()
        self.curves["fasteners"].append(circle)
        self.fills["cfill"].append(circle)

    def text(self, key, p, axis, label, size=None, justification=None):
        if axis[0] < -EPS or (abs(axis[0]) <= EPS and axis[1] < 0):
            axis = -axis[0], -axis[1]
        y = perp(axis)
        entity = rg.TextEntity()
        entity.Plane = rg.Plane(self.point(p), rg.Vector3d(axis[0], axis[1], 0),
                                rg.Vector3d(y[0], y[1], 0))
        entity.TextHeight = (self.text_height if size is None else size) * self.scale
        entity.Justification = rg.TextJustification.MiddleCenter if justification is None else justification
        entity.PlainText = label
        self.texts[key].append(entity)
        outlines = entity.Explode()
        if outlines:
            self.curves[key].extend(outlines)

    def header(self, left, top, label, size):
        if label and size > 0:
            inset = 1.25 * size
            self.text("headers", (left + inset, top - inset), (1, 0), label,
                      size, rg.TextJustification.TopLeft)

    def chain(self, points, outward, offset, wide_dist=None, collision_dist=None):
        pts = [points[0]]
        for p in points[1:]:
            if math.hypot(*sub(pts[-1], p)) > EPS:
                pts.append(p)
        if len(pts) < 2:
            return
        height = self.text_height if self.show_text else self.symbol_size
        axis = unit_vector(sub(pts[-1], pts[0]))
        tick = unit_vector(shift(axis, outward, 1))
        marks = [shift(p, outward, offset) for p in pts]
        self.line("dimensions", marks[0], marks[-1])
        for p, mark in zip(pts, marks):
            self.line("dimensions", p,
                      shift(mark, outward, height * 0.4))
            self.line("dimensions", shift(mark, tick, -height * 0.35),
                      shift(mark, tick, height * 0.35))
        if not self.show_text:
            return
        normal_dist = 1.05 * height
        low_dist = normal_dist if wide_dist is None else wide_dist
        high_dist = low_dist + 1.6 * height if collision_dist is None else collision_dist
        half_h = 0.7 * height
        entries = []
        for a, b in zip(marks, marks[1:]):
            length = math.hypot(*sub(b, a))
            label = mm(length, self.show_unit)
            mid = shift(a, axis, length / 2)
            half_w = (0.37 * len(label) + 0.2) * height
            too_wide = length + EPS < 2 * half_w
            along = dot(sub(mid, marks[0]), axis)
            entries.append((along, mid, label, half_w, too_wide))

        # When only the end labels overflow, reserve the low level for the inner labels first.
        if (len(entries) > 2 and entries[0][-1] and entries[-1][-1]
                and not any(entry[-1] for entry in entries[1:-1])):
            entries = entries[1:-1] + [entries[0], entries[-1]]

        placed = []
        for along, mid, label, half_w, too_wide in entries:
            text_dist = low_dist if too_wide else normal_dist
            # Only labels on the lower level can force the next label up.
            # Counting raised labels here would turn a narrow chain into a row of high labels.
            raised = any(abs(along - x) + EPS < half_w + w and
                         abs(text_dist - y) + EPS < 2 * half_h for x, y, w in placed)
            if raised:
                text_dist = high_dist
            else:
                placed.append((along, text_dist, half_w))
            p = shift(mid, outward, text_dist)
            rx = abs(axis[0]) * half_w + abs(outward[0]) * half_h
            ry = abs(axis[1]) * half_w + abs(outward[1]) * half_h
            self.label_boxes.append((p[0] - rx, p[1] - ry, p[0] + rx, p[1] + ry))
            if (too_wide or text_dist != normal_dist) and text_dist > half_h:
                self.line("dimensions", mid, shift(p, outward, -half_h))
            self.text("labels", p, axis, label)


def horizontal_lap(detail, heights, modes, counts, minimums, choices, diameter, gap, dim_dists):
    if modes == ("through", "through"):
        raise ValueError("Bei 0 Grad muss mindestens ein Balken left oder right sein.")
    n, m = counts
    half = min(heights) / 2

    def shared_pitch(k, count):
        minimum = max(row[k - 1] for row in minimums)
        wanted = next((c[k] for c in choices if k in c), None)
        if wanted is not None and (count == 1 or wanted < minimum - EPS):
            raise ChoiceError("a{}: Wunschabstand nicht anwendbar oder unter dem gemeinsamen Mindestabstand.".format(k))
        return minimum if wanted is None else wanted, wanted is not None

    dx, _ = shared_pitch(1, n)
    dy, fixed_dy = shared_pitch(2, m)
    end_margins = {}
    for mode in ("right", "left"):
        members = [i for i in (0, 1) if modes[i] == mode]
        if not members:
            continue
        minimum = max(minimums[i][2] for i in members)
        wanted = [choices[i][3] for i in members if 3 in choices[i]]
        if wanted and (min(wanted) < minimum - EPS or max(wanted) - min(wanted) > EPS):
            raise ChoiceError("a3: unvereinbare Abstaende am gemeinsamen Hirnholzende.")
        end_margins[mode] = wanted[0] if wanted else minimum
    left_margin = end_margins.get("right", dx / 2)
    right_margin = end_margins.get("left", dx / 2)
    length = left_margin + (n - 1) * dx + right_margin
    lo = -length / 2 if len(end_margins) == 2 else (-length if "left" in end_margins else 0)
    hi = lo + length
    xs = [lo + left_margin + i * dx for i in range(n)]

    # Both cross sections are centered on the same axis. Translate edge constraints
    # from each timber to the edge of the narrower common strip.
    edge_min = max(row[3] - (h / 2 - half) for row, h in zip(minimums, heights))
    edges = [c[4] - (h / 2 - half) for c, h in zip(choices, heights) if 4 in c]
    edge = edges[0] if edges else edge_min
    required = 2 * edge + (m - 1) * dy
    notes = []
    if (edge < edge_min - EPS or (edges and max(edges) - min(edges) > EPS)
            or (edges and (fixed_dy or m == 1) and abs(required - 2 * half) > EPS)
            or ((edges or fixed_dy) and required - 2 * half > EPS)):
        raise ChoiceError("Querabstaende passen nicht zur gemeinsamen Balkenhoehe.")
    if required - 2 * half > EPS:
        notes.append("Gemeinsame Balkenhoehe fuer die Mindestabstaende zu klein.")
        edge *= 2 * half / required
    if m > 1 and not fixed_dy:
        dy = (2 * half - 2 * edge) / (m - 1)
    else:
        edge = (2 * half - (m - 1) * dy) / 2
    ys = [-half + edge + j * dy for j in range(m)]

    x_min, y_min = detail.crop_rectangle[0]
    x_max, y_max = detail.crop_rectangle[2]
    for h, mode in zip(heights, modes):
        a = max(x_min, lo) if mode == "right" else x_min
        b = min(x_max, hi) if mode == "left" else x_max
        bottom, top = max(y_min, -h / 2), min(y_max, h / 2)
        visible = b - a > EPS and top - bottom > EPS
        detail.plan_spans.append((a, b) if visible else None)
        detail.cut_sections.append((a, b) if visible and y_max < h / 2 - EPS else None)
        if visible:
            detail.polygon([(a, bottom), (b, bottom), (b, top), (a, top)])
    for x in xs:
        detail.dash((x, -half), (x, half))
    for y in ys:
        detail.dash((lo, y), (hi, y))
    radius = diameter / 2 if diameter is not None else min(detail.text_height * 0.29, dx * 0.3, dy * 0.3, edge * 0.75)
    detail.fastener_radius = radius
    if radius > EPS:
        detail.fastener_x = xs
        for x in xs:
            for y in ys:
                detail.mark((x, y), radius)
    wide, collision, overall = dim_dists
    side_x, direction = (lo, -1) if "left" not in end_margins else (hi, 1)
    detail.chain([(x, -half) for x in [lo] + xs + [hi]], (0, -1), gap, wide, collision)
    detail.chain([(lo, half), (hi, half)], (0, 1), gap, wide, collision)
    detail.chain([(side_x, y) for y in [-half] + ys + [half]], (direction, 0), gap, wide, collision)
    for i, h in enumerate(sorted(set(heights))):
        offset = gap + (i + 1) * (gap * 2.9 if overall is None else overall)
        detail.chain([(side_x, -h / 2), (side_x, h / 2)], (direction, 0), offset, wide, collision)
    detail.util = format_utilization(minimums, [
        (dx if n > 1 else None, dy if m > 1 else None, end_margins.get(mode), h / 2 + ys[0])
        for h, mode in zip(heights, modes)])
    if notes:
        detail.text("warning", (0, half + gap), (1, 0), "VORSCHAU - KEIN GUELTIGES RASTER")
    return detail, notes


def draw(angles, heights, modes, counts, minimums, scale, crop=(1000.0, 1000.0), textsize=None,
         dimdist_1=None, dimdist_2=None, dimdist_3=None, diameter=None, offset=(0.0, 0.0),
         choices=None, show_unit=True, crop_center=(0.0, 0.0)):
    (u1, v1), (u2, v2) = [frame(a) for a in angles]
    h1, h2 = heights
    w1, w2 = h1 / 2, h2 / 2
    n, m = counts
    detail = Detail(scale, min(heights), textsize, offset)
    x, y = detail.crop_half = (crop[0] / 2, crop[1] / 2)
    rectangle = [(a + crop_center[0], b + crop_center[1])
                 for a, b in [(-x, -y), (x, -y), (x, y), (-x, y)]]
    detail.crop_center = crop_center
    detail.crop_rectangle = rectangle
    detail.plan_spans = []
    detail.cut_sections = []
    detail.fastener_x = []
    detail.fastener_radius = 0.0
    detail.show_unit = show_unit
    gap = 2 * max(detail.text_height, detail.symbol_size * 0.5)
    notes = []
    detail.util = 'Keine Ausnutzung: kein eindeutiges Kreuzungsraster.'
    choices = ({}, {}) if choices is None else choices
    if angles[0] == angles[1] == 0:
        return horizontal_lap(detail, heights, modes, counts, minimums, choices, diameter,
                              gap, (dimdist_1, dimdist_2, dimdist_3))
    slope1, slope2 = dot(v2, u1), dot(v1, u2)
    sine = abs(slope1)
    perpendicular = abs(dot(u1, u2)) <= EPS
    if any(choices) and sine < 1e-4:
        raise ChoiceError('Wunschabstaende erfordern ein eindeutiges Kreuzungsraster.')
    outlines = []
    dims = []
    cross = crossing(v1, v2) if sine >= 1e-4 else None
    corners = [cross(t, s) for t in (-w1, w1) for s in (-w2, w2)] if cross else []
    for u, v, mode, w, other, other_v, slope in (
            (u1, v1, modes[0], w1, w2, v2, slope1),
            (u2, v2, modes[1], w2, w1, v1, slope2)):
        if cross is None:
            notes = ["(Fast) parallele Balken: kein eindeutiges Kreuzungsraster."]
        outline = beam_outline(rectangle, u, v, w, mode, other_v, other, slope, cross is not None)
        span = None
        if len(outline) >= 3:
            left, right = min(p[0] for p in outline), max(p[0] for p in outline)
            x_min, bottom = rectangle[0]
            x_max = rectangle[1][0]
            bottom_xs = [p[0] for p in outline if abs(p[1] - bottom) <= EPS]
            if (bottom_xs and max(bottom_xs) - min(bottom_xs) > EPS
                    and abs(u[0]) > EPS and abs(u[1]) > EPS):
                below = bottom - max(h1, h2)
                probe = [(x_min, below), (x_max, below), rectangle[1], rectangle[0]]
                beyond = beam_outline(probe, u, v, w, mode, other_v, other, slope, cross is not None)
                if any(p[1] < bottom - EPS for p in beyond):
                    if u[0] * u[1] < 0:
                        right = x_max
                    else:
                        left = x_min
            span = (left, right)
        detail.plan_spans.append(span)
        xs = [p[0] for p in outline if abs(p[1] - rectangle[2][1]) <= EPS]
        section = None
        if xs and max(xs) - min(xs) > EPS:
            above = rectangle[2][1] + max(h1, h2)
            probe = [rectangle[3], rectangle[2], (rectangle[2][0], above), (rectangle[3][0], above)]
            beyond = beam_outline(probe, u, v, w, mode, other_v, other, slope, cross is not None)
            if any(p[1] > rectangle[2][1] + EPS for p in beyond):
                section = (min(xs), max(xs))
        detail.cut_sections.append(section)
        if len(outline) >= 3:
            detail.polygon(outline)
        outlines.extend(outline)
        outward = shift((0, 0), u, -1 if mode == "left" else 1)
        # Project the outermost overlap corner, not the cropped end, onto the axis.
        station = max(dot(p, outward) for p in (corners or outline or [(0, 0)]))
        base = shift((0, 0), outward, station)
        dims.append((base, v, outward, w))

    if not notes:
        cross = crossing(v1, v2)
        d1, d2 = minimums
        cut1, cut2 = cut_side(modes[0], slope1), cut_side(modes[1], slope2)
        c1, c2 = choices
        ts, req1 = chosen_grid(h1, m, d1, d2, sine, cut2, c1, c2, "Quer zu Holz 1")
        ss, req2 = chosen_grid(h2, n, d2, d1, sine, cut1, c2, c1, "Quer zu Holz 2")
        if any(choices) and (req1 > h1 + EPS or req2 > h2 + EPS):
            raise ChoiceError("Das Raster mit Wunschabstaenden passt nicht in beide Balken.")
        detail.util = spacing_utilization(ts, ss, heights, (cut1, cut2), sine, minimums)
        for i, height, required in ((1, h1, req1), (2, h2, req2)):
            if required - height > EPS:
                notes.append("Balken {}: fuer alle Mindestabstaende sind {} Hoehe noetig (vorhanden: {})."
                             .format(i, mm(required), mm(height)))
        for offsets, (base, v, outward, _), endpoints in (
                (ts, dims[0], lambda t: (cross(t, -w2), cross(t, w2))),
                (ss, dims[1], lambda s: (cross(-w1, s), cross(w1, s)))):
            for t in offsets:
                start = min(endpoints(t), key=lambda p: dot(p, outward))
                detail.dash(start, shift(base, v, t))
        spacing = min([dot(v1, v1) * h1, h2] +
                      [b - a for row in (ts, ss) for a, b in zip(row, row[1:])])
        margin = min(ts[0] + w1, w1 - ts[-1], ss[0] + w2, w2 - ss[-1])
        radius = (min(detail.text_height * 0.29, spacing * 0.3, margin * 0.75)
                  if diameter is None else diameter / 2)
        detail.fastener_radius = radius
        for t in ts:
            for s in ss:
                if radius > EPS:
                    p = cross(t, s)
                    detail.mark(p, radius)
                    detail.fastener_x.append(p[0])
        if not perpendicular:
            # Place the edge chains opposite the crosswise chains.
            side1 = -1 if dot(v1, dims[1][2]) > 0 else 1
            side2 = -1 if dot(v2, dims[0][2]) > 0 else 1
            detail.chain([cross(side1 * w1, s) for s in [-w2] + ss + [w2]],
                         shift((0, 0), v1, side1), gap, dimdist_1, dimdist_2)
            detail.chain([cross(t, side2 * w2) for t in [-w1] + ts + [w1]],
                         shift((0, 0), v2, side2), gap, dimdist_1, dimdist_2)
        cuts = (ts, ss)
    else:
        cuts = ([], [])

    for (base, v, outward, w), offsets in zip(dims, cuts):
        points = [shift(base, v, t) for t in [-w] + offsets + [w]]
        detail_offset = gap if perpendicular and offsets else 0.0
        if offsets:
            detail.chain(points, outward, detail_offset, dimdist_1, dimdist_2)
        overall_gap = (dimdist_3 if offsets and dimdist_3 is not None
                       else gap * (2.9 if offsets else 1))
        overall_offset = detail_offset + overall_gap
        detail.chain([points[0], points[-1]], outward, overall_offset, dimdist_1, dimdist_2)
    if any(max(abs(x0 - crop_center[0]), abs(x1 - crop_center[0])) > x + EPS or max(abs(y0 - crop_center[1]), abs(y1 - crop_center[1])) > y + EPS
           for x0, y0, x1, y1 in detail.label_boxes):
        detail.warn_crop()
    if notes:
        left, right = min(p[0] for p in (outlines or rectangle)), max(p[0] for p in (outlines or rectangle))
        top = max([p[1] for p in (outlines or rectangle)] + [box[3] for box in detail.label_boxes])
        detail.text("warning", ((left + right) / 2, top + gap), (1, 0),
                    "VORSCHAU - KEIN GUELTIGES RASTER")
    return detail, notes


def layer_index(doc, path, name, parent_id=Guid.Empty, style=None):
    index = doc.Layers.FindByFullPath(path, -1)
    if index >= 0:
        return index
    layer = Rhino.DocObjects.Layer()
    layer.Name = name
    layer.ParentLayerId = parent_id
    if style:
        rgb, weight = style
        layer.Color = Color.FromArgb(*rgb)
        layer.PlotWeight = weight
    index = doc.Layers.Add(layer)
    if index < 0:
        raise RuntimeError("Rhino-Layer konnte nicht angelegt werden: " + path)
    return index


def dash_linetype(doc, scale):
    name = "GH_Timber_Dashed_{}mm".format(format(scale, ".12g"))
    existing = doc.Linetypes.FindName(name)
    if existing is not None and existing.Name == name:
        return existing.Index
    pattern = Rhino.DocObjects.Linetype()
    pattern.Name = name
    pattern.AppendSegment(3.0 * scale, True)
    pattern.AppendSegment(1.5 * scale, False)
    index = doc.Linetypes.Add(pattern)
    if index < 0:
        raise RuntimeError("Rhino-Linientyp konnte nicht angelegt werden.")
    return index


def solid_hatch_index(doc):
    table = doc.HatchPatterns
    solid = Rhino.DocObjects.HatchPatternFillType.Solid
    for name in ("Solid", "GH_Timber_Solid"):
        existing = table.FindName(name)
        if existing is not None and existing.Index >= 0 and existing.FillType == solid:
            return existing.Index
    pattern = Rhino.DocObjects.HatchPattern()
    pattern.Name = "GH_Timber_Solid"
    pattern.FillType = solid
    index = table.Add(pattern)
    if index < 0:
        raise RuntimeError("Rhino konnte kein Vollfuellungsmuster im Dokument anlegen.")
    return index


def owned_objects(doc, owner):
    settings = Rhino.DocObjects.ObjectEnumeratorSettings()
    settings.NormalObjects = True
    settings.HiddenObjects = True
    settings.LockedObjects = True
    return [obj for obj in doc.Objects.GetObjectList(settings)
            if obj.Attributes.GetUserString(OWNER) == owner]


def set_drawing_visibility(doc, owner, visible):
    change = doc.Objects.Show if visible else doc.Objects.Hide
    changed = failed = 0
    hidden = Rhino.DocObjects.ObjectMode.Hidden
    for obj in owned_objects(doc, owner):
        if (obj.Attributes.Mode == hidden) == visible:
            if change(obj.Id, True):
                changed += 1
            else:
                failed += 1
    if changed:
        doc.Views.Redraw()
    if failed:
        return "show: Sichtbarkeit konnte fuer {} Rhino-Objekt(e) nicht geaendert werden.".format(failed)
    return None


def sync(doc, detail, owner, signature, styles):
    payload = {key: detail.texts.get(key, curves) for key, curves in detail.curves.items()}
    payload.update((key, shapes) for key, shapes in detail.fills.items() if color_alpha(styles[key][1]) > 0)
    payload = {key: shapes for key, shapes in payload.items() if color_alpha(styles[key][1]) > 0}
    old = owned_objects(doc, owner)
    if (len(old) == sum(len(shapes) for shapes in payload.values()) and
            all(obj.Attributes.GetUserString(STAMP) == signature for obj in old)):
        return [obj.Id for obj in old]
    if any(obj.IsLocked or obj.IsReference or doc.Layers[obj.Attributes.LayerIndex].IsLocked
           for obj in old):
        raise RuntimeError("Vorhandene Rhino-Objekte oder deren Layer sind gesperrt.")
    record = doc.BeginUndoRecord("Holzverbindung aktualisieren")
    ids = []
    removed = []
    try:
        parent = doc.Layers[layer_index(doc, ROOT, ROOT)]
        solid_index = solid_hatch_index(doc) if any(payload.get(key) for key in detail.fills) else None
        for key, shapes in payload.items():
            if not shapes:
                continue
            name, rgb, weight = styles[key]
            index = layer_index(doc, ROOT + "::" + name, name, parent.Id, (rgb[:3], weight))
            attr = Rhino.DocObjects.ObjectAttributes()
            attr.LayerIndex = index
            attr.ColorSource = Rhino.DocObjects.ObjectColorSource.ColorFromObject
            attr.ObjectColor = Color.FromArgb(color_alpha(rgb), *rgb[:3])
            attr.PlotColorSource = Rhino.DocObjects.ObjectPlotColorSource.PlotColorFromObject
            attr.PlotColor = attr.ObjectColor
            attr.DisplayOrder = {"infill": -2, "dashed": -1, "cfill": 1,
                                 "fasteners": 2, "plan_fasteners": 2, "hatch": 1, "dimensions": 3, "labels": 4, "headers": 4}.get(key, 0)
            if key == "dashed":
                attr.LinetypeSource = Rhino.DocObjects.ObjectLinetypeSource.LinetypeFromObject
                attr.LinetypeIndex = dash_linetype(doc, detail.scale)
            attr.PlotWeightSource = Rhino.DocObjects.ObjectPlotWeightSource.PlotWeightFromObject
            attr.PlotWeight = weight
            attr.SetUserString(OWNER, owner)
            attr.SetUserString(STAMP, signature)
            for shape in shapes:
                if key in detail.fills:
                    hatches = rg.Hatch.Create(shape, solid_index, 0.0, 1.0, doc.ModelAbsoluteTolerance)
                    if not hatches or len(hatches) != 1 or not hatches[0].IsValid:
                        raise RuntimeError("Rhino konnte keine Vollfuellung erstellen: " + name)
                    hatch = hatches[0]
                    hatch.PatternIndex = solid_index
                    obj_id = doc.Objects.AddHatch(hatch, attr)
                elif key in detail.texts:
                    obj_id = doc.Objects.AddText(shape, attr)
                else:
                    obj_id = doc.Objects.AddCurve(shape, attr)
                if obj_id == Guid.Empty:
                    raise RuntimeError("Rhino konnte die Geometrie nicht backen: " + name)
                ids.append(obj_id)
        for obj in old:
            if not doc.Objects.Delete(obj, True):
                raise RuntimeError("Alte Rhino-Geometrie konnte nicht ersetzt werden.")
            removed.append(obj.RuntimeSerialNumber)
    except Exception:
        for serial in removed:
            doc.Objects.Undelete(serial)
        for obj_id in ids:
            doc.Objects.Delete(obj_id, True)
        raise
    finally:
        if record:
            doc.EndUndoRecord(record)
        doc.Views.Redraw()
    return ids


def rgb_value(value, name):
    channels = ("R", "G", "B")
    if not all(hasattr(value, channel) for channel in channels):
        raise ValueError(name + ": Colour Swatch erwartet.")
    return tuple(int(getattr(value, channel)) for channel in channels) + (int(getattr(value, "A", 255)),)


def toggle_value(value, name, default):
    value = unwrap(value)
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in ("true", "1"):
        return True
    if text in ("false", "0"):
        return False
    raise ValueError(name + ": Boolean Toggle (True/False) erwartet.")


def apply_design(inputs):
    raw = unwrap(inputs.get("design"))
    try:
        settings = {} if raw is None else json.loads(str(raw))
    except ValueError:
        raise ValueError("design: JSON-Text aus dem Settings-Block erwartet.")
    if not isinstance(settings, dict):
        raise ValueError("design: JSON-Objekt erwartet.")
    merged = dict(inputs)
    aliases = {"print_display": "printdisplay", "text_size": "textsize", "dimension_size": "textsize"}
    for new in ("print_display", "text_size", "dimension_size"):
        old = aliases[new]
        if unwrap(inputs.get(new)) is not None:
            merged[old] = inputs[new]
    for name in ("bake", "unit", "fill", "print_display", "dimension_size", "text_size",
                 "header_size", "upper_header", "lower_header", "outline_c",
                 "dashed_c", "connection_c", "dimension_c", "infill_c", "cfill_c",
                 "outline_w", "dashed_w", "connection_w", "dimension_w", "hatch_c", "hatchdist", "border", "show", "dimdist_1", "dimdist_2", "dimdist_3"):
        if name not in settings:
            continue
        local_name = aliases.get(name, name)
        if unwrap(merged.get(local_name)) is not None:
            continue
        value = settings[name]
        if name.endswith("_c"):
            if not isinstance(value, list) or len(value) not in (3, 4) or any(
                    type(channel) is not int or not 0 <= channel <= 255 for channel in value):
                raise ValueError("design.{}: RGB(A)-Liste mit Ganzzahlen von 0 bis 255 erwartet.".format(name))
            value = Color.FromArgb(value[3], *value[:3]) if len(value) == 4 else Color.FromArgb(*value)
        elif name in ("bake", "unit", "fill", "print_display", "border", "show") and type(value) is not bool:
            raise ValueError("design.{}: Boolean erwartet.".format(name))
        merged[local_name] = value
    return merged


def slider(value, name, upper):
    val = number(value, name)
    if not 0 <= val <= upper:
        raise ValueError("{}: Wert zwischen 0 und {} erwartet.".format(name, upper))
    return val


def color_alpha(rgb):
    return rgb[3] if len(rgb) == 4 else 255


def drawing_styles(inputs):
    styles = dict(LAYERS)
    for port, key in (("outline", "timber"), ("dashed", "dashed"),
                      ("connection", "fasteners"), ("dimension", "dimensions")):
        layer, rgb, weight = styles[key]
        color_port, width_port = port + "_c", port + "_w"
        color = unwrap(inputs.get(color_port))
        width = unwrap(inputs.get(width_port))
        if color is not None:
            rgb = rgb_value(color, color_port)
        if width is not None:
            weight = slider(width, width_port, 20) / 10
        styles[key] = layer, rgb, weight
    for key in ("labels", "headers"):
        styles[key] = (styles[key][0],) + styles["dimensions"][1:]
    styles["border"] = (styles["border"][0],) + styles["timber"][1:]
    for key in ("infill", "cfill", "hatch"):
        port = key + "_c"
        value = unwrap(inputs.get(port))
        if value is not None:
            styles[key] = styles[key][0], rgb_value(value, port), styles[key][2]
    styles["plan_fasteners"] = (styles["plan_fasteners"][0],) + styles["fasteners"][1:]
    return styles


def apply_printdisplay(doc, value):
    value = unwrap(value)
    if value is None:
        return None
    state = str(value).strip().lower()
    if state not in ("true", "false"):
        return "printdisplay: Boolean Toggle (True/False) erwartet."
    if doc is None:
        return "Kein aktives Rhino-Dokument fuer PrintDisplay."
    options = " _Scope=_Document" if state == "true" else ""
    mode = "_On" if state == "true" else "_Off"
    command = "_PrintDisplay{} _Viewport=_Model _State={} _Enter".format(options, mode)
    if not Rhino.RhinoApp.RunScript(command, False):
        return "Rhino konnte PrintDisplay nicht umschalten."
    return None


def plan_settings(inputs):
    if all(unwrap(inputs.get(key)) is None for key in ("t_1", "t_2")):
        return None

    def read(key, default=None):
        value = unwrap(inputs.get(key))
        if value is None and default is not None:
            return default
        return number(value, key)

    thickness = tuple(read(key) for key in ("t_1", "t_2"))
    counts = tuple(read(key, 1) for key in ("count_1", "count_2"))
    top = read("top", 1)
    if top not in (1, 2) or any(c < 1 or c > 50 or int(c) != c for c in counts):
        raise ValueError("top: 1 oder 2; count_1 und count_2: ganze Zahlen von 1 bis 50.")
    order = tuple((int(top) - 1 + i) % 2 for i in range(int(sum(counts))))
    if tuple(order.count(i) for i in (0, 1)) != counts:
        raise ValueError("count_1, count_2 und top ergeben keine abwechselnde Balkenfolge.")
    gap, length, pitch = read("gap", 0), read("length"), read("hatchdist", 10)
    side = unwrap(inputs.get("side"))
    side = "both" if side is None else str(side).strip().lower()
    if min(thickness + (length, pitch)) <= EPS or gap < 0 or side not in ("top", "bottom", "both"):
        raise ValueError("Draufsicht: t_1, t_2, length und hatchdist > 0, gap >= 0, side: top, bottom oder both.")
    return thickness, order, gap, length, side, pitch


def add_border(detail, points):
    detail.curves["border"].append(rg.PolylineCurve([detail.point(p) for p in points + points[:1]]))


def hatch_section(detail, left, right, bottom, top, pitch):
    # x + y = k, measured from the lower-left corner. Convert perpendicular pitch to k spacing.
    width, height = right - left, top - bottom
    step = pitch * math.sqrt(2)
    if (width + height) / step > 5000:
        raise ValueError("hatchdist ist fuer den Schnittbereich zu klein (max. 5000 Linien je Band).")
    for i in range(int(math.ceil((width + height) / step))):
        k = (i + 0.5) * step
        lo, hi = max(0, k - height), min(width, k)
        if hi - lo > EPS:
            detail.line("hatch", (left + lo, bottom + k - lo), (left + hi, bottom + k - hi))


def draw_plan(detail, plan, draw_border, dim_dists, header="", header_height=0):
    thickness, order, gap, length, side, pitch = plan
    x_min, window_bottom = detail.crop_rectangle[0]
    x_max = detail.crop_rectangle[2][0]
    spans = detail.plan_spans
    if not any(span and span[1] - span[0] > EPS for span in spans):
        return
    padding = 4 * max(detail.symbol_size, detail.text_height)
    depth = sum(thickness[beam] for beam in order) + gap * (len(order) - 1)
    extra = max(0, length - depth) if side in ("bottom", "both") else 0
    top = min([window_bottom] + [box[1] for box in detail.label_boxes]) - padding - extra
    if header and header_height > 0:
        detail.header(x_min, window_bottom, header, header_height)
        lines = len(header.splitlines())
        top -= (1.25 + 1.6 * lines) * header_height
    y = top
    wide, collision, _ = dim_dists
    # Match the offset of the upper longitudinal edge chains.
    chain_offset = 2 * max(detail.text_height, detail.symbol_size * 0.5)
    # Plan geometry is outside the upper crop by design; only the top view checks it.
    detail.check_crop = False
    label_start = len(detail.label_boxes)
    label_height = detail.text_height if detail.show_text else detail.symbol_size
    label_clearance = (max(1.05 * label_height, wide or 0) + 0.7 * label_height
                       if detail.show_text else 0.4 * label_height)

    def plan_chain(ref, a, b, direction):
        if draw_border:
            room = ref - x_min if direction < 0 else x_max - ref
            if room < chain_offset + label_clearance:
                direction = -direction
        detail.chain([(ref, a), (ref, b)], (direction, 0), chain_offset, wide, collision)

    for beam in order:
        bottom = y - thickness[beam]
        span = spans[beam]
        if span and span[1] - span[0] > EPS:
            left, right = span
            detail.polygon([(left, bottom), (right, bottom), (right, y), (left, y)])
            section = detail.cut_sections[beam]
            if section is not None:
                for x in section:
                    if left + EPS < x < right - EPS:
                        detail.line("hatch", (x, bottom), (x, y))
                hatch_section(detail, section[0], section[1], bottom, y, pitch)
            plan_chain(left, bottom, y, -1)
        y = bottom - gap
    bottom = y + gap
    projections = []
    for x in sorted(detail.fastener_x):
        if not projections or x - projections[-1] > EPS:
            projections.append(x)
    low = bottom
    for start, end in ((top, top - length), (bottom, bottom + length)):
        if not projections or (start == top and side == "bottom") or (start == bottom and side == "top"):
            continue
        low = min(low, end)
        radius = detail.fastener_radius
        for x in projections:
            corners = [(x - radius, start), (x + radius, start),
                       (x + radius, end), (x - radius, end)]
            rectangle = rg.PolylineCurve([detail.point(p) for p in corners + corners[:1]])
            detail.curves["plan_fasteners"].append(rectangle)
            detail.fills["cfill"].append(rectangle)
        ref = projections[-1] + radius
        plan_chain(ref, start, end, 1)
    boxes = detail.label_boxes[label_start:]
    low = min([low] + [box[1] for box in boxes]) - padding
    detail.export_bottom = low
    if draw_border:
        # The upper frame already provides the shared horizontal edge.
        corners = [(x_min, window_bottom), (x_min, low), (x_max, low), (x_max, window_bottom)]
        detail.curves["border"].append(rg.PolylineCurve([detail.point(p) for p in corners]))


def run(inputs, component):
    doc = Rhino.RhinoDoc.ActiveDoc
    inputs = apply_design(inputs)
    show_input = unwrap(inputs.get("show"))
    visibility_note = None
    if show_input is not None:
        state = str(show_input).strip().lower()
        if state not in ("true", "false"):
            raise ValueError("show: Boolean Toggle (True/False) erwartet.")
        visible = state == "true"
        if doc is not None:
            visibility_note = set_drawing_visibility(doc, str(component.InstanceGuid), visible)
        if not visible:
            return {key: [] for key in LAYERS}, ([visibility_note] if visibility_note else []), [], ""

    draw_border = toggle_value(inputs.get("border_enabled"), "border_enabled",
                               None)
    if draw_border is None:
        draw_border = toggle_value(inputs.get("border"), "border", False)
    required = ("angle_1", "angle_2", "h_1", "h_2", "end_1", "end_2", "n", "m", "min_dist_1", "min_dist_2")
    missing = [name for name in required if inputs.get(name) is None]
    if missing:
        raise ValueError("Fehlende Eingaben: " + ", ".join(missing))
    angles = tuple(number(inputs[k], k) for k in ("angle_1", "angle_2"))
    heights = tuple(number(inputs[k], k) for k in ("h_1", "h_2"))
    modes = tuple(end_mode(inputs[k], k) for k in ("end_1", "end_2"))
    counts = tuple(number(inputs[k], k) for k in ("n", "m"))
    minimums = tuple(distances(inputs[k], k) for k in ("min_dist_1", "min_dist_2"))
    choice_warning = None
    try:
        choices = tuple(distances(inputs.get(k), k, optional=True)
                        for k in ('choice_dist_1', 'choice_dist_2'))
        validate_choices(choices, minimums, modes, horizontal=angles == (0, 0))
    except ValueError as exc:
        choices = ({}, {})
        choice_warning = str(exc)
    if any(abs(x) > 90 for x in angles):
        raise ValueError("angle_1 und angle_2 muessen zwischen -90 und 90 Grad liegen.")
    if min(heights) <= EPS:
        raise ValueError("h_1 und h_2 muessen positiv sein.")
    if (any(x < 1 or x != int(x) for x in counts) or
            sum(counts) > 120 or counts[0] * counts[1] > 2500):
        raise ValueError("n und m: positive ganze Zahlen, n+m <= 120 und n*m <= 2500.")
    counts = tuple(int(x) for x in counts)
    unit_system = doc.ModelUnitSystem if doc is not None else Rhino.UnitSystem.Millimeters
    # UnitScale also returns 1.0 for unitless documents, without an enum lookup.
    scale = Rhino.RhinoMath.UnitScale(Rhino.UnitSystem.Millimeters, unit_system)
    styles = drawing_styles(inputs)
    plan = plan_settings(inputs)
    wood_fill = toggle_value(inputs.get("fill"), "fill", True)
    crop = tuple(1000.0 if unwrap(inputs.get(key)) is None else number(inputs[key], key)
                 for key in ("width", "height"))
    if min(crop) <= 2 * EPS:
        raise ValueError("width und height: positive Abmessungen in mm erwartet.")
    textsize = None if inputs.get("textsize") is None else slider(inputs["textsize"], "dimension_size", 10)
    dim_dists = tuple(None if inputs.get(key) is None else number(inputs[key], key)
                      for key in ("dimdist_1", "dimdist_2", "dimdist_3"))
    if any(value is not None and value < 0 for value in dim_dists):
        raise ValueError("dimdist_1, dimdist_2 und dimdist_3 muessen >= 0 mm sein.")
    diameter = None if inputs.get("diameter") is None else number(inputs["diameter"], "diameter")
    if diameter is not None and diameter <= 2 * EPS:
        raise ValueError("diameter: positiver Durchmesser in mm erwartet.")
    offset = tuple(0.0 if unwrap(inputs.get(key)) is None else number(inputs[key], key)
                   for key in ("glob_offset_x", "glob_offset_y"))
    crop_center = tuple(0.0 if unwrap(inputs.get(key)) is None else number(inputs[key], key)
                        for key in ("offset_x", "offset_y"))
    unit_input = unwrap(inputs.get("unit"))
    unit_state = "true" if unit_input is None else str(unit_input).strip().lower()
    if unit_state not in ("true", "false"):
        raise ValueError("unit: Boolean Toggle (True/False) erwartet.")
    show_unit = unit_state == "true"
    draw_args = (angles, heights, modes, counts, minimums, scale, crop, textsize) + dim_dists
    try:
        detail, notes = draw(*(draw_args + (diameter, offset, choices, show_unit, crop_center)))
    except ChoiceError as exc:
        choice_warning = str(exc)
        choices = ({}, {})
        detail, notes = draw(*(draw_args + (diameter, offset, choices, show_unit, crop_center)))
    headers = tuple(type(u"")(unwrap(inputs.get(key))).strip() if unwrap(inputs.get(key)) is not None else ""
                    for key in ("upper_header", "lower_header"))
    size = unwrap(inputs.get("header_size"))
    header_height = 11.0 if size is None else 2 * slider(size, "header_size", 10)
    left, top = detail.crop_rectangle[3]
    detail.header(left, top, headers[0], header_height)
    if draw_border:
        add_border(detail, detail.crop_rectangle)
    if plan is not None:
        draw_plan(detail, plan, draw_border, dim_dists, headers[1], header_height)
    if not wood_fill:
        detail.fills["infill"] = []
    ids = []
    do_bake = str(unwrap(inputs.get("bake"))).strip().lower() in ("true", "1", "1.0")
    if do_bake:
        if notes:
            notes.append("Bake uebersprungen. Vorhandene Rhino-Objekte bleiben unveraendert.")
        elif doc is None:
            notes.append("Kein aktives Rhino-Dokument zum Backen.")
        else:
            signature = hashlib.sha256(repr((21, headers, header_height, show_unit, draw_border, angles, heights, modes, counts, minimums,
                                             crop_center, plan,
                                             scale, crop, textsize, dim_dists, diameter, wood_fill,
                                             sorted(styles.items()), offset, tuple(sorted(c.items()) for c in choices)))
                                       .encode("ascii")).hexdigest()
            try:
                ids = sync(doc, detail, str(component.InstanceGuid), signature, styles)
            except RuntimeError as exc:
                notes.append(str(exc))
    printdisplay_note = apply_printdisplay(doc, inputs.get("printdisplay"))
    if printdisplay_note:
        notes.append(printdisplay_note)
    if visibility_note:
        notes.append(visibility_note)
    if detail.crop_warning:
        notes.append(detail.crop_warning)
    if choice_warning:
        notes.insert(0, choice_warning + " Wunschabstaende ignoriert; Raster automatisch berechnet.")
    x_min, upper_bottom = detail.crop_rectangle[0]
    x_max, top = detail.crop_rectangle[2]
    bottom = getattr(detail, "export_bottom", upper_bottom)
    frame_points = [(x_min, bottom), (x_max, bottom), (x_max, top),
                    (x_min, top), (x_min, bottom)]
    detail.curves["border"] = [rg.PolylineCurve([detail.point(p) for p in frame_points])]
    return detail.curves, notes, ids, detail.util


if "ghenv" in globals():
    inputs = dict(globals())
    border = []
    geo, timber, fasteners, dashed_curves, dimensions, labels, notes, baked = ([] for _ in range(8))
    util = ''
    component = ghenv.Component
    try:
        groups, notes, baked, util = run(inputs, component)
        border = groups["border"]
        timber, fasteners, dashed_curves, dimensions = (groups[k] for k in ("timber", "fasteners", "dashed", "dimensions"))
        labels = groups["labels"] + groups["warning"] + groups["headers"]
        geo = timber + fasteners + dashed_curves + dimensions + labels + groups["hatch"] + groups["plan_fasteners"]
        for note in notes:
            print("Warnung: " + note)
            component.AddRuntimeMessage(GH_RuntimeMessageLevel.Warning, note)
    except (ValueError, RuntimeError) as exc:
        notes = [str(exc)]
        print("Fehler: " + notes[0])
        component.AddRuntimeMessage(GH_RuntimeMessageLevel.Error, notes[0])
