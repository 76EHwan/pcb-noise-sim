from __future__ import annotations

import json
import math
import re
import zipfile
from collections import Counter, defaultdict, deque
from pathlib import Path
from typing import Any

from shapely.geometry import LineString, Point, Polygon
from shapely.strtree import STRtree

from app.ir.models import (
    BoardIR,
    BoundsMM,
    ComponentIR,
    CopperPourIR,
    NetSummaryIR,
    PadIR,
    StackupConfig,
    TrackIR,
    ViaIR,
)

MIL_TO_MM = 0.0254
IN_TO_MM = 25.4


def _classify_gerber_layer(filename: str) -> str | None:
    lower = filename.lower()
    name = Path(lower).name
    if name.endswith(".gtl") or "toplayer" in name:
        return "top"
    if name.endswith(".gbl") or "bottomlayer" in name:
        return "bottom"
    if name.endswith(".gko") or name.endswith(".gm1") or "boardoutline" in name:
        return "outline"
    m = re.search(r"\.g(\d+)$", name)
    if m:
        return f"inner{m.group(1)}"
    if "innerlayer" in name:
        m2 = re.search(r"innerlayer(\d+)", name)
        return f"inner{m2.group(1)}" if m2 else "inner1"
    return None


def _is_drill_file(filename: str) -> bool:
    lower = filename.lower()
    return lower.endswith(".drl") or lower.endswith(".xln") or lower.endswith(".exc")


def _parse_number(raw: str, dec_digits: int, trailing_zero_omit: bool, int_digits: int) -> float:
    if not raw:
        return 0.0
    if "." in raw:
        return float(raw)
    sign = -1.0 if raw.startswith("-") else 1.0
    digits = raw.lstrip("+-")
    if trailing_zero_omit:
        total = int_digits + dec_digits
        digits = digits.ljust(total, "0")
    return sign * int(digits) / (10**dec_digits)


def _arc_points(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    i_off: float,
    j_off: float,
    clockwise: bool,
    max_step_mm: float = 0.5,
) -> list[tuple[float, float]]:
    cx = x1 + i_off
    cy = y1 + j_off
    r1 = math.hypot(x1 - cx, y1 - cy)
    r2 = math.hypot(x2 - cx, y2 - cy)
    r = 0.5 * (r1 + r2)
    if r < 1e-6:
        return [(x1, y1), (x2, y2)]
    a1 = math.atan2(y1 - cy, x1 - cx)
    a2 = math.atan2(y2 - cy, x2 - cx)
    da = a2 - a1
    if clockwise:
        while da >= 0:
            da -= 2.0 * math.pi
        if abs(x1 - x2) < 1e-5 and abs(y1 - y2) < 1e-5:
            da = -2.0 * math.pi
    else:
        while da <= 0:
            da += 2.0 * math.pi
        if abs(x1 - x2) < 1e-5 and abs(y1 - y2) < 1e-5:
            da = 2.0 * math.pi
    arc_len = abs(da) * r
    steps = max(4, min(64, int(math.ceil(arc_len / max_step_mm))))
    pts: list[tuple[float, float]] = []
    for k in range(steps + 1):
        ang = a1 + da * (k / steps)
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    pts[0] = (x1, y1)
    pts[-1] = (x2, y2)
    return pts


def _parse_aperture_width(spec: str, unit_scale: float) -> float:
    """Extract representative stroke width in mm from an RS-274X ADD definition."""
    # Example: C,0.2032 or R,0.9X0.8 or Rect,0.85X1.1X135.0
    if "," not in spec:
        return 0.2
    _, dims_str = spec.split(",", 1)
    parts = [p for p in dims_str.split("X") if p]
    nums: list[float] = []
    for p in parts:
        try:
            nums.append(abs(float(p)))
        except ValueError:
            pass
    if not nums:
        return 0.2
    return min(nums[0], nums[1]) * unit_scale if len(nums) >= 2 else nums[0] * unit_scale


_NON_TRACK_SECTIONS = frozenset({"copper", "pad", "via", "region"})
_NON_TRACK_APER_FUNCS = frozenset(
    {
        "copperpour",
        "antipad",
        "thermal",
        "componentpad",
        "viapad",
        "nonconductor",
        "profile",
        "componentdrill",
        "viadrill",
        "heatsink",
        "material",
    }
)
_REGION_START_MARKERS = (
    "SolidRegion Start",
    "PlaneZone Start",
    "CopperFilled Start",
    "TearDrop Start",
    "Text Start",
)
_REGION_END_MARKERS = (
    "SolidRegion End",
    "PlaneZone End",
    "CopperFilled End",
    "TearDrop End",
    "Text End",
)


