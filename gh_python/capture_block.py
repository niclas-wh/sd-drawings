# -*- coding: utf-8 -*-
"""Grasshopper Script Mode: one transparent Rhino PNG per connected detail.

Item Access: capture (Button), path (destination folder), scale and dpi (Numbers).
List Access + Flatten: border (closed XY export frames from the timber blocks).
Use Curve type hint for border (No Type Hint also supported); use No Type Hint
for the other inputs. Enable bake on the timber blocks and turn
Grasshopper preview off before capture so only baked Rhino objects appear.
scale is the denominator of 1:scale (default 10). Detail_1.png, Detail_2.png,
... are overwritten on export. The crop includes the visible frame stroke.
Use an active Rhino model view, not a layout.
"""

import math
import os

import Rhino
import Rhino.Geometry as rg
import rhinoscriptsyntax as rs
import scriptcontext as sc
from Grasshopper.Kernel import GH_RuntimeMessageLevel
from System import Guid, Single
from System.IO import FileStream, FileMode
from System.Drawing import Rectangle
from System.Drawing.Imaging import ImageFormat, PixelFormat


def unwrap(value):
    return getattr(value, "Value", value)


def frame_curves(frames, doc):
    frames = unwrap(frames)
    if frames is None:
        return
    if isinstance(frames, (Guid, rg.Curve)):
        frames = (frames,)
    else:
        try:
            frames = iter(frames)
        except TypeError:
            frames = (frames,)
    for index, item in enumerate(frames, 1):
        curve = unwrap(item)
        if isinstance(curve, Guid):
            reference = curve
            curve = rs.coercecurve(reference, -1, False)
            if curve is None:
                obj = doc.Objects.FindId(reference)
                curve = obj.Geometry if obj is not None else None
            if curve is None:
                raise ValueError("border {}: Rahmenreferenz nicht gefunden. Type Hint auf Curve stellen.".format(index))
        if not isinstance(curve, rg.Curve) or not curve.IsClosed:
            raise ValueError("border {}: geschlossene Rahmenkurve erwartet.".format(index))
        yield curve


def scale_denominator(value):
    value = unwrap(value)
    try:
        denominator = 10.0 if value is None else float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError("scale: positive Zahl fuer 1:scale erwartet.")
    if not denominator > 0 or math.isinf(denominator):
        raise ValueError("scale: positive, endliche Zahl fuer 1:scale erwartet.")
    return denominator


def pixel_size(width, height, dpi, mm_per_unit, denominator=10.0):
    factor = mm_per_unit * dpi / 25.4 / denominator
    if not max(width, height) * factor < 16000.5:
        raise ValueError("PNG zu gross: DPI reduzieren oder scale erhoehen.")
    sizes = tuple(max(1, int(math.floor(size * factor + 0.5))) for size in (width, height))
    if max(sizes) > 16000 or sizes[0] * sizes[1] > 32000000:
        raise ValueError("PNG zu gross: DPI reduzieren (max. 16000 px je Seite / 32 MP).")
    return sizes


def stroke_crop(bitmap, left, top, right, bottom):
    """Include the visible continuous frame stroke beyond its curve centerline."""
    x0, y0 = max(0, int(math.floor(left))), max(0, int(math.floor(top)))
    x1 = min(bitmap.Width, int(math.ceil(right)))
    y1 = min(bitmap.Height, int(math.ceil(bottom)))
    if x1 <= x0 or y1 <= y0:
        raise RuntimeError("Exportrahmen liegt ausserhalb der Aufnahme.")

    def samples(lo, hi):
        return [int(lo + (hi - lo - 1) * i / 20.0) for i in range(1, 20)]

    xs, ys = samples(x0, x1), samples(y0, y1)

    def edge(start, step, limit, positions, vertical):
        # A few crossing objects must not extend the crop; the frame spans the edge.
        pos = start
        while 0 <= pos < limit:
            covered = sum(1 for along in positions
                          if (bitmap.GetPixel(pos, along) if vertical else
                              bitmap.GetPixel(along, pos)).A > 0)
            if covered * 4 < len(positions) * 3:
                break
            pos += step
        return pos

    if x1 - x0 >= 20 and y1 - y0 >= 20:
        x0 = edge(x0 - 1, -1, bitmap.Width, ys, True) + 1
        x1 = edge(x1, 1, bitmap.Width, ys, True)
        y0 = edge(y0 - 1, -1, bitmap.Height, xs, False) + 1
        y1 = edge(y1, 1, bitmap.Height, xs, False)
    return x0, y0, x1, y1


