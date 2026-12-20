from __future__ import annotations

import json
import math
import re
import zipfile
from collections import defaultdict, deque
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


def parse_rs274x(
    text: str,
    layer: str,
    next_track_id: int,
    next_pour_id: int,
) -> tuple[list[TrackIR], list[CopperPourIR], list[list[tuple[float, float]]], int, int]:
    """Parse an RS-274X Gerber layer into tracks, copper pour polygons, and outline polylines."""
    int_digits = 4
    dec_digits = 5
    tz_omit = False
    unit_scale = 1.0  # mm by default

    apertures: dict[str, float] = {}
    current_ap = "10"
    interp_mode = "G01"  # G01, G02, G03
    in_region = False
    region_pts: list[tuple[float, float]] = []

    section = "unknown"
    has_track_marker = "G04 Track Start*" in text or "G04 Track Start" in text

    cur_x = 0.0
    cur_y = 0.0
    tracks: list[TrackIR] = []
    pours: list[CopperPourIR] = []
    outline_paths: list[list[tuple[float, float]]] = []
    cur_outline: list[tuple[float, float]] = []

    fs_re = re.compile(r"%FS[LT][AI]X(\d)(\d)Y(\d)(\d)\*%")
    add_re = re.compile(r"%ADD(\d+)([^*]+)\*%")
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
            elif "Track Start" in line:
                section = "track"
            elif "Track End" in line:
                section = "unknown"
            continue

        if line.startswith("%"):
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
                    if isinstance(poly, Polygon) and poly.area >= 0.25:
                        simp = poly.simplify(0.05, preserve_topology=True)
                        if isinstance(simp, Polygon) and simp.area >= 0.25:
                            coords = [(round(px, 4), round(py, 4)) for px, py in simp.exterior.coords]
                            pours.append(
                                CopperPourIR(
                                    id=next_pour_id,
                                    layer=layer,
                                    net=None,
                                    polygon=coords,
                                    area_mm2=round(float(simp.area), 3),
                                )
                            )
                            next_pour_id += 1
                    elif hasattr(poly, "geoms"):
                        for g in poly.geoms:
                            if isinstance(g, Polygon) and g.area >= 0.5:
                                simp = g.simplify(0.05, preserve_topology=True)
                                if isinstance(simp, Polygon) and simp.area >= 0.5:
                                    coords = [(round(px, 4), round(py, 4)) for px, py in simp.exterior.coords]
                                    pours.append(
                                        CopperPourIR(
                                            id=next_pour_id,
                                            layer=layer,
                                            net=None,
                                            polygon=coords,
                                            area_mm2=round(float(simp.area), 3),
                                        )
                                    )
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
                allow_track = (section == "track") or (not has_track_marker and section not in ("pad", "via"))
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
            hole = float(row[pi["HOLE_SIZE"]]) * scale if "HOLE_SIZE" in pi else 0.0
            sx = float(row[pi["PAD_SIZEX"]]) * scale if "PAD_SIZEX" in pi else 0.5
            sy = float(row[pi["PAD_SIZEY"]]) * scale if "PAD_SIZEY" in pi else 0.5
            pads.append(
                PadIR(
                    pin_name=pin_name,
                    component=comp,
                    x=round(float(row[pi["PIN_X"]]) * scale, 4),
                    y=round(float(row[pi["PIN_Y"]]) * scale, 4),
                    layer=str(row[pi["LAYER"]]),
                    net=net_val,
                    size_x=round(sx, 4),
                    size_y=round(sy, 4),
                    hole_size_mm=round(hole, 4),
                    pad_type=str(row[pi["PIN_TYPE"]]) if "PIN_TYPE" in pi else "SMD",
                )
            )
        except (KeyError, IndexError, ValueError, TypeError):
            continue

    return components, pads


def _layer_matches_pad(track_layer: str, pad_layer: str) -> bool:
    pl = pad_layer.upper()
    if pl in ("ALL", "TH", "M", "MULTI"):
        return True
    if pl == "T" and track_layer == "top":
        return True
    if pl == "B" and track_layer == "bottom":
        return True
    return False