def parse_rs274x_with_polys(
    text: str,
    layer: str,
    next_track_id: int,
    next_pour_id: int,
) -> tuple[list[TrackIR], list[CopperPourIR], dict[int, Polygon], list[list[tuple[float, float]]], int, int]:
    """Parse an RS-274X Gerber layer into tracks, copper pour polygons (with full Shapely geometries including holes), and outline polylines."""
    int_digits = 4
    dec_digits = 5
    tz_omit = False
    unit_scale = 1.0  # mm by default

    apertures: dict[str, float] = {}
    aper_funcs: dict[str, str | None] = {}
    current_aper_func: str | None = None
    current_ap = "10"
    polarity = "D"  # "D" (dark) or "C" (clear / anti-pad cutout)
    interp_mode = "G01"  # G01, G02, G03
    in_region = False
    region_pts: list[tuple[float, float]] = []

    section = "unknown"
    has_track_marker = "G04 Track Start*" in text or "G04 Track Start" in text

    cur_x = 0.0
    cur_y = 0.0
    tracks: list[TrackIR] = []
    pours: list[CopperPourIR] = []
    pour_polys: dict[int, Polygon] = {}
    outline_paths: list[list[tuple[float, float]]] = []
    cur_outline: list[tuple[float, float]] = []

    fs_re = re.compile(r"%FS[LT][AI]X(\d)(\d)Y(\d)(\d)\*%")
    add_re = re.compile(r"%ADD(\d+)([^*]+)\*%")
    ta_aper_re = re.compile(r"%TA\.AperFunction,([^,*]+)")
    coord_re = re.compile(r"([XYIJ])([+-]?\d+(?:\.\d+)?)")
    d_re = re.compile(r"D0?([123])")
    ap_sel_re = re.compile(r"^(?:G54)?D(\d+)\*$")

    # Normalize commands split by '*'
    raw_lines = text.splitlines()
    for raw_line in raw_lines:
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith("G04"):
            if "Copper Start" in line:
                section = "copper"
            elif "Copper End" in line:
                section = "unknown"
            elif "Pad Start" in line:
                section = "pad"
            elif "Pad End" in line:
                section = "unknown"
            elif "Via Start" in line:
                section = "via"
            elif "Via End" in line:
                section = "unknown"
            elif any(m in line for m in _REGION_START_MARKERS):
                section = "region"
            elif any(m in line for m in _REGION_END_MARKERS):
                section = "unknown"
            elif "Track Start" in line:
                section = "track"
            elif "Track End" in line:
                section = "unknown"
            continue

        if line.startswith("%"):
            if line.startswith("%LPD"):
                polarity = "D"
                continue
            if line.startswith("%LPC"):
                polarity = "C"
                continue
            m_ta = ta_aper_re.match(line)
            if m_ta:
                current_aper_func = m_ta.group(1).strip().lower()
                continue
            if line.startswith("%TD.AperFunction") or line in ("%TD*%", "%TD"):
                current_aper_func = None
                continue
            m_fs = fs_re.match(line)
            if m_fs:
                tz_omit = line[3] == "T"
                int_digits = int(m_fs.group(1))
                dec_digits = int(m_fs.group(2))
                continue
            if line.startswith("%MOIN"):
                unit_scale = IN_TO_MM
                continue
            if line.startswith("%MOMM"):
                unit_scale = 1.0
                continue
            m_add = add_re.match(line)
            if m_add:
                code = m_add.group(1)
                apertures[code] = _parse_aperture_width(m_add.group(2), unit_scale)
                aper_funcs[code] = current_aper_func
                continue
            continue

        # Handle simple G/D modal tokens
        if line in ("G36*", "G36"):
            in_region = True
            region_pts = []
            continue
        if line in ("G37*", "G37"):
            in_region = False
            if len(region_pts) >= 3 and layer != "outline":
                try:
                    poly = Polygon(region_pts)
                    if not poly.is_valid:
                        poly = poly.buffer(0)
                    candidates: list[Polygon] = []
                    if isinstance(poly, Polygon) and poly.area >= 0.25:
                        candidates.append(poly)
                    elif hasattr(poly, "geoms"):
                        for g in poly.geoms:
                            if isinstance(g, Polygon) and g.area >= 0.5:
                                candidates.append(g)
                    for g in candidates:
                        simp = g.simplify(0.05, preserve_topology=True)
                        ext = simp.exterior if isinstance(simp, Polygon) and simp.area >= 0.25 else g.exterior
                        coords = [(round(px, 4), round(py, 4)) for px, py in ext.coords]
                        pours.append(
                            CopperPourIR(
                                id=next_pour_id,
                                layer=layer,
                                net=None,
                                polygon=coords,
                                area_mm2=round(float(g.area), 3),
                            )
                        )
                        pour_polys[next_pour_id] = g
                        next_pour_id += 1
                except Exception:
                    pass
            region_pts = []
            continue

        m_ap = ap_sel_re.match(line)
        if m_ap and int(m_ap.group(1)) >= 10:
            current_ap = m_ap.group(1)
            continue

        if line.startswith("G01"):
            interp_mode = "G01"
        elif line.startswith("G02"):
            interp_mode = "G02"
        elif line.startswith("G03"):
            interp_mode = "G03"
        elif line.startswith("G74") or line.startswith("G75"):
            continue
        elif line.startswith("M02"):
            break

        # Extract coordinates & D-code
        body = line.rstrip("*")
        if "D" not in body and "X" not in body and "Y" not in body:
            continue

        d_match = d_re.search(body)
        d_code = int(d_match.group(1)) if d_match else None
        if d_code is None:
            continue

        nx, ny = cur_x, cur_y
        i_off, j_off = 0.0, 0.0
        for axis, val_str in coord_re.findall(body):
            val = _parse_number(val_str, dec_digits, tz_omit, int_digits) * unit_scale
            if axis == "X":
                nx = val
            elif axis == "Y":
                ny = val
            elif axis == "I":
                i_off = val
            elif axis == "J":
                j_off = val

        if d_code == 2:
            if layer == "outline" and len(cur_outline) >= 2:
                outline_paths.append(cur_outline)
                cur_outline = []
            if in_region:
                region_pts = [(nx, ny)]
            elif layer == "outline":
                cur_outline = [(nx, ny)]
            cur_x, cur_y = nx, ny
            continue

        if d_code == 3:
            cur_x, cur_y = nx, ny
            continue

        # D01 draw
        if d_code == 1:
            if interp_mode == "G01":
                pts = [(cur_x, cur_y), (nx, ny)]
            else:
                pts = _arc_points(
                    cur_x,
                    cur_y,
                    nx,
                    ny,
                    i_off,
                    j_off,
                    clockwise=(interp_mode == "G02"),
                )

            if in_region:
                region_pts.extend(pts[1:])
            elif layer == "outline":
                if not cur_outline:
                    cur_outline.append(pts[0])
                cur_outline.extend(pts[1:])
            else:
                ap_func = aper_funcs.get(current_ap)
                aper_is_conductor = ap_func is None or ap_func not in _NON_TRACK_APER_FUNCS
                allow_track = (
                    polarity == "D"
                    and aper_is_conductor
                    and ((section == "track") or (not has_track_marker and section not in _NON_TRACK_SECTIONS))
                )
                if allow_track:
                    width = apertures.get(current_ap, 0.2)
                    for k in range(len(pts) - 1):
                        x1, y1 = pts[k]
                        x2, y2 = pts[k + 1]
                        if math.hypot(x2 - x1, y2 - y1) < 1e-4:
                            continue
                        tracks.append(
                            TrackIR(
                                id=next_track_id,
                                layer=layer,
                                x1=round(x1, 4),
                                y1=round(y1, 4),
                                x2=round(x2, 4),
                                y2=round(y2, 4),
                                width_mm=round(max(0.05, width), 4),
                                net=None,
                            )
                        )
                        next_track_id += 1
            cur_x, cur_y = nx, ny

    if layer == "outline" and len(cur_outline) >= 2:
        outline_paths.append(cur_outline)

    return tracks, pours, pour_polys, outline_paths, next_track_id, next_pour_id


