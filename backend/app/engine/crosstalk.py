from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from shapely.geometry import LineString
from shapely.strtree import STRtree

from app.ir.models import BoardIR, NetBinding, NoiseFinding, StackupConfig, TrackIR


def _severity(score: float) -> str:
    if score >= 80:
        return "critical"
    if score >= 60:
        return "high"
    if score >= 35:
        return "medium"
    return "low"


def microstrip_z0(width_mm: float, h_mm: float, t_um: float, er: float) -> float:
    """Hammerstad-Jensen microstrip characteristic impedance approximation (ohms)."""
    w = max(0.05, width_mm)
    h = max(0.05, h_mm)
    u = w / h
    # Effective dielectric constant
    ee = (er + 1.0) / 2.0 + ((er - 1.0) / 2.0) * ((1.0 + 12.0 / u) ** -0.5)
    if u <= 1.0:
        z0 = (60.0 / math.sqrt(ee)) * math.log(8.0 / u + 0.25 * u)
    else:
        z0 = (120.0 * math.pi) / (math.sqrt(ee) * (u + 1.393 + 0.667 * math.log(u + 1.444)))
    return max(20.0, min(180.0, z0))


def coupled_rlc_params(
    parallel_length_mm: float,
    gap_mm: float,
    trace_width_mm: float,
    stackup: StackupConfig,
) -> dict[str, float]:
    """Compute approximate coupled microstrip L, C, Lm, Cm for a parallel segment pair."""
    h = stackup.effective_h_mm
    er = stackup.dielectric_er
    w = max(0.1, trace_width_mm)
    s = max(0.05, gap_mm)
    length_m = max(0.0005, parallel_length_mm * 1e-3)

    z0 = microstrip_z0(w, h, stackup.copper_thickness_um, er)
    ee = (er + 1.0) / 2.0 + ((er - 1.0) / 2.0) * ((1.0 + 12.0 / (w / h)) ** -0.5)
    v_prop = 2.9979e8 / math.sqrt(ee)  # m/s

    l_per_m = z0 / v_prop  # H/m
    c_per_m = 1.0 / (z0 * v_prop)  # F/m

    # Standard microstrip coupling approximation
    k_ind = 1.0 / (1.0 + (s / h) ** 2)
    k_cap = k_ind * 0.85

    l_total_nh = l_per_m * length_m * 1e9
    c_total_pf = c_per_m * length_m * 1e12
    lm_total_nh = l_total_nh * k_ind
    cm_total_pf = c_total_pf * k_cap

    return {
        "z0_ohm": round(z0, 1),
        "k_ind": round(k_ind, 3),
        "k_cap": round(k_cap, 3),
        "l_nh": round(l_total_nh, 3),
        "c_pf": round(c_total_pf, 3),
        "lm_nh": round(lm_total_nh, 3),
        "cm_pf": round(cm_total_pf, 3),
        "kb_next": round(0.25 * (k_cap + k_ind), 3),
    }


def _segment_angle_diff_deg(a: TrackIR, b: TrackIR) -> float:
    ang1 = math.degrees(math.atan2(a.y2 - a.y1, a.x2 - a.x1)) % 180.0
    ang2 = math.degrees(math.atan2(b.y2 - b.y1, b.x2 - b.x1)) % 180.0
    diff = abs(ang1 - ang2)
    return min(diff, 180.0 - diff)


def _parallel_overlap_mm(a: TrackIR, b: TrackIR) -> float:
    dx = a.x2 - a.x1
    dy = a.y2 - a.y1
    len_a = math.hypot(dx, dy)
    if len_a < 1e-4:
        return 0.0
    ux, uy = dx / len_a, dy / len_a
    # Project b endpoints onto unit vector of a
    p1 = (b.x1 - a.x1) * ux + (b.y1 - a.y1) * uy
    p2 = (b.x2 - a.x1) * ux + (b.y2 - a.y1) * uy
    lo = max(0.0, min(p1, p2))
    hi = min(len_a, max(p1, p2))
    return max(0.0, hi - lo)


