# Structural Data – Drawings

This repository is intended as a collection of tools for structural engineering drawings. The first component generates a parametric timber connection detail in Rhino and Grasshopper.

## Timber Connection

The [Grasshopper Python component](./gh_python/timber_connection_block.py) draws two intersecting timber members with a fastener grid and dimension lines in the XY plane. It checks the specified spacings but does not verify structural capacity or code compliance.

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
| `length`, `diameter` | Drawing length (0–1000 mm) and diameter of the circles representing fasteners. |
| `offset_x`, `offset_y` | Offset in the XY plane (default: 0). |
| `textsize`, `unit` | Dimension text size (0–10 slider) and whether to show the `mm` suffix (on by default). |
| `dimdist_1`, `dimdist_2`, `dimdist_3` | Offsets from the dimension line to relocated labels below and above it, and spacing between the detail and overall dimension lines, respectively. |
| `outline_c`, `dashed_c`, `connection_c`, `dimension_c` | Colours for the timber outline, dashed grid, fasteners, and dimensions. |
| `outline_w`, `dashed_w`, `connection_w`, `dimension_w` | Print widths for those same elements (0–20 slider maps to 0–2 mm). |
| `fill`, `infill_c`, `cfill_c`, `infill_t`, `cfill_t` | Toggle timber fill and set fill colours and transparency for timber and fasteners (0–100%; 100% omits the fill). |
| `show`, `bake`, `printdisplay` | Toggle drawing visibility, bake a valid drawing with its styles into Rhino, or toggle model print preview in Rhino 8, respectively. |

In Grasshopper, connect each of the four distance inputs to a separate Panel and set those inputs to **List Access**. Use **Item Access** for all other inputs. `update` is ignored.

**Outputs:** Use `geo` for all preview curves, or use `timber`, `fasteners`, `dashed_curves`, `dimensions`, and `labels` separately. `util` compares minimum and actual distances; `notes` and `out` report messages, and `baked` returns Rhino object IDs.
