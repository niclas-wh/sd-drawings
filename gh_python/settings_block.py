# -*- coding: utf-8 -*-
"""Grasshopper Python Script Mode: shared drawing settings as JSON text.

Optional inputs (Item Access, No Type Hint):
- bake, unit, print_display, fill, border, show: Boolean Toggles
- dimension_size, header_size: 0–10 (twice the slider value in mm)
- upper_header, lower_header: text panels (empty text disables the header)
- outline_c, dashed_c, connection_c, dimension_c, infill_c, cfill_c, hatch_c: RGBA Swatches
- outline_w, dashed_w, connection_w, dimension_w: 0–20
- hatchdist (> 0), dimdist_1, dimdist_2, dimdist_3 (>= 0): mm

Connect output design to the timber block's design input. This block does not
modify the Rhino document. Unwired inputs are omitted from the JSON.
"""

import json
import math


def encode_design(inputs):
    settings = {}
    for name in ("bake", "unit", "print_display", "fill", "border", "show"):
        value = inputs.get(name)
        value = getattr(value, "Value", value)
        if value is None:
            continue
        state = str(value).strip().lower()
        if state not in ("true", "false"):
            raise ValueError(name + ": Boolean Toggle erwartet.")
        settings[name] = state == "true"

    for name in ("upper_header", "lower_header"):
        value = inputs.get(name)
        value = getattr(value, "Value", value)
        if value is not None:
            settings[name] = type(u"")(value).strip()

    sliders = (("dimension_size", 10), ("header_size", 10), ("outline_w", 20), ("dashed_w", 20),
               ("connection_w", 20), ("dimension_w", 20), ("hatchdist", float("inf")), ("dimdist_1", float("inf")), ("dimdist_2", float("inf")), ("dimdist_3", float("inf")))
    for name, upper in sliders:
        value = inputs.get(name)
        value = getattr(value, "Value", value)
        if value is None:
            continue
        try:
            value = float(str(value).strip().replace(",", "."))
        except (TypeError, ValueError):
            raise ValueError(name + ": Zahl erwartet.")
        if math.isnan(value) or math.isinf(value) or not 0 <= value <= upper:
            raise ValueError("{}: Wert zwischen 0 und {} erwartet.".format(name, upper))
        if name == 'hatchdist' and value <= 0:
            raise ValueError('hatchdist: positiver Abstand erwartet.')
        settings[name] = value

    for name in ("outline_c", "dashed_c", "connection_c", "dimension_c", "infill_c", "cfill_c", "hatch_c"):
        value = inputs.get(name)
        value = getattr(value, "Value", value)
        if value is None:
            continue
        if not all(hasattr(value, channel) for channel in ("R", "G", "B")):
            raise ValueError(name + ": Colour Swatch erwartet.")
        settings[name] = [int(getattr(value, channel)) for channel in ("R", "G", "B", "A")]
    return json.dumps(settings, sort_keys=True, allow_nan=False)


if "ghenv" in globals():
    from Grasshopper.Kernel import GH_RuntimeMessageLevel

    design = ""
    try:
        design = encode_design(dict(globals()))
    except ValueError as exc:
        print("Fehler: " + str(exc))
        ghenv.Component.AddRuntimeMessage(GH_RuntimeMessageLevel.Error, str(exc))