def parse_rs274x(
    text: str,
    layer: str,
    next_track_id: int,
    next_pour_id: int,
) -> tuple[list[TrackIR], list[CopperPourIR], list[list[tuple[float, float]]], int, int]:
    """Parse an RS-274X Gerber layer into tracks, copper pour polygons, and outline polylines."""
    tracks, pours, _pour_polys, outline_paths, next_track_id, next_pour_id = parse_rs274x_with_polys(
        text, layer, next_track_id, next_pour_id
    )
    return tracks, pours, outline_paths, next_track_id, next_pour_id


def parse_excellon_drill(text: str, filename: str) -> list[ViaIR]:
    """Parse Excellon drill file into vias (mm)."""
    is_via_file = "via" in filename.lower()
    is_npth = "npth" in filename.lower()
    if is_npth:
        return []

    unit_scale = 1.0
    tools: dict[str, float] = {}
    cur_tool: str | None = None
    in_header = True
    vias: list[ViaIR] = []

    tool_re = re.compile(r"^T(\d+)C([\d.]+)")
    coord_re = re.compile(r"^X([+-]?[\d.]+)Y([+-]?[\d.]+)")

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(";"):
            continue
        if line.startswith("METRIC"):
            unit_scale = 1.0
            continue
        if line.startswith("INCH"):
            unit_scale = IN_TO_MM
            continue
        if line == "%":
            in_header = False
            continue
        if line.startswith("M30"):
            break

        m_tool = tool_re.match(line)
        if m_tool:
            tools[m_tool.group(1)] = float(m_tool.group(2)) * unit_scale
            continue

        if line.startswith("T") and len(line) <= 4 and line[1:].isdigit():
            cur_tool = line[1:]
            continue

        if not in_header or coord_re.match(line):
            m_xy = coord_re.match(line)
            if m_xy:
                x = float(m_xy.group(1)) * unit_scale
                y = float(m_xy.group(2)) * unit_scale
                drill = tools.get(cur_tool or "", 0.3)
                if is_via_file or drill <= 0.65:
                    vias.append(ViaIR(x=round(x, 4), y=round(y, 4), drill_mm=round(drill, 4), net=None))

    return vias


