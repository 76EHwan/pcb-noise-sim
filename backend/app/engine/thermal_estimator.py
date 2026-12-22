from __future__ import annotations

import math
import re
from collections import defaultdict

from app.ir.models import (
    BoardIR,
    NetBinding,
    SignalIR,
    ThermalCell,
    ThermalHotspotIR,
    ThermalSummaryIR,
)

_HIGH_RAIL_RE = re.compile(r"^(VBAT|VCC|VIN|\+?5V|5V_U|5V_D|VBUS)", re.IGNORECASE)
_LOW_RAIL_RE = re.compile(r"^(\+?3V3|3\.3V|VDD)$", re.IGNORECASE)
_SW_NET_RE = re.compile(r"^(SW_BK|FB_BK)", re.IGNORECASE)
_DRIVER_NET_RE = re.compile(r"^OUT[ABC]_", re.IGNORECASE)
_COMM_NET_RE = re.compile(r"(QSPI|SPI|SDMMC|CAN|ETH)", re.IGNORECASE)
_POWER_TRACE_RE = re.compile(r"^(\+?5V|5V_U|5V_D|VBUS_USB|\+?3V3|3\.3V|SW_BK)", re.IGNORECASE)


def _thermal_level(max_temp_c: float) -> str:
    if max_temp_c < 40.0:
        return "cool"
    if max_temp_c < 60.0:
        return "warm"
    if max_temp_c < 80.0:
        return "hot"
    return "critical"


def _via_and_copper_factor(
    cx: float,
    cy: float,
    board: BoardIR,
) -> tuple[float, int]:
    copper_um = max(17.5, board.stackup.copper_thickness_um)
    copper_mult = max(0.82, min(1.15, (35.0 / copper_um) ** 0.25))
    nearby_vias = 0
    for v in board.vias:
        if (v.x - cx) ** 2 + (v.y - cy) ** 2 <= 16.0:  # within 4.0 mm radius
            nearby_vias += 1
    via_mult = 1.0 - min(0.18, nearby_vias * 0.012)
    return copper_mult * via_mult, nearby_vias


def _estimate_mcu_power_w(signal: SignalIR) -> float:
    part_u = (signal.mcu_part or "").upper()
    sysclk_mhz = max(0.0, signal.sysclk_hz / 1e6)
    if "H7" in part_u or "F7" in part_u:
        base_w = sysclk_mhz * 0.00075 + 0.06
    elif "H5" in part_u or "F4" in part_u or "G4" in part_u:
        base_w = sysclk_mhz * 0.00055 + 0.04
    else:
        base_w = sysclk_mhz * 0.00050 + 0.04

    bus_overhead = len(signal.buses) * 0.015
    active_periph = sum(1 for p in signal.pins if p.category in ("pwm", "adc"))
    periph_overhead = min(0.12, bus_overhead + active_periph * 0.008)
    return max(0.04, min(1.2, base_w + periph_overhead))


def _mcu_theta_ja_base(signal: SignalIR, pad_count: int, is_4l_plus: bool) -> float:
    pkg_u = (signal.mcu_package or "").upper()
    if "BGA" in pkg_u or pad_count >= 80:
        return 38.0 if is_4l_plus else 54.0
    if "QFN" in pkg_u or "UFQFPN" in pkg_u:
        return 35.0 if is_4l_plus else 48.0
    return 46.0 if is_4l_plus else 62.0


def _ipc_trace_delta_t(width_mm: float, copper_um: float, current_a: float, outer: bool = True) -> float:
    w_mm = max(0.05, width_mm)
    t_mm = max(0.0175, copper_um / 1000.0)
    area_mil2 = (w_mm * t_mm) / (0.0254 * 0.0254)
    if area_mil2 <= 0.01:
        return 0.0
    k = 0.048 if outer else 0.024
    denom = k * (area_mil2 ** 0.725)
    if denom <= 1e-9:
        return 0.0
    return (current_a / denom) ** (1.0 / 0.44)


