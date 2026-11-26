# -*- coding: utf-8 -*-
"""Rhino/Grasshopper Script Mode (Python 3 or GhPython), XY detail.

Inputs (Item Access, No Type Hint): angle_1, angle_2, h_1, h_2, end_1,
end_2, n, m. Use List Access (No Type Hint) for min_dist_1, min_dist_2,
choice_dist_1 and choice_dist_2, each from a separate Panel. Choice inputs
are optional and accept up to three exact distances per beam (e.g. a1 40).
Invalid choices fall back to automatic spacing with a warning; util describes
the displayed grid. The update input is ignored.
Optional Item input: bake (Boolean Toggle, default False).
Optional Item input: show (Boolean Toggle; False hides this block's drawing, True restores it).
Optional Item input: unit (Boolean Toggle, default True; show mm on dimensions).
Optional Item inputs (No Type Hint):
fill (Boolean Toggle, default True; timber only),
printdisplay (Boolean Toggle; Rhino 8 model print preview, unchanged if unwired),
outline_c, dashed_c, connection_c, dimension_c, infill_c, cfill_c (Swatches),
infill_t, cfill_t (0–100% fill transparency; default 0, 100 omits the fill),
outline_w, dashed_w, connection_w, dimension_w (0–20 sliders; 0–2 mm print width),
textsize (0–10), length (0–1000 mm), diameter (fastener circle diameter in mm),
offset_x, offset_y (signed world XY translation in mm, default 0),
dimdist_1 (mm from dimension line to center of low overflow labels),
dimdist_2 (mm from dimension line to center of high overflow labels),
dimdist_3 (mm between detail and overall dimension lines).
Rhino colors, print weights, solid fills and linetypes are applied with bake=True.
Outputs: geo (all preview curves), util (minimum / actual spacing per beam),
out (standard Grasshopper script output for warnings and errors),
timber, fasteners, dashed_curves, dimensions,
labels (text outlines), notes (messages), baked (Rhino object IDs).
Use either geo or the individual geometry outputs downstream, not both.

All lengths are input in mm, even when the Rhino model uses other units.
This is a schematic detail; it checks the entered spacings, not capacity,
code compliance or fastener diameter. Bake only synchronizes valid drawings.
"""

import hashlib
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
    lines = []
    for beam, (limits, values) in enumerate(zip(minimums, actual), 1):
        lines.append("Holz {}".format(beam))
        for k, (limit, value) in enumerate(zip(limits, values), 1):
            ratio = ("{:.2f}".format(limit / value).replace(".", ",")
                     if value is not None and value > 0 else "n. a.")
            lines.append("a{}: {}".format(k, ratio))
    return "\n".join(lines)


def validate_choices(choices, minimums, modes):
    for i, j in ((1, 2), (2, 1)):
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


def beam_limits(across, half_other, slope, mode, extension):
    stations = sorted(((-half_other - across) / slope, (half_other - across) / slope))
    return (stations[0] - (0 if mode == "right" else extension),
            stations[1] + (0 if mode == "left" else extension))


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
        self.texts = {key: [] for key in ("labels", "warning")}
        self.label_boxes = []

    def point(self, p):
        return rg.Point3d((p[0] + self.offset[0]) * self.scale,
                          (p[1] + self.offset[1]) * self.scale, 0)

    def line(self, key, a, b):
        if math.hypot(*sub(b, a)) > EPS:
            self.curves[key].append(rg.LineCurve(self.point(a), self.point(b)))

    def polygon(self, points):
        for a, b in zip(points, points[1:] + points[:1]):
            self.line("timber", a, b)
        boundary = rg.PolylineCurve([self.point(p) for p in points + points[:1]])
        self.fills["infill"].append(boundary)

    def dash(self, a, b):
        self.line("dashed", a, b)

    def mark(self, p, radius):
        circle = rg.Circle(self.point(p), radius * self.scale).ToNurbsCurve()
        self.curves["fasteners"].append(circle)
        self.fills["cfill"].append(circle)

    def text(self, key, p, axis, label):
        if axis[0] < -EPS or (abs(axis[0]) <= EPS and axis[1] < 0):
            axis = -axis[0], -axis[1]
        y = perp(axis)
        entity = rg.TextEntity()
        entity.Plane = rg.Plane(self.point(p), rg.Vector3d(axis[0], axis[1], 0),
                                rg.Vector3d(y[0], y[1], 0))
        entity.TextHeight = self.text_height * self.scale
        entity.Justification = rg.TextJustification.MiddleCenter
        entity.PlainText = label
        self.texts[key].append(entity)
        outlines = entity.Explode()
        if outlines:
            self.curves[key].extend(outlines)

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
        placed = []
        for a, b in zip(marks, marks[1:]):
            length = math.hypot(*sub(b, a))
            label = mm(length, self.show_unit)
            mid = shift(a, axis, length / 2)
            half_w = (0.37 * len(label) + 0.2) * height
            too_wide = length + EPS < 2 * half_w
            along = dot(sub(mid, marks[0]), axis)
            text_dist = low_dist if too_wide else normal_dist
            # Check in chain coordinates so rotating the detail does not change placement.
            if any(abs(along - x) + EPS < half_w + w and
                   abs(text_dist - y) + EPS < 2 * half_h for x, y, w in placed):
                text_dist = high_dist
            placed.append((along, text_dist, half_w))
            p = shift(mid, outward, text_dist)
            rx = abs(axis[0]) * half_w + abs(outward[0]) * half_h
            ry = abs(axis[1]) * half_w + abs(outward[1]) * half_h
            self.label_boxes.append((p[0] - rx, p[1] - ry, p[0] + rx, p[1] + ry))
            if (too_wide or text_dist != normal_dist) and text_dist > half_h:
                self.line("dimensions", mid, shift(p, outward, -half_h))
            self.text("labels", p, axis, label)