def _deduplicate_vias(vias: list[ViaIR], tol_mm: float = 0.05) -> list[ViaIR]:
    seen: list[tuple[float, float]] = []
    out: list[ViaIR] = []
    for v in vias:
        dup = False
        for sx, sy in seen:
            if abs(v.x - sx) <= tol_mm and abs(v.y - sy) <= tol_mm:
                dup = True
                break
        if not dup:
            seen.append((v.x, v.y))
            out.append(v)
    return out


def parse_flying_probe(data: dict[str, Any]) -> tuple[list[ComponentIR], list[PadIR]]:
    unit = str(data.get("lengthUnit", "mil")).lower()
    scale = MIL_TO_MM if unit == "mil" else (IN_TO_MM if unit in ("in", "inch") else 1.0)

    components: list[ComponentIR] = []
    comp_block = data.get("components", {})
    comp_fields = comp_block.get("fields", [])
    ci = {f: idx for idx, f in enumerate(comp_fields)}
    for row in comp_block.get("rows", []):
        try:
            components.append(
                ComponentIR(
                    name=str(row[ci["COMPONENT_NAME"]]),
                    layer=str(row[ci["LAYER"]]),
                    x=round(float(row[ci["X_COORDINATE"]]) * scale, 4),
                    y=round(float(row[ci["Y_COORDINATE"]]) * scale, 4),
                    angle=float(row[ci["ANGLE"]]) if "ANGLE" in ci else 0.0,
                )
            )
        except (KeyError, IndexError, ValueError, TypeError):
            continue

    pads: list[PadIR] = []
    seen_pads: set[tuple[str, float, float, str, str, str]] = set()
    pin_block = data.get("pins", {})
    pin_fields = pin_block.get("fields", [])
    pi = {f: idx for idx, f in enumerate(pin_fields)}
    for row in pin_block.get("rows", []):
        try:
            pin_name = str(row[pi["PIN_NAME"]])
            comp = pin_name.split("_", 1)[0] if "_" in pin_name else pin_name
            net_raw = row[pi["NET_NAME"]] if "NET_NAME" in pi else ""
            net = str(net_raw).strip() if net_raw is not None else ""
            net_val = net if net else None
            x = round(float(row[pi["PIN_X"]]) * scale, 4)
            y = round(float(row[pi["PIN_Y"]]) * scale, 4)
            layer = str(row[pi["LAYER"]])
            pad_type = str(row[pi["PIN_TYPE"]]) if "PIN_TYPE" in pi else "SMD"
            dedup_key = (pin_name, x, y, layer.upper(), net_val or "", pad_type.upper())
            if dedup_key in seen_pads:
                continue
            seen_pads.add(dedup_key)

            hole = float(row[pi["HOLE_SIZE"]]) * scale if "HOLE_SIZE" in pi else 0.0
            sx = float(row[pi["PAD_SIZEX"]]) * scale if "PAD_SIZEX" in pi else 0.5
            sy = float(row[pi["PAD_SIZEY"]]) * scale if "PAD_SIZEY" in pi else 0.5
            angle = float(row[pi["PAD_ANGLE"]]) if "PAD_ANGLE" in pi and row[pi["PAD_ANGLE"]] not in (None, "") else 0.0
            shape = str(row[pi["PAD_SHAPE"]]).strip() if "PAD_SHAPE" in pi and row[pi["PAD_SHAPE"]] is not None else "R"
            pads.append(
                PadIR(
                    pin_name=pin_name,
                    component=comp,
                    x=x,
                    y=y,
                    layer=layer,
                    net=net_val,
                    size_x=round(sx, 4),
                    size_y=round(sy, 4),
                    hole_size_mm=round(hole, 4),
                    pad_type=pad_type,
                    angle=angle,
                    shape=shape or "R",
                )
            )
        except (KeyError, IndexError, ValueError, TypeError):
            continue

    return components, pads