def export_frame(view, box, size, resolution, filename):
    vp = view.MainViewport
    width, height = size
    w, h = box.Max.X - box.Min.X, box.Max.Y - box.Min.Y
    center = box.Center
    # Include a small safety margin in the working view, then crop to the exact frame.
    fit = rg.BoundingBox(rg.Point3d(center.X - w * 0.53, center.Y - h * 0.53, center.Z),
                         rg.Point3d(center.X + w * 0.53, center.Y + h * 0.53, center.Z))
    if not vp.ZoomBoundingBox(fit):
        raise RuntimeError("Rhino konnte den Rahmen nicht einpassen.")
    view.Redraw()
    a, b = vp.WorldToClient(box.Min), vp.WorldToClient(box.Max)
    left, top = min(a.X, b.X), min(a.Y, b.Y)
    dx, dy = abs(b.X - a.X), abs(b.Y - a.Y)
    bounds = vp.Bounds
    if min(dx, dy) <= 0 or bounds.Width <= 0 or bounds.Height <= 0:
        raise RuntimeError("Ungueltige Projektion des Exportrahmens.")
    # Keep the capture aspect ratio equal to the working viewport's aspect ratio.
    scale = max(width / dx, height / dy)
    cw, ch = int(math.ceil(bounds.Width * scale)), int(math.ceil(bounds.Height * scale))
    if max(cw, ch) > 16000 or cw * ch > 48000000:
        raise ValueError("Rhino-Aufnahme zu gross: DPI reduzieren.")
    grab = Rhino.Display.ViewCapture()
    grab.Width, grab.Height = cw, ch
    grab.TransparentBackground = True
    grab.DrawGrid = grab.DrawAxes = grab.DrawGridAxes = False
    bitmap = grab.CaptureToBitmap(view)
    if bitmap is None:
        raise RuntimeError("Rhino konnte kein Bitmap aufnehmen.")
    try:
        sx, sy = float(bitmap.Width) / bounds.Width, float(bitmap.Height) / bounds.Height
        x0, y0, x1, y1 = stroke_crop(bitmap, left * sx, top * sy,
                                      (left + dx) * sx, (top + dy) * sy)
        size = (x1 - x0, y1 - y0)
        result = bitmap.Clone(Rectangle(x0, y0, *size), PixelFormat.Format32bppArgb)
        try:
            result.SetResolution(Single(resolution), Single(resolution))
            stream = FileStream(filename, FileMode.Create)
            try:
                result.Save(stream, ImageFormat.Png)
            finally:
                stream.Dispose()
        finally:
            result.Dispose()
    finally:
        bitmap.Dispose()
    return size


def export(folder, resolution, frames, scale=None):
    denominator = scale_denominator(scale)
    doc = Rhino.RhinoDoc.ActiveDoc
    if doc is None:
        raise ValueError("Kein aktives Rhino-Dokument.")
    folder = unwrap(folder)
    folder = type(u"")(folder).strip() if folder is not None else ""
    if not folder or not os.path.isabs(folder):
        raise ValueError("path: absoluten Zielordner angeben.")
    try:
        resolution = float(str(unwrap(resolution)).replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError("dpi: positive Zahl erwartet.")
    if not 0 < resolution <= 9600:
        raise ValueError("dpi: Wert groesser 0 und maximal 9600 erwartet.")
    units = doc.ModelUnitSystem
    mm_per_unit = Rhino.RhinoMath.UnitScale(units, Rhino.UnitSystem.Millimeters)
    jobs = []
    for curve in frame_curves(frames, doc):
        box = curve.GetBoundingBox(True)
        w, h = box.Max.X - box.Min.X, box.Max.Y - box.Min.Y
        if not box.IsValid or min(w, h) <= 0 or box.Max.Z - box.Min.Z > doc.ModelAbsoluteTolerance:
            raise ValueError("border: Rahmen muss in einer XY-Ebene liegen und eine Flaeche aufspannen.")
        jobs.append((box, pixel_size(w, h, resolution, mm_per_unit, denominator)))
    if not jobs:
        raise ValueError("Keine Rahmen an border angeschlossen.")
    if not os.path.isdir(folder):
        os.makedirs(folder)
    view = doc.Views.ActiveView
    if view is None or isinstance(view, Rhino.Display.RhinoPageView):
        raise RuntimeError("Vor dem Export ein Rhino-Modellansichtsfenster aktivieren.")
    vp = view.MainViewport
    saved = Rhino.DocObjects.ViewportInfo(vp)
    target = vp.CameraTarget
    try:
        if not vp.SetProjection(Rhino.Display.DefinedViewportProjection.Top, "", False):
            raise RuntimeError("Rhino konnte die Draufsicht nicht einstellen.")
        for i, (box, size) in enumerate(jobs, 1):
            filename = os.path.join(folder, "Detail_{}.png".format(i))
            actual_size = export_frame(view, box, size, resolution, filename)
            print("{} ({} x {} px)".format(filename, *actual_size))
    finally:
        try:
            if not vp.SetViewProjection(saved, False):
                raise RuntimeError("Rhino konnte die urspruengliche Ansicht nicht wiederherstellen.")
            vp.SetCameraTarget(target, False)
            view.Redraw()
        finally:
            saved.Dispose()


if "ghenv" in globals():
    component = ghenv.Component
    key = "gh.timber.capture.pressed." + str(component.InstanceGuid)
    pressed = str(unwrap(globals().get("capture"))).strip().lower() == "true"
    was_pressed = sc.sticky.get(key, False)
    sc.sticky[key] = pressed
    if pressed and not was_pressed:
        try:
            export(globals().get("path"), globals().get("dpi"), globals().get("border"),
                   globals().get("scale"))
        except Exception as exc:
            message = "PNG-Export: " + str(exc)
            print(message)
            component.AddRuntimeMessage(GH_RuntimeMessageLevel.Error, message)