def draw(angles, heights, modes, counts, minimums, scale, length=None, textsize=None,
         dimdist_1=None, dimdist_2=None, dimdist_3=None, diameter=None, offset=(0.0, 0.0),
         choices=None, show_unit=True):
    (u1, v1), (u2, v2) = [frame(a) for a in angles]
    h1, h2 = heights
    w1, w2 = h1 / 2, h2 / 2
    n, m = counts
    ext = 1.15 * max(heights) if length is None else length
    detail = Detail(scale, min(heights), textsize, offset)
    detail.show_unit = show_unit
    gap = 2 * max(detail.text_height, detail.symbol_size * 0.5)
    notes = []
    detail.util = 'Keine Ausnutzung: kein eindeutiges Kreuzungsraster.'
    choices = ({}, {}) if choices is None else choices
    slope1, slope2 = dot(v2, u1), dot(v1, u2)
    sine = abs(slope1)
    if any(choices) and sine < 1e-4:
        raise ChoiceError('Wunschabstaende erfordern ein eindeutiges Kreuzungsraster.')
    outlines = []
    dims = []
    cross = crossing(v1, v2) if sine >= 1e-4 else None
    corners = [cross(t, s) for t in (-w1, w1) for s in (-w2, w2)] if cross else []
    for u, v, mode, w, other, other_v, slope in (
            (u1, v1, modes[0], w1, w2, v2, slope1),
            (u2, v2, modes[1], w2, w1, v1, slope2)):
        edges = []
        if sine < 1e-4:
            notes = ["(Fast) parallele Balken: kein eindeutiges Kreuzungsraster."]
        for t in (-w, w):
            if notes:
                limits = (-ext if mode != "right" else 0, ext if mode != "left" else 0)
            else:
                limits = beam_limits(t * dot(v, other_v), other, slope, mode, ext)
            edges.append([shift(shift((0, 0), v, t), u, s) for s in limits])
        outline = [edges[0][0], edges[0][1], edges[1][1], edges[1][0]]
        detail.polygon(outline)
        outlines.extend(outline)
        outward = shift((0, 0), u, -1 if mode == "left" else 1)
        # Project the outermost overlap corner, not the cropped end, onto the axis.
        station = max(dot(p, outward) for p in (corners or outline))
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
        for t in ts:
            for s in ss:
                if radius > EPS:
                    detail.mark(cross(t, s), radius)
        detail.chain([cross(w1, s) for s in [-w2] + ss + [w2]], v1, gap, dimdist_1, dimdist_2)
        detail.chain([cross(t, -w2) for t in [-w1] + ts + [w1]],
                     shift((0, 0), v2, -1), gap, dimdist_1, dimdist_2)
        cuts = (ts, ss)
    else:
        cuts = ([], [])

    for (base, v, outward, w), offsets in zip(dims, cuts):
        points = [shift(base, v, t) for t in [-w] + offsets + [w]]
        if offsets:
            detail.chain(points, outward, 0.0, dimdist_1, dimdist_2)
        overall_offset = (dimdist_3 if offsets and dimdist_3 is not None
                          else gap * (2.9 if offsets else 1))
        detail.chain([points[0], points[-1]], outward, overall_offset, dimdist_1, dimdist_2)
    if notes:
        left, right = min(p[0] for p in outlines), max(p[0] for p in outlines)
        top = max([p[1] for p in outlines] + [box[3] for box in detail.label_boxes])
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


def sync(doc, detail, owner, signature, styles, fill_alpha):
    payload = {key: detail.texts.get(key, curves) for key, curves in detail.curves.items()}
    payload.update((key, shapes) for key, shapes in detail.fills.items() if fill_alpha[key] > 0)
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
            index = layer_index(doc, ROOT + "::" + name, name, parent.Id, (rgb, weight))
            attr = Rhino.DocObjects.ObjectAttributes()
            attr.LayerIndex = index
            attr.ColorSource = Rhino.DocObjects.ObjectColorSource.ColorFromObject
            attr.ObjectColor = Color.FromArgb(fill_alpha.get(key, 255), *rgb)
            attr.PlotColorSource = Rhino.DocObjects.ObjectPlotColorSource.PlotColorFromObject
            attr.PlotColor = attr.ObjectColor
            attr.DisplayOrder = {"infill": -2, "dashed": -1, "cfill": 1,
                                 "fasteners": 2, "dimensions": 3, "labels": 4}.get(key, 0)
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
    return tuple(int(getattr(value, channel)) for channel in channels)