def _is_through_hole_pad(pad: PadIR) -> bool:
    if pad.hole_size_mm > 0:
        return True
    if pad.pad_type.upper() in ("DIP", "TH", "THT", "PTH", "THROUGH"):
        return True
    if pad.layer.upper() in ("ALL", "TH", "M", "MULTI"):
        return True
    return False


def _layer_matches_pad(track_layer: str, pad: PadIR) -> bool:
    if _is_through_hole_pad(pad):
        return True
    pl = pad.layer.upper()
    if pl == "T" and track_layer == "top":
        return True
    if pl == "B" and track_layer == "bottom":
        return True
    return False


def _segment_intersects_rect(
    x1: float, y1: float, x2: float, y2: float, rx: float, ry: float
) -> bool:
    """Liang-Barsky segment vs axis-aligned rectangle [-rx, rx] x [-ry, ry]."""
    dx = x2 - x1
    dy = y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x1 + rx), (dx, rx - x1), (-dy, y1 + ry), (dy, ry - y1)):
        if abs(p) < 1e-12:
            if q < 0:
                return False
        else:
            r = q / p
            if p < 0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1


def _track_touches_pad(track: TrackIR, pad: PadIR) -> int:
    """Oriented pad hit test. Returns 2 for endpoint hit, 1 for inner-core pass-through, 0 for miss."""
    rad = -math.radians(pad.angle)
    ca = math.cos(rad)
    sa = math.sin(rad)

    def to_local(wx: float, wy: float) -> tuple[float, float]:
        dx = wx - pad.x
        dy = wy - pad.y
        return dx * ca - dy * sa, dx * sa + dy * ca

    hx = max(0.10, 0.5 * pad.size_x)
    hy = max(0.10, 0.5 * pad.size_y)
    is_ellipse = pad.shape.upper() in ("C", "E", "O", "CIRCLE", "ELLIPSE", "OVAL")

    lx1, ly1 = to_local(track.x1, track.y1)
    lx2, ly2 = to_local(track.x2, track.y2)

    tol_ep = 0.04
    for lx, ly in ((lx1, ly1), (lx2, ly2)):
        if is_ellipse:
            if (lx / (hx + tol_ep)) ** 2 + (ly / (hy + tol_ep)) ** 2 <= 1.0:
                return 2
        else:
            if abs(lx) <= hx + tol_ep and abs(ly) <= hy + tol_ep:
                return 2

    rx = max(0.05, hx * 0.85 + 0.01)
    ry = max(0.05, hy * 0.85 + 0.01)
    if is_ellipse:
        ux, uy = lx1 / rx, ly1 / ry
        vx, vy = (lx2 - lx1) / rx, (ly2 - ly1) / ry
        denom = vx * vx + vy * vy
        t = 0.0 if denom < 1e-12 else max(0.0, min(1.0, -(ux * vx + uy * vy) / denom))
        if (ux + t * vx) ** 2 + (uy + t * vy) ** 2 <= 1.0:
            return 1
    else:
        if _segment_intersects_rect(lx1, ly1, lx2, ly2, rx, ry):
            return 1

    return 0


