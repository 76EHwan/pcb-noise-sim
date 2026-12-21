from __future__ import annotations

import math
from collections import defaultdict

from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

from app.ir.models import BoardIR, HeatmapCell, NetBinding, NoiseFinding

_GND_NETS = {"GND", "BGND", "AGND", "PGND", "DGND"}


def _severity(score: float) -> str:
    if score >= 80:
        return "critical"
    if score >= 60:
        return "high"
    if score >= 35:
        return "medium"
    return "low"


def analyze_emi(
    board: BoardIR,
    bindings: list[NetBinding],
    all_other_findings: list[NoiseFinding],
) -> tuple[list[NoiseFinding], list[HeatmapCell]]:
    """Detect missing opposite-layer GND reference planes under high-speed/switching nets and build 2D risk heatmap."""
    by_net = {b.pcb_net: b for b in bindings}
    agg_nets = {
        n
        for n, b in by_net.items()
        if b.role == "aggressor" or b.category in ("switching", "high_speed_comm", "pwm", "clock")
    }

    # Build GND copper union per layer
    gnd_union_by_layer: dict[str, object] = {}
    layer_polys: dict[str, list[Polygon]] = defaultdict(list)
    for pour in board.copper_pours:
        if pour.net in _GND_NETS:
            try:
                poly = Polygon(pour.polygon)
                if not poly.is_valid:
                    poly = poly.buffer(0)
                if poly.area >= 0.5:
                    layer_polys[pour.layer].append(poly)
            except Exception:
                continue

    for lyr, plist in layer_polys.items():
        try:
            gnd_union_by_layer[lyr] = unary_union(plist)
        except Exception:
            pass

    def _inner_index(lyr: str) -> int:
        return int(lyr[5:]) if lyr.startswith("inner") and lyr[5:].isdigit() else 999

    inner_gnd_layers = sorted(
        [lyr for lyr in gnd_union_by_layer if lyr.startswith("inner")],
        key=_inner_index,
    )

    def _opposite_layer(lyr: str) -> str | None:
        if board.stackup.layer_count >= 4:
            if lyr == "top":
                for cand in inner_gnd_layers:
                    if cand in gnd_union_by_layer:
                        return cand
                return "bottom" if "bottom" in gnd_union_by_layer else None
            if lyr == "bottom":
                for cand in reversed(inner_gnd_layers):
                    if cand in gnd_union_by_layer:
                        return cand
                return "top" if "top" in gnd_union_by_layer else None
            if lyr.startswith("inner"):
                idx = _inner_index(lyr)
                adj = sorted(
                    [c for c in gnd_union_by_layer if c != lyr],
                    key=lambda c: abs((0 if c == "top" else (board.stackup.layer_count - 1 if c == "bottom" else _inner_index(c))) - idx),
                )
                return adj[0] if adj else None
            return None
        if lyr == "top":
            return "bottom" if "bottom" in gnd_union_by_layer else None
        if lyr == "bottom":
            return "top" if "top" in gnd_union_by_layer else None
        return None

    # Measure ref-plane coverage per aggressor net
    net_total: dict[str, float] = defaultdict(float)
    net_uncovered: dict[str, float] = defaultdict(float)
    net_gap_ids: dict[str, list[int]] = defaultdict(list)
    net_worst_loc: dict[str, tuple[float, float]] = {}

    for t in board.tracks:
        if t.net not in agg_nets:
            continue
        seg_len = math.hypot(t.x2 - t.x1, t.y2 - t.y1)
        if seg_len < 0.2:
            continue
        net_total[t.net] += seg_len
        opp = _opposite_layer(t.layer)
        if opp is None:
            net_uncovered[t.net] += seg_len
            net_gap_ids[t.net].append(t.id)
            net_worst_loc.setdefault(t.net, (round(0.5 * (t.x1 + t.x2), 3), round(0.5 * (t.y1 + t.y2), 3)))
            continue
        ref = gnd_union_by_layer[opp]
        seg = LineString([(t.x1, t.y1), (t.x2, t.y2)])
        try:
            covered_len = ref.intersection(seg).length  # type: ignore[attr-defined]
        except Exception:
            covered_len = seg_len
        uncov = max(0.0, seg_len - covered_len)
        if uncov > 0.25:
            net_uncovered[t.net] += uncov
            net_gap_ids[t.net].append(t.id)
            net_worst_loc.setdefault(t.net, (round(0.5 * (t.x1 + t.x2), 3), round(0.5 * (t.y1 + t.y2), 3)))

    findings: list[NoiseFinding] = []
    for net, total_len in net_total.items():
        if total_len < 2.0:
            continue
        uncov = net_uncovered.get(net, 0.0)
        gap_ratio = uncov / max(0.1, total_len)
        if uncov < 1.2 or gap_ratio < 0.12:
            continue
        b = by_net[net]
        freq = b.freq_hz or 100e3
        # Radiation proxy: length * sqrt(f/1MHz) * gap penalty
        rad_factor = total_len * math.sqrt(max(0.025, freq / 1e6)) * (0.4 + 1.8 * gap_ratio)
        if gap_ratio < 0.25 and rad_factor < 12.0:
            continue
        score = round(min(96.0, 22.0 + gap_ratio * 48.0 + min(30.0, rad_factor * 0.9)), 1)
        if score < 32.0:
            continue

        loc = net_worst_loc.get(net, (0.0, 0.0))
        findings.append(
            NoiseFinding(
                id=f"EMI-REF-{net}",
                domain="emi",
                severity=_severity(score),  # type: ignore[arg-type]
                score=score,
                title=f"EMI 귀환 경로: {net} (기준 GND {gap_ratio*100:.0f}% 누락)",
                summary=(
                    f"{net} ({b.category}, {freq/1e3:.0f} kHz, 총 {total_len:.1f} mm) 배선 중 "
                    f"{uncov:.1f} mm 구간의 반대편 레이어에 GND 기준면이 없거나 단절되어 고주파 귀환 루프 면적이 커집니다."
                ),
                nets=[net],
                location_mm=loc,
                highlight_track_ids=sorted(net_gap_ids.get(net, [])),
                aggressor_track_ids=sorted(net_gap_ids.get(net, [])),
                metrics={
                    "net": net,
                    "freq_hz": freq,
                    "total_length_mm": round(total_len, 2),
                    "uncovered_mm": round(uncov, 2),
                    "gap_ratio": round(gap_ratio, 3),
                    "radiation_index": round(rad_factor, 2),
                },
                recommendation=(
                    "해당 트레이스 아래에 연속된 GND 동박을 복구하세요(가능하면 전용 GND 플레인이 있는 4층 적층 권장). "
                    "레이어 전환 부근에 GND 스티칭 비아를 추가하고 근접장 H-프로브와 스펙트럼 애널라이저로 핫스팟을 확인하세요."
                ),
            )
        )

    findings.sort(key=lambda f: f.score, reverse=True)
    emi_findings = findings[:12]

    # Build 2D spatial noise risk heatmap from all findings
    b = board.bounds_mm
    nx, ny = 24, 18
    dx = max(0.5, (b.max_x - b.min_x) / nx)
    dy = max(0.5, (b.max_y - b.min_y) / ny)
    combined = list(all_other_findings) + emi_findings

    cells: list[HeatmapCell] = []
    if combined:
        raw_grid = [[0.0] * nx for _ in range(ny)]
        dom_grid: list[list[dict[str, float]]] = [[defaultdict(float) for _ in range(nx)] for _ in range(ny)]
        sigma = max(2.2, 0.08 * max(b.max_x - b.min_x, b.max_y - b.min_y))
        inv_2s2 = 1.0 / (2.0 * sigma * sigma)

        for f in combined:
            if f.id == "PI-GND-SPLIT":
                continue
            fx, fy = f.location_mm
            weight = f.score / 100.0
            for iy in range(ny):
                cy = b.min_y + (iy + 0.5) * dy
                for ix in range(nx):
                    cx = b.min_x + (ix + 0.5) * dx
                    d2 = (cx - fx) ** 2 + (cy - fy) ** 2
                    if d2 > 9.0 * sigma * sigma:
                        continue
                    contrib = weight * math.exp(-d2 * inv_2s2)
                    raw_grid[iy][ix] += contrib
                    dom_grid[iy][ix][f.domain] += contrib

        peak = max((v for row in raw_grid for v in row), default=0.0)
        if peak > 1e-6:
            for iy in range(ny):
                cy = b.min_y + (iy + 0.5) * dy
                for ix in range(nx):
                    norm = raw_grid[iy][ix] / peak
                    if norm < 0.14:
                        continue
                    dom = max(dom_grid[iy][ix].items(), key=lambda kv: kv[1])[0]
                    cells.append(
                        HeatmapCell(
                            x=round(b.min_x + (ix + 0.5) * dx, 2),
                            y=round(cy, 2),
                            intensity=round(min(1.0, norm), 3),
                            dominant_domain=dom,  # type: ignore[arg-type]
                        )
                    )

    return emi_findings, cells