def wood_fill_enabled(value):
    value = unwrap(value)
    if value is None:
        return True
    text = str(value).strip().lower()
    if text in ("true", "1"):
        return True
    if text in ("false", "0"):
        return False
    raise ValueError("fill: Boolean Toggle (True/False) erwartet.")


def slider(value, name, upper):
    val = number(value, name)
    if not 0 <= val <= upper:
        raise ValueError("{}: Wert zwischen 0 und {} erwartet.".format(name, upper))
    return val


def fill_opacities(inputs):
    alphas = {}
    for key in ("infill", "cfill"):
        port = key + "_t"
        value = inputs.get(port)
        transparency = 0.0 if unwrap(value) is None else slider(value, port, 100)
        alphas[key] = (0 if transparency == 100 else
                       max(1, int(255 * (1.0 - transparency / 100.0) + 0.5)))
    return alphas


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
    styles["labels"] = (styles["labels"][0],) + styles["dimensions"][1:]
    for key in ("infill", "cfill"):
        port = key + "_c"
        value = unwrap(inputs.get(port))
        if value is not None:
            styles[key] = styles[key][0], rgb_value(value, port), 0.0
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


def run(inputs, component):
    doc = Rhino.RhinoDoc.ActiveDoc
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
        validate_choices(choices, minimums, modes)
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
    fill_alpha = fill_opacities(inputs)
    wood_fill = wood_fill_enabled(inputs.get("fill"))
    length = None if inputs.get("length") is None else slider(inputs["length"], "length", 1000)
    textsize = None if inputs.get("textsize") is None else slider(inputs["textsize"], "textsize", 10)
    dim_dists = tuple(None if inputs.get(key) is None else number(inputs[key], key)
                      for key in ("dimdist_1", "dimdist_2", "dimdist_3"))
    if any(value is not None and value < 0 for value in dim_dists):
        raise ValueError("dimdist_1, dimdist_2 und dimdist_3 muessen >= 0 mm sein.")
    diameter = None if inputs.get("diameter") is None else number(inputs["diameter"], "diameter")
    if diameter is not None and diameter <= 2 * EPS:
        raise ValueError("diameter: positiver Durchmesser in mm erwartet.")
    offset = tuple(0.0 if unwrap(inputs.get(key)) is None else number(inputs[key], key)
                   for key in ("offset_x", "offset_y"))
    unit_input = unwrap(inputs.get("unit"))
    unit_state = "true" if unit_input is None else str(unit_input).strip().lower()
    if unit_state not in ("true", "false"):
        raise ValueError("unit: Boolean Toggle (True/False) erwartet.")
    show_unit = unit_state == "true"
    draw_args = (angles, heights, modes, counts, minimums, scale, length, textsize) + dim_dists
    try:
        detail, notes = draw(*(draw_args + (diameter, offset, choices, show_unit)))
    except ChoiceError as exc:
        choice_warning = str(exc)
        choices = ({}, {})
        detail, notes = draw(*(draw_args + (diameter, offset, choices, show_unit)))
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
            signature = hashlib.sha256(repr((8, show_unit, angles, heights, modes, counts, minimums,
                                             sorted(fill_alpha.items()),
                                             scale, length, textsize, dim_dists, diameter, wood_fill,
                                             sorted(styles.items()), offset, tuple(sorted(c.items()) for c in choices)))
                                       .encode("ascii")).hexdigest()
            try:
                ids = sync(doc, detail, str(component.InstanceGuid), signature, styles, fill_alpha)
            except RuntimeError as exc:
                notes.append(str(exc))
    printdisplay_note = apply_printdisplay(doc, inputs.get("printdisplay"))
    if printdisplay_note:
        notes.append(printdisplay_note)
    if visibility_note:
        notes.append(visibility_note)
    if choice_warning:
        notes.insert(0, choice_warning + " Wunschabstaende ignoriert; Raster automatisch berechnet.")
    return detail.curves, notes, ids, detail.util


if "ghenv" in globals():
    geo, timber, fasteners, dashed_curves, dimensions, labels, notes, baked = ([] for _ in range(8))
    util = ''
    component = ghenv.Component
    try:
        inputs = dict(globals())
        groups, notes, baked, util = run(inputs, component)
        timber, fasteners, dashed_curves, dimensions = (groups[k] for k in ("timber", "fasteners", "dashed", "dimensions"))
        labels = groups["labels"] + groups["warning"]
        geo = timber + fasteners + dashed_curves + dimensions + labels
        for note in notes:
            print("Warnung: " + note)
            component.AddRuntimeMessage(GH_RuntimeMessageLevel.Warning, note)
    except (ValueError, RuntimeError) as exc:
        notes = [str(exc)]
        print("Fehler: " + notes[0])
        component.AddRuntimeMessage(GH_RuntimeMessageLevel.Error, notes[0])