def analyze_crosstalk(
    board: BoardIR,
    bindings: list[NetBinding],
    search_radius_mm: float = 1.6,
    max_findings: int = 20,
) -> list[NoiseFinding]:
    """Detect parallel aggressor-victim track pairs and compute crosstalk risk."""
    by_net: dict[str, NetBinding] = {}
    for b in bindings:
        prev = by_net.get(b.pcb_net)
        if prev is None or b.confidence > prev.confidence:
            by_net[b.pcb_net] = b

    agg_nets = {n for n, b in by_net.items() if b.role == "aggressor"}
    vic_nets = {n for n, b in by_net.items() if b.role == "victim"}

    if not agg_nets or not vic_nets:
        return []

    vic_tracks = [t for t in board.tracks if t.net in vic_nets]
    agg_tracks = [t for t in board.tracks if t.net in agg_nets]
    if not vic_tracks or not agg_tracks:
        return []

    vic_lines = [LineString([(t.x1, t.y1), (t.x2, t.y2)]) for t in vic_tracks]
    vic_tree = STRtree(vic_lines)

    # Accumulate stats per (agg_net, vic_net) pair
    pair_stats: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {
            "parallel_mm": 0.0,
            "min_gap_mm": 999.0,
            "width_sum": 0.0,
            "count": 0,
            "agg_ids": set(),
            "vic_ids": set(),
            "best_loc": (0.0, 0.0),
            "best_gap": 999.0,
            "same_layer_hits": 0,
        }
    )

    for at in agg_tracks:
        aline = LineString([(at.x1, at.y1), (at.x2, at.y2)])
        cands = vic_tree.query(aline.buffer(search_radius_mm))
        for ci in cands:
            vt = vic_tracks[int(ci)]
            if vt.net == at.net or at.net is None or vt.net is None:
                continue
            ang_diff = _segment_angle_diff_deg(at, vt)
            if ang_diff > 28.0:
                continue
            overlap = _parallel_overlap_mm(at, vt)
            if overlap < 0.25:
                continue

            center_dist = aline.distance(vic_lines[int(ci)])
            edge_gap = max(0.05, center_dist - 0.5 * (at.width_mm + vt.width_mm))
            same_layer = at.layer == vt.layer
            # Account for opposite-layer dielectric separation
            eff_gap = edge_gap if same_layer else math.hypot(edge_gap, board.stackup.effective_h_mm)
            if eff_gap > search_radius_mm:
                continue

            key = (at.net, vt.net)
            st = pair_stats[key]
            st["parallel_mm"] += overlap
            st["width_sum"] += 0.5 * (at.width_mm + vt.width_mm)
            st["count"] += 1
            if same_layer:
                st["same_layer_hits"] += 1
            st["agg_ids"].add(at.id)
            st["vic_ids"].add(vt.id)
            if eff_gap < st["min_gap_mm"]:
                st["min_gap_mm"] = eff_gap
            if eff_gap < st["best_gap"]:
                st["best_gap"] = eff_gap
                st["best_loc"] = (
                    round(0.25 * (at.x1 + at.x2 + vt.x1 + vt.x2), 3),
                    round(0.25 * (at.y1 + at.y2 + vt.y1 + vt.y2), 3),
                )

    findings: list[NoiseFinding] = []
    for (agg_net, vic_net), st in pair_stats.items():
        par_len = st["parallel_mm"]
        if par_len < 0.8:
            continue
        gap = st["min_gap_mm"]
        avg_w = st["width_sum"] / max(1, st["count"])
        agg_b = by_net[agg_net]
        vic_b = by_net[vic_net]

        rlc = coupled_rlc_params(par_len, gap, avg_w, board.stackup)
        tr_ns = max(1.0, agg_b.rise_time_ns)
        v_swing = agg_b.v_swing_v
        freq = agg_b.freq_hz or 100e3

        # Analytical NEXT estimate (mV) scaled by rise-time saturation
        # t_d ~ 6.5 ps/mm * par_len
        td_ns = 0.0065 * par_len
        sat = min(1.0, (2.0 * td_ns) / tr_ns)
        est_next_mv = max(1.0, v_swing * 1000.0 * rlc["kb_next"] * max(0.08, sat))

        # Risk score (0..100) weighted by victim sensitivity & switching speed
        sens_mult = 1.35 if vic_b.category in ("adc", "analog") else 1.0
        freq_mult = 1.0 + min(0.6, math.log10(max(1e3, freq) / 1e3) * 0.15)
        raw_score = (par_len / 6.0) * 28.0 + (0.6 / max(0.12, gap)) * 18.0 + (est_next_mv / 120.0) * 30.0
        score = round(min(100.0, raw_score * sens_mult * freq_mult), 1)

        if score < 18.0:
            continue

        layer_note = "동일 레이어" if st["same_layer_hits"] > 0 else "반대 레이어(상하 결합)"
        agg_lbl = agg_b.firmware_label or agg_net
        vic_lbl = vic_b.firmware_label or vic_net

        rec = (
            f"1) 펌웨어: {agg_lbl}의 GPIO 슬루레이트를 낮춰(예: GPIO_SPEED_FREQ_LOW/MEDIUM) 상승 시간을 늘리세요. "
            f"2) 레이아웃: {agg_net}와 {vic_net} 간격을 {max(0.6, 3*board.stackup.effective_h_mm):.2f} mm 이상 띄우거나 비아 스티칭된 GND 가드 트레이스를 삽입하세요."
        )
        if vic_b.category == "adc":
            rec += " 3) ADC: 샘플링 시간을 늘리거나 공격 신호의 스위칭 에지를 피해 변환을 트리거하세요."

        findings.append(
            NoiseFinding(
                id=f"XT-{agg_net}-{vic_net}",
                domain="crosstalk",
                severity=_severity(score),  # type: ignore[arg-type]
                score=score,
                title=f"크로스토크: {agg_net} → {vic_net} ({par_len:.1f} mm 평행)",
                summary=(
                    f"{agg_lbl} ({agg_b.category}, {freq/1e3:.0f} kHz, {v_swing:.1f}V, tr={tr_ns:.1f}ns) 신호선이 "
                    f"민감한 {vic_lbl} ({vic_b.category}) 신호선과 최소 간격 {gap:.2f} mm로 "
                    f"{par_len:.1f} mm 나란히 배선되어 있습니다 ({layer_note})."
                ),
                nets=[agg_net, vic_net],
                location_mm=st["best_loc"],
                highlight_track_ids=sorted(st["agg_ids"] | st["vic_ids"]),
                aggressor_track_ids=sorted(st["agg_ids"]),
                victim_track_ids=sorted(st["vic_ids"]),
                metrics={
                    "aggressor_net": agg_net,
                    "victim_net": vic_net,
                    "parallel_length_mm": round(par_len, 2),
                    "min_gap_mm": round(gap, 3),
                    "freq_hz": freq,
                    "rise_time_ns": tr_ns,
                    "v_swing_v": v_swing,
                    "est_next_mv": round(est_next_mv, 1),
                    **rlc,
                },
                recommendation=rec,
            )
        )

    findings.sort(key=lambda f: f.score, reverse=True)
    return findings[:max_findings]
