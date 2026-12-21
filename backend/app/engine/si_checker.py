from __future__ import annotations

import math

from app.engine.crosstalk import microstrip_z0
from app.ir.models import BoardIR, NetBinding, NoiseFinding, SignalIR


def _severity(score: float) -> str:
    if score >= 80:
        return "critical"
    if score >= 60:
        return "high"
    if score >= 35:
        return "medium"
    return "low"


def analyze_si(
    board: BoardIR,
    signal: SignalIR,
    bindings: list[NetBinding],
) -> list[NoiseFinding]:
    """Analyze Signal Integrity: bus length skew, via transitions, and impedance on high-speed buses."""
    pin_to_net = {b.firmware_pin.upper(): b.pcb_net for b in bindings if b.firmware_pin}
    tracks_by_net: dict[str, list] = {}
    for t in board.tracks:
        if t.net:
            tracks_by_net.setdefault(t.net, []).append(t)

    findings: list[NoiseFinding] = []

    for bus in signal.buses:
        if bus.kind not in ("SDMMC", "SPI", "USB"):
            continue
        freq = bus.freq_hz or 1e6
        if freq < 1e6 and bus.kind == "SPI":
            continue

        mapped_nets: list[tuple[str, str, float, int, float]] = []  # (pin, net, len_mm, vias, avg_w)
        all_tids: list[int] = []
        loc = (0.0, 0.0)
        for pin in bus.pins:
            net = pin_to_net.get(pin.upper())
            if not net:
                continue
            net_sum = board.nets.get(net)
            length_mm = net_sum.total_length_mm if net_sum else 0.0
            vias = net_sum.via_count if net_sum else 0
            tlist = tracks_by_net.get(net, [])
            avg_w = sum(t.width_mm for t in tlist) / max(1, len(tlist)) if tlist else 0.2
            all_tids.extend(t.id for t in tlist)
            if tlist and loc == (0.0, 0.0):
                t0 = tlist[0]
                loc = (round(0.5 * (t0.x1 + t0.x2), 3), round(0.5 * (t0.y1 + t0.y2), 3))
            mapped_nets.append((pin, net, length_mm, vias, avg_w))

        if len(mapped_nets) < 2:
            continue

        lengths = [m[2] for m in mapped_nets if m[2] > 0.1]
        if len(lengths) < 2:
            continue

        min_l = min(lengths)
        max_l = max(lengths)
        skew_mm = max_l - min_l
        skew_ps = skew_mm * 6.5  # FR4 microstrip ~6.5 ps/mm
        max_vias = max(m[3] for m in mapped_nets)
        avg_w = sum(m[4] for m in mapped_nets) / len(mapped_nets)
        z0 = microstrip_z0(avg_w, board.stackup.effective_h_mm, board.stackup.copper_thickness_um, board.stackup.dielectric_er)

        # Skew threshold depends on bus speed
        skew_warn_mm = 3.0 if bus.kind == "USB" else (5.0 if freq >= 20e6 else 12.0)
        score = 0.0
        if skew_mm > skew_warn_mm:
            score += min(55.0, (skew_mm / skew_warn_mm) * 28.0)
        else:
            score += (skew_mm / skew_warn_mm) * 18.0
        if max_vias >= 2:
            score += min(25.0, (max_vias - 1) * 10.0)
        if z0 > 85.0 or z0 < 35.0:
            score += 18.0
        if freq >= 20e6:
            score += 12.0
        score = round(min(100.0, score), 1)

        if score < 25.0:
            continue

        detail = ", ".join(f"{net}:{l:.1f}mm({v}비아)" for _, net, l, v, _ in mapped_nets)
        rec_parts: list[str] = []
        if skew_mm > skew_warn_mm:
            rec_parts.append(
                f"{bus.name} 배선 길이 편차({skew_mm:.1f} mm)를 {skew_warn_mm:.1f} mm 이내로 맞추세요 "
                "(짧은 선에 서펜타인 등길이 패턴 적용)."
            )
        else:
            rec_parts.append(f"{bus.name} 배선 길이 편차({skew_mm:.1f} mm)는 허용 범위({skew_warn_mm:.1f} mm 이내)입니다.")
        if max_vias >= 2:
            rec_parts.append("신호선당 비아 수를 1개 이하로 줄이세요.")
        if z0 > 85.0 or z0 < 35.0:
            target_z = "90Ω 차동" if bus.kind == "USB" else "50Ω 단일"
            lumped_note = " (단, 짧은 배선·저속 클럭 구간이라 실동작 영향은 낮음)" if (max_l < 25.0 and freq < 15e6) else ""
            rec_parts.append(f"목표 임피던스({target_z})를 확인하세요 (추정 Z0 ≈ {z0:.0f}Ω){lumped_note}.")
        if freq >= 20e6:
            rec_parts.append(f"링잉 발생 시 {bus.name} 클럭 분주비 또는 GPIO 속도를 낮추는 것을 권장합니다.")
        rec = " ".join(rec_parts)

        findings.append(
            NoiseFinding(
                id=f"SI-{bus.name}",
                domain="si",
                severity=_severity(score),  # type: ignore[arg-type]
                score=score,
                title=f"SI {bus.name}: 길이 편차 {skew_mm:.1f} mm ({skew_ps:.0f} ps), Z0≈{z0:.0f}Ω",
                summary=(
                    f"{bus.name} ({freq/1e6:.1f} MHz, 배선 {len(mapped_nets)}개)에서 "
                    f"버스 내 길이 편차 {skew_mm:.1f} mm 및 최대 {max_vias}개의 비아가 감지되었습니다. [{detail}]"
                ),
                nets=[m[1] for m in mapped_nets],
                location_mm=loc,
                highlight_track_ids=sorted(set(all_tids)),
                metrics={
                    "bus": bus.name,
                    "freq_hz": freq,
                    "skew_mm": round(skew_mm, 2),
                    "skew_ps": round(skew_ps, 1),
                    "min_len_mm": round(min_l, 2),
                    "max_len_mm": round(max_l, 2),
                    "max_vias": max_vias,
                    "est_z0_ohm": round(z0, 1),
                },
                recommendation=rec,
            )
        )

    findings.sort(key=lambda f: f.score, reverse=True)
    return findings
