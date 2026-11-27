# Structural Data – Drawings

A collection of Rhino and Grasshopper tools for structural engineering drawings. The current components generate timber connection details, share drawing styles, and export drawings as transparent PNGs.

## Timber Connection

The [Grasshopper Python component](./gh_python/timber_connection_block.py) draws an XY connection detail for intersecting or lapped timber members, with a fastener grid, dimension lines, and an optional lower plan view. It checks the specified spacings but does not verify structural capacity or code compliance.

![Two variants of the timber connection detail](./images/Readme_timber_2_sections.png)

**Required inputs** – Enter lengths and distances in millimetres, regardless of the Rhino model units.

| Parameter | Description |
| --- | --- |
| `angle_1`, `angle_2` | Inclination of each timber member (−90° to 90°). |
| `h_1`, `h_2` | Height of each timber member. |
| `end_1`, `end_2` | End configuration for each member: `left`, `right`, or `through` (continuous). |
| `n`, `m` | Number of grid positions in each direction; positive integers (`n+m ≤ 120`, `n×m ≤ 2500`). |
| `min_dist_1`, `min_dist_2` | Minimum distances for each member: `a1` through `a4`, one positive value per line (e.g. `a1 40`). |

**Optional inputs**

| Parameter | Description |
| --- | --- |
| `choice_dist_1`, `choice_dist_2` | Up to three exact distances per member, in the same format as the minimum distances. Invalid entries trigger a warning and automatic grid spacing. |
| `diameter` | Fastener diameter. |
| `width`, `height` | Crop dimensions for the main detail (default: 1000 mm each). |
| `offset_x`, `offset_y` | Crop centre relative to the connection. |
| `glob_offset_x`, `glob_offset_y` | World XY translation applied to both views. |
| `design` | JSON from the Drawing Settings component. Local inputs override shared values. |
| `border_enabled` | Toggle the baked frame (legacy local input: `border`). |
| `t_1`, `t_2`, `length` | Positive member thicknesses and cut length for the optional lower plan view. Leave both thicknesses unwired to omit the plan. |
| `count_1`, `count_2`, `top` | Counts of each member type (1–50 each, default 1) and the first type in the alternating sequence (`1` or `2`, default `1`). |
| `gap`, `side` | Gap between plan bands (default: 0) and cut side: `top`, `bottom`, or `both` (default). |

For a 0°/0° lap detail, at least one end must be `left` or `right`; `n` runs along the members and `m` runs across them.

In Grasshopper, connect each of the four distance inputs to a separate Panel and set those inputs to **List Access**. Use **Item Access** for all other inputs.

**Outputs:** `geo` contains the drawing curves without the frame. `border` supplies a closed export frame for PNG Capture. Use `timber`, `fasteners`, `dashed_curves`, `dimensions`, and `labels` for individual geometry groups. `util` compares minimum and actual distances; `notes` and `out` report messages, and `baked` returns Rhino object IDs.

## Drawing Settings

The [Drawing Settings component](./gh_python/settings_block.py) outputs shared settings as JSON. Connect its `design` output to one or more Timber Connection components. Unwired settings are omitted, and this component does not modify the Rhino document. All inputs are optional and use **Item Access** with **No Type Hint**. The same settings can also be supplied directly to each Timber Connection component; use `border_enabled` locally for the frame toggle.

| Parameter | Description |
| --- | --- |
| `bake`, `show`, `unit` | Bake valid drawings into Rhino, toggle drawing visibility, and show or hide the `mm` suffix. |
| `print_display`, `fill`, `border` | Toggle Rhino 8 model print preview, timber fill, and the baked frame. |
| `dimension_size`, `header_size` | Text size sliders (0–10); text height is twice the slider value in mm. |
| `upper_header`, `lower_header` | Header text for the upper detail and lower plan. Leave blank or set `header_size` to 0 to hide the headers. |
| `outline_c`, `dashed_c`, `connection_c`, `dimension_c` | RGBA swatches for timber outlines, dashed lines, fasteners, and dimensions. |
| `infill_c`, `cfill_c`, `hatch_c` | RGBA swatches for timber fill, fastener fill, and section hatching. |
| `outline_w`, `dashed_w`, `connection_w`, `dimension_w` | Print width sliders (0–20 maps to 0–2 mm). |
| `hatchdist` | Positive hatch spacing in mm. |
| `dimdist_1`, `dimdist_2`, `dimdist_3` | Non-negative offsets to the lower and upper overflow labels, and spacing between detail and overall dimension lines (mm). |

## PNG Capture

The [PNG Capture component](./gh_python/capture_block.py) exports one transparent PNG per connected frame. Bake the timber details, turn off Grasshopper preview, and activate a Rhino model viewport (not a layout) before pressing `capture`. The crop includes the frame stroke if visible. Existing `Detail_1.png`, `Detail_2.png`, … files with matching names are overwritten.

| Parameter | Description |
| --- | --- |
| `capture` | Button that starts export. |
| `path` | Absolute path to the destination folder. |
| `scale` | Denominator of the drawing scale `1:scale` (default: `10`). |
| `dpi` | Output resolution in dots per inch (`0 < dpi ≤ 9600`). |
| `border` | Closed XY export frames from the Timber Connection `border` outputs. Use **List Access** and **Flatten**; the Curve type hint is supported. |

Use **Item Access** with **No Type Hint** for the other inputs. `out` reports exported filenames, pixel dimensions, and errors.