def assign_nets_to_geometry(
    tracks: list[TrackIR],
    vias: list[ViaIR],
    pads: list[PadIR],
    pours: list[CopperPourIR],
    pour_polys: dict[int, Polygon] | None = None,
) -> tuple[bool, int]:
    """Propagate net names from pads to tracks, vias, and copper pours via strict spatial connectivity."""
    def _net_priority(n: str) -> tuple[int, str]:
        if n in ("GND", "BGND", "AGND", "PGND", "DGND"):
            return (0, n)
        if not n.startswith("$"):
            return (1, n)
        return (2, n)

    def _assign_pours_only(has_pads: bool) -> None:
        for pour in pours:
            full_poly = (pour_polys or {}).get(pour.id)
            if full_poly is None:
                try:
                    full_poly = Polygon(pour.polygon)
                    if not full_poly.is_valid:
                        full_poly = full_poly.buffer(0)
                except Exception:
                    continue
            if not has_pads:
                pour.net = "GND" if pour.area_mm2 >= 15.0 else f"POUR_{pour.id}"
                continue
            counts: dict[str, int] = defaultdict(int)
            for p in pads:
                if not p.net or not _layer_matches_pad(pour.layer, p):
                    continue
                if full_poly.contains(Point(p.x, p.y)):
                    counts[p.net] += 2
            for v in vias:
                if not v.net:
                    continue
                if full_poly.contains(Point(v.x, v.y)):
                    counts[v.net] += 1
            if counts:
                pour.net = max(
                    counts.items(),
                    key=lambda kv: (kv[1], -_net_priority(kv[0])[0], kv[0]),
                )[0]
            elif pour.area_mm2 >= 15.0:
                pour.net = "GND"

    has_pads_with_nets = any(p.net for p in pads)

    if not tracks:
        if has_pads_with_nets:
            pad_pts = [Point(p.x, p.y) for p in pads if p.net]
            pad_nets = [p.net for p in pads if p.net]
            pad_tree = STRtree(pad_pts) if pad_pts else None
            if pad_tree is not None:
                for v in vias:
                    pt = Point(v.x, v.y)
                    cand = pad_tree.query(pt.buffer(0.35))
                    if len(cand) > 0:
                        nearest = min(cand, key=lambda idx: pad_pts[int(idx)].distance(pt))
                        if pad_pts[int(nearest)].distance(pt) <= 0.35:
                            v.net = pad_nets[int(nearest)]
        _assign_pours_only(has_pads_with_nets)
        return has_pads_with_nets, 0

    lines = [LineString([(t.x1, t.y1), (t.x2, t.y2)]) for t in tracks]
    track_tree = STRtree(lines)

    # Track adjacency for connected components (strict same-layer endpoint & T-junction)
    adj: dict[int, set[int]] = defaultdict(set)
    max_track_w = max((t.width_mm for t in tracks), default=0.2)
    t_query_r = 0.06 + 0.5 * max_track_w

    for idx, t in enumerate(tracks):
        for ex, ey in ((t.x1, t.y1), (t.x2, t.y2)):
            pt = Point(ex, ey)
            for cand_raw in track_tree.query(pt.buffer(t_query_r)):
                other = int(cand_raw)
                if other == idx or tracks[other].layer != t.layer:
                    continue
                ot = tracks[other]
                d_ep = min(
                    math.hypot(ex - ot.x1, ey - ot.y1),
                    math.hypot(ex - ot.x2, ey - ot.y2),
                )
                ep_lim = 0.06 + 0.15 * min(t.width_mm, ot.width_mm)
                if d_ep <= ep_lim or lines[other].distance(pt) <= 0.025 + 0.5 * ot.width_mm:
                    adj[idx].add(other)
                    adj[other].add(idx)

    # Connect cross-layer tracks through vias (tight annular ring radius)
    via_tracks: list[list[int]] = []
    for v in vias:
        pt = Point(v.x, v.y)
        buf = max(0.18, v.drill_mm * 0.5 + 0.07)
        cand = track_tree.query(pt.buffer(buf + 0.1))
        touching: list[int] = []
        for ti_raw in cand:
            ti = int(ti_raw)
            t = tracks[ti]
            d_ep = min(math.hypot(v.x - t.x1, v.y - t.y1), math.hypot(v.x - t.x2, v.y - t.y2))
            if d_ep <= buf or lines[ti].distance(pt) <= buf * 0.85:
                touching.append(ti)
        via_tracks.append(touching)
        if len(touching) > 1:
            first = touching[0]
            for other in touching[1:]:
                adj[first].add(other)
                adj[other].add(first)

    matched_pad_count = 0

    if has_pads_with_nets:
        # Collect oriented pad hits; also link tracks terminating directly at the same TH pad
        pad_seeds: list[tuple[int, int, str]] = []  # (hit_weight, track_idx, net_name)
        for p in pads:
            if not p.net:
                continue
            pt = Point(p.x, p.y)
            search_r = max(0.18, 0.5 * max(p.size_x, p.size_y)) + 0.06
            cand = track_tree.query(pt.buffer(search_r))
            pad_hit = False
            direct_hits: list[int] = []
            for ti_raw in cand:
                ti = int(ti_raw)
                t = tracks[ti]
                if not _layer_matches_pad(t.layer, p):
                    continue
                hit = _track_touches_pad(t, p)
                if hit > 0:
                    pad_hit = True
                    pad_seeds.append((hit, ti, p.net))
                    if hit == 2:
                        direct_hits.append(ti)
            if pad_hit:
                matched_pad_count += 1
            if _is_through_hole_pad(p) and len(direct_hits) > 1:
                first = direct_hits[0]
                for other in direct_hits[1:]:
                    adj[first].add(other)
                    adj[other].add(first)

        # Build connected components
        comp_id = [-1] * len(tracks)
        comps: list[list[int]] = []
        for i in range(len(tracks)):
            if comp_id[i] != -1:
                continue
            cid = len(comps)
            comp_id[i] = cid
            q: deque[int] = deque([i])
            members = [i]
            while q:
                cur = q.popleft()
                for nb in adj.get(cur, ()):
                    if comp_id[nb] == -1:
                        comp_id[nb] = cid
                        q.append(nb)
                        members.append(nb)
            comps.append(members)

        # Vote per component; use multi-source simultaneous BFS if multiple nets touch one component
        comp_votes: dict[int, Counter[str]] = defaultdict(Counter)
        comp_seeds: dict[int, list[tuple[int, int, str]]] = defaultdict(list)
        for hit_w, ti, net_name in pad_seeds:
            cid = comp_id[ti]
            comp_votes[cid][net_name] += hit_w
            comp_seeds[cid].append((hit_w, ti, net_name))

        for cid, members in enumerate(comps):
            votes = comp_votes.get(cid)
            if not votes:
                continue
            if len(votes) == 1:
                only_net = next(iter(votes.keys()))
                for ti in members:
                    tracks[ti].net = only_net
            else:
                # Multi-source BFS seeded by hit weight desc, then net priority
                seeds = sorted(
                    comp_seeds[cid],
                    key=lambda item: (-item[0], _net_priority(item[2])),
                )
                queue: deque[tuple[int, str]] = deque()
                for _hit_w, ti, net_name in seeds:
                    if tracks[ti].net is None:
                        tracks[ti].net = net_name
                        queue.append((ti, net_name))
                while queue:
                    cur_idx, net_name = queue.popleft()
                    for nb in adj.get(cur_idx, ()):
                        if tracks[nb].net is None:
                            tracks[nb].net = net_name
                            queue.append((nb, net_name))

        # Assign vias from touching tracks or nearest pad within 0.35 mm
        pad_pts = [Point(p.x, p.y) for p in pads if p.net]
        pad_nets = [p.net for p in pads if p.net]
        pad_tree = STRtree(pad_pts) if pad_pts else None
        for v_idx, v in enumerate(vias):
            nets_seen = [tracks[ti].net for ti in via_tracks[v_idx] if tracks[ti].net]
            if nets_seen:
                v.net = sorted(nets_seen, key=_net_priority)[0]
            elif pad_tree is not None:
                pt = Point(v.x, v.y)
                cand = pad_tree.query(pt.buffer(0.35))
                if len(cand) > 0:
                    nearest = min(cand, key=lambda idx: pad_pts[int(idx)].distance(pt))
                    if pad_pts[int(nearest)].distance(pt) <= 0.35:
                        v.net = pad_nets[int(nearest)]

        _assign_pours_only(True)
        return True, matched_pad_count

    # Pure Gerber-only mode: cluster connected components into NET_001, NET_002, ...
    cluster_id = 1
    for i in range(len(tracks)):
        if tracks[i].net is not None:
            continue
        net_name = f"NET_{cluster_id:03d}"
        cluster_id += 1
        q = deque([i])
        tracks[i].net = net_name
        while q:
            cur = q.popleft()
            for nb in adj.get(cur, ()):
                if tracks[nb].net is None:
                    tracks[nb].net = net_name
                    q.append(nb)

    for v_idx, v in enumerate(vias):
        nets_seen = [tracks[ti].net for ti in via_tracks[v_idx] if tracks[ti].net]
        if nets_seen:
            v.net = nets_seen[0]

    _assign_pours_only(False)
    return False, 0