def estimate_board_thermal(
    board: BoardIR,
    signal: SignalIR,
    bindings: list[NetBinding],
    ambient_c: float = 25.0,
) -> ThermalSummaryIR:
    """Estimate steady-state component & trace temperatures from firmware load and PCB stackup."""
    is_4l_plus = board.stackup.layer_count >= 4
    pads_by_comp: dict[str, list] = defaultdict(list)
    for p in board.pads:
        pads_by_comp[p.component].append(p)

    comp_pos: dict[str, tuple[float, float]] = {}
    for c in board.components:
        comp_pos[c.name] = (c.x, c.y)
    for cname, plist in pads_by_comp.items():
        if cname not in comp_pos and plist:
            comp_pos[cname] = (
                sum(p.x for p in plist) / len(plist),
                sum(p.y for p in plist) / len(plist),
            )

    bound_fw_nets = {b.pcb_net for b in bindings if b.firmware_pin is not None}

    # Find main MCU component
    mcu_comp: str | None = None
    best_mcu_score = (-1, -1)
    for cname, plist in pads_by_comp.items():
        if not cname.upper().startswith(("U", "IC")):
            continue
        nets = {p.net for p in plist if p.net}
        fw_hits = len(nets & bound_fw_nets)
        score = (fw_hits, len(plist))
        if score > best_mcu_score:
            best_mcu_score = score
            mcu_comp = cname

    p_mcu = _estimate_mcu_power_w(signal)
    i_load_3v3 = p_mcu / 3.3 + 0.035

    hotspots: list[ThermalHotspotIR] = []

    if mcu_comp is not None and mcu_comp in comp_pos:
        mx, my = comp_pos[mcu_comp]
        mcu_pads = pads_by_comp[mcu_comp]
        base_theta = _mcu_theta_ja_base(signal, len(mcu_pads), is_4l_plus)
        mult, nearby_vias = _via_and_copper_factor(mx, my, board)
        theta_ja = base_theta * mult
        dt = p_mcu * theta_ja
        hotspots.append(
            ThermalHotspotIR(
                id=f"TH-{mcu_comp}",
                component=mcu_comp,
                role="MCU",
                x=round(mx, 3),
                y=round(my, 3),
                power_w=round(p_mcu, 3),
                theta_ja_c_per_w=round(theta_ja, 1),
                delta_t_c=round(dt, 1),
                temp_c=round(ambient_c + dt, 1),
                note=f"{signal.mcu_part} @ {signal.sysclk_hz/1e6:.0f} MHz, 인접 비아 {nearby_vias}개",
            )
        )

    # Classify remaining active/power components
    for cname, plist in sorted(pads_by_comp.items()):
        if cname == mcu_comp:
            continue
        cu = cname.upper()
        if not cu.startswith(("U", "IC", "VR", "REG", "D", "Q")):
            continue
        cx, cy = comp_pos.get(cname, (0.0, 0.0))
        nets = {p.net for p in plist if p.net}
        if not nets:
            continue

        role: str | None = None
        power_w = 0.0
        base_theta = 0.0
        note = ""

        has_sw = any(_SW_NET_RE.match(n) for n in nets)
        has_driver = any(_DRIVER_NET_RE.match(n) for n in nets)
        has_high_rail = any(_HIGH_RAIL_RE.match(n) for n in nets)
        has_low_rail = any(_LOW_RAIL_RE.match(n) for n in nets)
        has_vbus = any(n.upper().startswith("VBUS") for n in nets)
        has_5v = any(n.upper() in ("+5V", "5V", "5V_U", "5V_D") for n in nets)
        has_comm = any(_COMM_NET_RE.search(n) for n in nets)

        if has_sw and cu.startswith(("U", "IC", "VR", "REG")):
            role = "Buck"
            p_out = p_mcu + 0.15
            power_w = p_out * (1.0 - 0.86) / 0.86 + 0.08
            base_theta = 55.0 if is_4l_plus else 78.0
            note = "스위칭 벅 레귤레이터 (효율 86% 가정)"
        elif has_driver and cu.startswith(("U", "IC", "Q")):
            role = "Driver"
            power_w = 0.85
            base_theta = 36.0 if is_4l_plus else 55.0
            note = "모터/게이트 드라이버 스위칭·도통 손실 추정"
        elif has_high_rail and has_low_rail and not has_sw and cu.startswith(("U", "IC", "VR", "REG")):
            role = "LDO"
            v_in = 12.0 if any(n.upper().startswith(("VBAT", "VIN", "VCC")) for n in nets) else 5.0
            v_out = 3.3
            power_w = max(0.3, v_in - v_out) * i_load_3v3
            if len(plist) <= 6:
                base_theta = 85.0 if is_4l_plus else 125.0
            else:
                base_theta = 55.0 if is_4l_plus else 82.0
            note = f"리니어 레귤레이터 ({v_in:.1f}V→{v_out:.1f}V, {i_load_3v3*1000:.0f}mA 추정)"
        elif cu.startswith("D") and has_vbus and has_5v:
            role = "Diode"
            power_w = 0.35 * i_load_3v3
            base_theta = 95.0 if is_4l_plus else 130.0
            note = "입력 보호/쇼트키 다이오드 순방향 손실 (Vf≈0.35V)"
        elif cu.startswith(("U", "IC")) and has_low_rail and has_comm:
            role = "IC"
            power_w = 0.06
            base_theta = 65.0 if is_4l_plus else 90.0
            note = "주변 통신/메모리 IC 동작 전력 추정"

        if role is None or power_w <= 0.0:
            continue

        mult, nearby_vias = _via_and_copper_factor(cx, cy, board)
        theta_ja = base_theta * mult
        dt = power_w * theta_ja
        hotspots.append(
            ThermalHotspotIR(
                id=f"TH-{cname}",
                component=cname,
                role=role,
                x=round(cx, 3),
                y=round(cy, 3),
                power_w=round(power_w, 3),
                theta_ja_c_per_w=round(theta_ja, 1),
                delta_t_c=round(dt, 1),
                temp_c=round(ambient_c + dt, 1),
                note=f"{note}, 인접 비아 {nearby_vias}개",
            )
        )

    # Power trace Joule heating (IPC-2221/2152) — report worst bottleneck if >= 1.5 C
    i_rail = max(0.15, p_mcu / 3.3 + 0.05)
    worst_trace_dt = 0.0
    worst_trace_info: tuple[str, float, float, float, float] | None = None
    for t in board.tracks:
        if not t.net or not _POWER_TRACE_RE.match(t.net):
            continue
        seg_len = math.hypot(t.x2 - t.x1, t.y2 - t.y1)
        if seg_len < 0.25:
            continue
        outer = t.layer in ("top", "bottom")
        dt_t = _ipc_trace_delta_t(t.width_mm, board.stackup.copper_thickness_um, i_rail, outer=outer)
        if dt_t > worst_trace_dt:
            worst_trace_dt = dt_t
            worst_trace_info = (t.net, 0.5 * (t.x1 + t.x2), 0.5 * (t.y1 + t.y2), t.width_mm, dt_t)

    if worst_trace_info is not None and worst_trace_dt >= 1.5:
        tnet, tx, ty, tw, dt_t = worst_trace_info
        p_trace_est = round(max(0.005, dt_t * 0.005), 3)
        hotspots.append(
            ThermalHotspotIR(
                id=f"TH-TRACE-{tnet}",
                component=tnet,
                role="Power Trace",
                x=round(tx, 3),
                y=round(ty, 3),
                power_w=p_trace_est,
                theta_ja_c_per_w=round(dt_t / p_trace_est, 1),
                delta_t_c=round(dt_t, 1),
                temp_c=round(ambient_c + dt_t, 1),
                note=f"IPC-2221 전원 배선 발열 (폭 {tw:.2f} mm, {i_rail*1000:.0f}mA 추정)",
            )
        )

    hotspots.sort(key=lambda h: h.temp_c, reverse=True)

    # 2D Gaussian-diffused thermal map across board bounds (localized, crisp resolution)
    b = board.bounds_mm
    nx, ny = 36, 26
    dx = max(0.5, (b.max_x - b.min_x) / nx)
    dy = max(0.5, (b.max_y - b.min_y) / ny)
    board_span = max(10.0, max(b.max_x - b.min_x, b.max_y - b.min_y))
    sigma = max(2.2, board_span * (0.075 if is_4l_plus else 0.055))
    inv_2s2 = 1.0 / (2.0 * sigma * sigma)

    thermal_map: list[ThermalCell] = []
    dt_sum = 0.0
    total_cells = nx * ny
    for iy in range(ny):
        cy = b.min_y + (iy + 0.5) * dy
        for ix in range(nx):
            cx = b.min_x + (ix + 0.5) * dx
            cell_dt = 0.0
            for h in hotspots:
                d2 = (cx - h.x) ** 2 + (cy - h.y) ** 2
                if d2 > 9.0 * sigma * sigma:
                    continue
                cell_dt += h.delta_t_c * math.exp(-d2 * inv_2s2)
            dt_sum += cell_dt
            if cell_dt >= 2.0:
                thermal_map.append(
                    ThermalCell(
                        x=round(cx, 2),
                        y=round(cy, 2),
                        temp_c=round(ambient_c + cell_dt, 1),
                        delta_t_c=round(cell_dt, 1),
                        intensity=round(min(1.0, cell_dt / 60.0), 3),
                    )
                )

    max_temp_c = hotspots[0].temp_c if hotspots else ambient_c
    max_delta_t_c = round(max(0.0, max_temp_c - ambient_c), 1)
    avg_temp_c = round(ambient_c + (dt_sum / total_cells), 1) if total_cells > 0 else ambient_c
    total_power_w = round(sum(h.power_w for h in hotspots if h.role != "Power Trace"), 3)

    return ThermalSummaryIR(
        ambient_c=ambient_c,
        max_temp_c=round(max_temp_c, 1),
        avg_temp_c=avg_temp_c,
        max_delta_t_c=max_delta_t_c,
        total_power_w=total_power_w,
        level=_thermal_level(max_temp_c),  # type: ignore[arg-type]
        hotspots=hotspots,
        thermal_map=thermal_map,
        note="25°C 자연대류 기준 추정치 (MCU 클럭·전원 레일·적층 수·동박 두께·비아 방열 반영)",
    )