def assign_nets_to_geometry(
    tracks: list[TrackIR],
    vias: list[ViaIR],
    pads: list[PadIR],
    pours: list[CopperPourIR],
) -> tuple[bool, int]:
    """Propagate net names from pads to tracks, vias, and copper pours via spatial connectivity."""
    if not tracks:
        return False, 0

    lines = [LineString([(t.x1, t.y1), (t.x2, t.y2)]) for t in tracks]
    track_tree = STRtree(lines)

    # Track adjacency for BFS propagation
    adj: dict[int, list[int]] = defaultdict(list)
    endpoint_buckets: dict[tuple[str, int, int], list[int]] = defaultdict(list)
    grid = 0.2
    for idx, t in enumerate(tracks):
        for ex, ey in ((t.x1, t.y1), (t.x2, t.y2)):
            bx, by = int(round(ex / grid)), int(round(ey / grid))
            endpoint_buckets[(t.layer, bx, by)].append(idx)

    ep_tol = 0.14
    for idx, t in enumerate(tracks):
        for ex, ey in ((t.x1, t.y1), (t.x2, t.y2)):
            bx, by = int(round(ex / grid)), int(round(ey / grid))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for other in endpoint_buckets.get((t.layer, bx + dx, by + dy), ()):
                        if other == idx:
                            continue
                        ot = tracks[other]
                        d = min(
                            math.hypot(ex - ot.x1, ey - ot.y1),
                            math.hypot(ex - ot.x2, ey - ot.y2),
                        )
                        if d <= ep_tol + 0.25 * (t.width_mm + ot.width_mm):
                            adj[idx].append(other)

    # Connect cross-layer tracks through vias
    via_tracks: list[list[int]] = []
    for v_idx, v in enumerate(vias):
        pt = Point(v.x, v.y)
        buf = max(0.32, v.drill_mm * 0.9)
        cand = track_tree.query(pt.buffer(buf))
        touching: list[int] = []
        for ti in cand:
            ti_int = int(ti)
            if lines[ti_int].distance(pt) <= buf + tracks[ti_int].width_mm * 0.5:
                touching.append(ti_int)
        via_tracks.append(touching)
        if len(touching) > 1:
            first = touching[0]
            for other in touching[1:]:
                adj[first].append(other)
                adj[other].append(first)

    has_pads_with_nets = any(p.net for p in pads)
    matched_pad_count = 0

    if has_pads_with_nets:
        # Priority order: named nets beat auto '$...' nets
        def net_priority(n: str) -> tuple[int, str]:
            if n in ("GND", "BGND", "AGND"):
                return (0, n)
            if not n.startswith("$"):
                return (1, n)
            return (2, n)

        queue: deque[tuple[int, str]] = deque()
        # Sort pads so GND & named nets seed first
        sorted_pads = sorted(
            [p for p in pads if p.net],
            key=lambda p: net_priority(p.net or ""),
        )
        for p in sorted_pads:
            pt = Point(p.x, p.y)
            search_r = max(0.22, 0.55 * max(p.size_x, p.size_y))
            cand = track_tree.query(pt.buffer(search_r))
            pad_hit = False
            for ti in cand:
                ti_int = int(ti)
                t = tracks[ti_int]
                if not _layer_matches_pad(t.layer, p.layer):
                    continue
                if lines[ti_int].distance(pt) <= search_r + t.width_mm * 0.5:
                    pad_hit = True
                    if t.net is None:
                        t.net = p.net
                        queue.append((ti_int, p.net or ""))
            if pad_hit:
                matched_pad_count += 1

        # BFS propagation across touching tracks & vias
        while queue:
            cur_idx, net_name = queue.popleft()
            for nb in adj.get(cur_idx, ()):
                if tracks[nb].net is None:
                    tracks[nb].net = net_name
                    queue.append((nb, net_name))

        # Assign vias from touching tracks or nearest pad
        pad_pts = [Point(p.x, p.y) for p in pads if p.net]
        pad_nets = [p.net for p in pads if p.net]
        pad_tree = STRtree(pad_pts) if pad_pts else None
        for v_idx, v in enumerate(vias):
            nets_seen = [tracks[ti].net for ti in via_tracks[v_idx] if tracks[ti].net]
            if nets_seen:
                # Pick highest priority non-anonymous net
                v.net = sorted(nets_seen, key=net_priority)[0]
            elif pad_tree is not None:
                pt = Point(v.x, v.y)
                cand = pad_tree.query(pt.buffer(0.6))
                if len(cand) > 0:
                    nearest = min(cand, key=lambda idx: pad_pts[int(idx)].distance(pt))
                    if pad_pts[int(nearest)].distance(pt) <= 0.6:
                        v.net = pad_nets[int(nearest)]

        # Assign copper pours by majority vote of enclosed pads (prefer GND / BGND / power)
        for pour in pours:
            try:
                poly = Polygon(pour.polygon)
                if not poly.is_valid:
                    poly = poly.buffer(0)
            except Exception:
                continue
            counts: dict[str, int] = defaultdict(int)
            for p in pads:
                if not p.net:
                    continue
                if not _layer_matches_pad(pour.layer, p.layer):
                    continue
                if poly.contains(Point(p.x, p.y)):
                    counts[p.net] += 1
            if counts:
                # Choose dominant net; strongly favor GND/BGND if tied or large pour
                pour.net = max(
                    counts.items(),
                    key=lambda kv: (kv[1] + (3 if kv[0] in ("GND", "BGND") else 0), -net_priority(kv[0])[0]),
                )[0]
            elif pour.area_mm2 >= 15.0:
                pour.net = "GND"  # Default large unnamed pour to ground hint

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

    for pour in pours:
        if pour.area_mm2 >= 15.0:
            pour.net = "GND"
        else:
            pour.net = f"POUR_{pour.id}"

    return False, 0


def parse_gerber_zip(zip_path: str | Path, stackup: StackupConfig | None = None) -> BoardIR:
    path = Path(zip_path)
    if not path.exists():
        raise FileNotFoundError(f"Gerber ZIP not found: {path}")

    tracks: list[TrackIR] = []
    pours: list[CopperPourIR] = []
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
            t_list, p_list, o_list, next_tid, next_pid = parse_rs274x(raw, layer, next_tid, next_pid)
            if layer == "outline":
                outline.extend(o_list)
            else:
                copper_layers_found.add(layer)
                tracks.extend(t_list)
                pours.extend(p_list)

    vias = _deduplicate_vias(vias)

    if stackup is None:
        detected_layers = max(2, len(copper_layers_found))
        stackup = StackupConfig(layer_count=detected_layers)

    has_netlist, matched_pads = assign_nets_to_geometry(tracks, vias, pads, pours)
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