def parse_gerber_zip(
    zip_path: str | Path,
    stackup: StackupConfig | None = None,
    auto_detect_layers: bool = False,
) -> BoardIR:
    path = Path(zip_path)
    if not path.exists():
        raise FileNotFoundError(f"Gerber ZIP not found: {path}")

    tracks: list[TrackIR] = []
    pours: list[CopperPourIR] = []
    pour_polys: dict[int, Polygon] = {}
    outline: list[list[tuple[float, float]]] = []
    vias: list[ViaIR] = []
    components: list[ComponentIR] = []
    pads: list[PadIR] = []
    warnings: list[str] = []

    next_tid = 1
    next_pid = 1
    copper_layers_found: set[str] = set()

    with zipfile.ZipFile(path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            fname = info.filename
            base = Path(fname).name.lower()

            if base == "flyingprobetesting.json":
                try:
                    raw = zf.read(fname).decode("utf-8", errors="ignore")
                    data = json.loads(raw)
                    components, pads = parse_flying_probe(data)
                except Exception as exc:
                    warnings.append(f"Failed to parse FlyingProbeTesting.json: {exc}")
                continue

            if _is_drill_file(fname):
                raw = zf.read(fname).decode("utf-8", errors="ignore")
                vias.extend(parse_excellon_drill(raw, fname))
                continue

            layer = _classify_gerber_layer(fname)
            if layer is None:
                continue
            raw = zf.read(fname).decode("utf-8", errors="ignore")
            t_list, p_list, pp_map, o_list, next_tid, next_pid = parse_rs274x_with_polys(raw, layer, next_tid, next_pid)
            if layer == "outline":
                outline.extend(o_list)
            else:
                copper_layers_found.add(layer)
                tracks.extend(t_list)
                pours.extend(p_list)
                pour_polys.update(pp_map)

    vias = _deduplicate_vias(vias)

    raw_layer_count = max(2, len(copper_layers_found))
    detected_layers = raw_layer_count + 1 if (raw_layer_count > 2 and raw_layer_count % 2 == 1) else raw_layer_count
    if stackup is None:
        stackup = StackupConfig(layer_count=detected_layers)
    elif auto_detect_layers:
        stackup = stackup.model_copy(update={"layer_count": detected_layers})

    has_netlist, matched_pads = assign_nets_to_geometry(tracks, vias, pads, pours, pour_polys=pour_polys)
    if has_netlist and pads:
        if matched_pads == 0:
            warnings.append("FlyingProbeTesting.json loaded, but 0 pads aligned with copper tracks.")
    else:
        warnings.append("No FlyingProbeTesting.json found — running in Gerber-only synthetic net mode.")

    # Compute board bounds
    xs: list[float] = []
    ys: list[float] = []
    for path_pts in outline:
        for px, py in path_pts:
            xs.append(px)
            ys.append(py)
    if not xs:
        for t in tracks:
            xs.extend([t.x1, t.x2])
            ys.extend([t.y1, t.y2])
    if not xs:
        xs, ys = [0.0, 50.0], [0.0, 50.0]

    bounds = BoundsMM(
        min_x=round(min(xs), 3),
        min_y=round(min(ys), 3),
        max_x=round(max(xs), 3),
        max_y=round(max(ys), 3),
    )

    # Summarize nets
    net_map: dict[str, NetSummaryIR] = defaultdict(NetSummaryIR)
    for t in tracks:
        n = t.net or "UNASSIGNED"
        s = net_map[n]
        s.track_count += 1
        s.total_length_mm += math.hypot(t.x2 - t.x1, t.y2 - t.y1)
    for v in vias:
        if v.net:
            net_map[v.net].via_count += 1
    for p in pads:
        if p.net:
            net_map[p.net].pad_count += 1
    for pour in pours:
        if pour.net:
            net_map[pour.net].pour_count += 1
    for s in net_map.values():
        s.total_length_mm = round(s.total_length_mm, 3)

    return BoardIR(
        name=path.stem,
        source_type="gerber_zip",
        bounds_mm=bounds,
        stackup=stackup,
        outline=outline,
        components=components,
        pads=pads,
        vias=vias,
        tracks=tracks,
        copper_pours=pours,
        nets=dict(net_map),
        has_netlist_source=has_netlist,
        warnings=warnings,
    )
