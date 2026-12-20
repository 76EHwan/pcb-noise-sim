from __future__ import annotations

import math

from shapely.geometry import LineString
from shapely.strtree import STRtree

from app.ir.models import BoardIR, NetBinding, NoiseFinding

_GND_NETS = {"GND", "BGND", "AGND", "PGND", "DGND"}
_PWR_NETS = {"3V3", "5V_D", "5V_U", "5V", "VCC", "VBAT", "VDD", "AVDD", "AVDDL", "AVDDR", "VREF"}


def _severity(score: float) -> str:
    if score >= 80:
        return "critical"
    if score >= 60:
        return "high"
    if score >= 35:
        return "medium"
    return "low"


def analyze_pi(board: BoardIR, bindings: list[NetBinding]) -> list[NoiseFinding]:
    """Analyze Power Integrity: decoupling cap loop distance, SW-node proximity, and GND domain splits."""
    findings: list[NoiseFinding] = []
    tracks_by_net: dict[str, list] = {}
    for t in board.tracks:
        if t.net:
            tracks_by_net.setdefault(t.net, []).append(t)

    # 1. Decoupling capacitor distance to IC power pins
    pads_by_comp: dict[str, list] = {}
    for p in board.pads:
        pads_by_comp.setdefault(p.component, []).append(p)

    decap_comps: list[tuple[str, str, float, float]] = []  # (comp, pwr_net, x, y)
    for comp, plist in pads_by_comp.items():
        if not comp.upper().startswith("C"):
            continue
        nets = {p.net for p in plist if p.net}
        gnd_hit = nets & _GND_NETS
        pwr_hit = [n for n in nets if n in _PWR_NETS or (n.startswith(("3V", "5V", "VCC", "VBAT", "AVDD")))]
        if gnd_hit and pwr_hit:
            cx = sum(p.x for p in plist) / len(plist)
            cy = sum(p.y for p in plist) / len(plist)
            decap_comps.append((comp, pwr_hit[0], cx, cy))

    for comp, plist in pads_by_comp.items():
        if not comp.upper().startswith(("U", "IC")):
            continue
        for p in plist:
            if not p.net or p.net not in _PWR_NETS:
                continue
            same_rail = [d for d in decap_comps if d[1] == p.net]
            if not same_rail:
                continue
            nearest = min(same_rail, key=lambda d: math.hypot(d[2] - p.x, d[3] - p.y))
            dist_mm = math.hypot(nearest[2] - p.x, nearest[3] - p.y)
            l_mount_nh = dist_mm * 0.8  # ~0.8 nH/mm loop inductance estimate
            if dist_mm >= 5.0:
                score = round(min(92.0, 28.0 + dist_mm * 4.5), 1)
                findings.append(
                    NoiseFinding(
                        id=f"PI-DECAP-{comp}-{p.pin_name}",
                        domain="pi",
                        severity=_severity(score),  # type: ignore[arg-type]
                        score=score,
                        title=f"PI 디커플링: {comp} ({p.net}) 커패시터 거리 {dist_mm:.1f} mm",
                        summary=(
                            f"{p.net} 전원용 가장 가까운 디커플링 커패시터({nearest[0]})가 {p.pin_name}에서 "
                            f"{dist_mm:.1f} mm 떨어져 있습니다 (추정 기생 인덕턴스 {l_mount_nh:.1f} nH). 고주파 리플 억제 성능이 저하됩니다."
                        ),
                        nets=[p.net, "GND"],
                        location_mm=(round(p.x, 3), round(p.y, 3)),
                        highlight_track_ids=[t.id for t in tracks_by_net.get(p.net, [])[:30]],
                        metrics={
                            "ic": comp,
                            "ic_pin": p.pin_name,
                            "rail": p.net,
                            "nearest_cap": nearest[0],
                            "distance_mm": round(dist_mm, 2),
                            "est_inductance_nh": round(l_mount_nh, 2),
                        },
                        recommendation=(
                            f"100 nF X7R(0402/0603) 세라믹 커패시터를 {p.pin_name}에서 2.0 mm 이내에 배치하고 "
                            "GND 플레인으로 짧은 직결 비아를 추가하세요."
                        ),
                    )
                )

    # Deduplicate excessive decap findings per IC+rail (keep worst 1 per IC+rail)
    best_decap: dict[tuple[str, str], NoiseFinding] = {}
    other_findings: list[NoiseFinding] = []
    for f in findings:
        if f.id.startswith("PI-DECAP-"):
            key = (f.metrics["ic"], f.metrics["rail"])
            if key not in best_decap or f.score > best_decap[key].score:
                best_decap[key] = f
        else:
            other_findings.append(f)
    findings = other_findings + list(best_decap.values())

    # 2. Switching node (SW_BK_*, OUT*_*, CP*) proximity to analog feedback / VREF / AVDD
    sw_tracks = [
        t for t in board.tracks if t.net and (t.net.startswith("SW_BK") or t.net.startswith(("OUTA_", "OUTB_", "OUTC_")))
    ]
    sens_tracks = [
        t
        for t in board.tracks
        if t.net and (t.net.startswith(("FB_BK", "AVDD", "VREF", "SOA_", "SOB_", "SOC_", "ADC_")))
    ]
    if sw_tracks and sens_tracks:
        sens_lines = [LineString([(t.x1, t.y1), (t.x2, t.y2)]) for t in sens_tracks]
        sens_tree = STRtree(sens_lines)
        seen_pairs: dict[tuple[str, str], tuple[float, tuple[float, float], list[int], list[int]]] = {}
        for st in sw_tracks:
            sline = LineString([(st.x1, st.y1), (st.x2, st.y2)])
            for ci in sens_tree.query(sline.buffer(2.5)):
                vt = sens_tracks[int(ci)]
                if not st.net or not vt.net:
                    continue
                d = sline.distance(sens_lines[int(ci)])
                key = (st.net, vt.net)
                prev = seen_pairs.get(key)
                if prev is None or d < prev[0]:
                    loc = (round(0.5 * (st.x1 + st.x2), 3), round(0.5 * (st.y1 + st.y2), 3))
                    seen_pairs[key] = (d, loc, [st.id], [vt.id])
                else:
                    prev[2].append(st.id)
                    prev[3].append(vt.id)

        for (sw_net, sens_net), (dist_mm, loc, agg_ids, vic_ids) in seen_pairs.items():
            if dist_mm > 2.2:
                continue
            is_fb = sens_net.startswith("FB_BK")
            base = 65.0 if is_fb else 48.0
            score = round(min(98.0, base + (2.2 - dist_mm) * 18.0), 1)
            findings.append(
                NoiseFinding(
                    id=f"PI-SW-{sw_net}-{sens_net}",
                    domain="pi",
                    severity=_severity(score),  # type: ignore[arg-type]
                    score=score,
                    title=f"PI 스위칭 노이즈 결합: {sw_net} ↔ {sens_net} ({dist_mm:.2f} mm)",
                    summary=(
                        f"고-dv/dt 스위칭 넷 {sw_net}가 민감한 전원/아날로그 넷 {sens_net}와 "
                        f"{dist_mm:.2f} mm 이내로 지나가 리플 유입 및 제어 지터 위험이 있습니다."
                    ),
                    nets=[sw_net, sens_net],
                    location_mm=loc,
                    highlight_track_ids=sorted(set(agg_ids + vic_ids)),
                    aggressor_track_ids=sorted(set(agg_ids)),
                    victim_track_ids=sorted(set(vic_ids)),
                    metrics={
                        "switching_net": sw_net,
                        "sensitive_net": sens_net,
                        "min_distance_mm": round(dist_mm, 3),
                    },
                    recommendation=(
                        f"{sw_net} 동박 면적을 최소화하여 방사 dv/dt를 줄이고, {sens_net} 배선을 인덕터·스위칭 노드에서 떨어뜨려 "
                        "GND 차폐 뒤로 우회시키세요. 벅 출력 리플은 짧은 그라운드 스프링 팁으로 실측 확인하세요."
                    ),
                )
            )

    # 3. Multiple ground domain notice (GND vs BGND)
    gnd_domains = sorted({n for n in board.nets.keys() if n in _GND_NETS})
    if len(gnd_domains) >= 2:
        findings.append(
            NoiseFinding(
                id="PI-GND-SPLIT",
                domain="pi",
                severity="medium",
                score=48.0,
                title=f"다중 GND 도메인 감지 ({', '.join(gnd_domains)})",
                summary=(
                    f"보드에 분리된 접지 도메인({', '.join(gnd_domains)})이 존재합니다. "
                    "저인덕턴스 단일점 브리지 없이 신호나 스위칭 귀환 전류가 경계를 가로지르면 그라운드 바운스와 공통모드 EMI가 커집니다."
                ),
                nets=gnd_domains,
                location_mm=(
                    round(0.5 * (board.bounds_mm.min_x + board.bounds_mm.max_x), 3),
                    round(0.5 * (board.bounds_mm.min_y + board.bounds_mm.max_y), 3),
                ),
                metrics={"ground_domains": gnd_domains},
                recommendation=(
                    "전원/아날로그 GND 도메인 간 단일점(스타) 연결 또는 넷타이 연결을 확인하고 고속 신호선이 분리 경계를 넘지 않게 배치하세요."
                ),
            )
        )

    findings.sort(key=lambda f: f.score, reverse=True)
    return findings[:15]
