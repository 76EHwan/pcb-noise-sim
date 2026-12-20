from __future__ import annotations

import re

from app.ir.models import BoardIR, NetBinding, PinSignal, SignalIR

_STRIP_PREFIXES = ("MTR_", "PWR_", "SENSOR_", "BLU_", "LCD_", "ENC_", "WS2812_", "DVP_")


def _port_shorthand(pin: str) -> str | None:
    """Convert STM32 pin 'PA0' -> 'A0', 'PC12' -> 'C12', 'PC2_C' -> 'C2'."""
    m = re.match(r"^P([A-K])(\d+)(?:_C)?$", pin.upper())
    if not m:
        return None
    return f"{m.group(1)}{m.group(2)}"


def _normalize_label(label: str) -> str:
    u = label.upper().strip()
    for pfx in _STRIP_PREFIXES:
        if u.startswith(pfx):
            u = u[len(pfx) :]
    return u


def _classify_board_net(net_name: str) -> tuple[str, str, float | None, float, float, str] | None:
    """Classify board-level power/motor/analog nets not directly on MCU pins.

    Returns (role, category, freq_hz, rise_time_ns, v_swing_v, reason) or None.
    """
    u = net_name.upper()
    if u in ("GND", "BGND", "AGND", "PGND", "DGND"):
        return ("ground", "ground", None, 10.0, 0.0, "Ground reference net")
    if re.match(r"^(VBAT|VCC|3V3|5V_D|5V_U|5V|3\.3V|VDD|VIN)", u):
        v = 12.0 if u in ("VBAT", "VCC", "VIN") else (5.0 if u.startswith("5V") else 3.3)
        return ("power", "power", None, 10.0, v, "Power distribution rail")
    if u.startswith("SW_BK"):
        return ("aggressor", "switching", 500e3, 4.0, 12.0, "Buck converter switching node (high dv/dt)")
    if re.match(r"^OUT[ABC]_", u):
        return ("aggressor", "switching", 25e3, 6.0, 12.0, "BLDC 3-phase power output (high di/dt)")
    if re.match(r"^CP[HL]?_", u):
        return ("aggressor", "switching", 100e3, 5.0, 12.0, "Gate driver charge-pump switching net")
    if u.startswith("FB_BK"):
        return ("victim", "analog", None, 10.0, 1.2, "Buck feedback node (very high impedance/sensitive)")
    if re.match(r"^SO[ABC]_", u):
        return ("victim", "adc", None, 10.0, 3.3, "Motor shunt current-sense amplifier output")
    if u.startswith("ADC_"):
        return ("victim", "adc", None, 10.0, 3.3, "Analog ADC sense net")
    if u in ("VREF", "AVDD", "AVDDL", "AVDDR", "VDDA"):
        return ("victim", "analog", None, 10.0, 3.3, "Precision analog reference/supply")
    if u.startswith("SCLK_") or u.startswith("SDI_") or u.startswith("SDO_"):
        return ("aggressor", "high_speed_comm", 5e6, 3.0, 3.3, "Gate driver SPI bus")
    if u.startswith("NFAULT_") or u.startswith("CS_"):
        return ("control", "gpio", None, 5.0, 3.3, "Driver control/fault net")
    if u == "NRST":
        return ("victim", "gpio", None, 10.0, 3.3, "MCU reset line (glitch sensitive)")
    return None


def match_signals_to_board(
    board: BoardIR,
    signal: SignalIR,
    user_overrides: dict[str, str] | None = None,
) -> tuple[list[NetBinding], list[PinSignal]]:
    """Deterministically bind STM32 pins and board-level nets to PCB net names."""
    overrides = {k.upper(): v for k, v in (user_overrides or {}).items()}
    pcb_nets = {n for n in board.nets.keys() if n != "UNASSIGNED"}
    pcb_nets_upper = {n.upper(): n for n in pcb_nets}

    bindings: list[NetBinding] = []
    unmatched: list[PinSignal] = []
    bound_pcb_nets: set[str] = set()

    for p in signal.pins:
        p_up = p.pin.upper()
        matched_net: str | None = None
        source = "exact"
        conf = 1.0
        reason = ""

        # 0. User override
        if p_up in overrides and overrides[p_up] in pcb_nets:
            matched_net = overrides[p_up]
            source = "user"
            conf = 1.0
            reason = "User manual binding"

        # 1. Exact STM32 pin name match (e.g. PA0 == PA0)
        if matched_net is None and p_up in pcb_nets_upper:
            matched_net = pcb_nets_upper[p_up]
            source = "exact"
            conf = 1.0
            reason = f"Exact pin name match ({p.pin})"

        # 2. STM32 port shorthand (e.g. PA0 -> A0, PC2_C -> C2)
        if matched_net is None:
            short = _port_shorthand(p.pin)
            if short and short in pcb_nets_upper:
                matched_net = pcb_nets_upper[short]
                source = "exact"
                conf = 0.96
                reason = f"STM32 port shorthand ({p.pin} -> {matched_net})"

        # 3. Exact GPIO label match
        if matched_net is None and p.label:
            lbl_up = p.label.upper()
            if lbl_up in pcb_nets_upper:
                matched_net = pcb_nets_upper[lbl_up]
                source = "exact"
                conf = 0.95
                reason = f"GPIO label match ({p.label})"

        # 4. Normalized label match (strip MTR_/PWR_/SENSOR_ prefixes)
        if matched_net is None and p.label:
            norm = _normalize_label(p.label)
            if norm and norm in pcb_nets_upper:
                matched_net = pcb_nets_upper[norm]
                source = "heuristic"
                conf = 0.85
                reason = f"Normalized label match ({p.label} -> {matched_net})"
            elif norm:
                # Substring token check for strong unique match
                hits = [
                    orig
                    for up, orig in pcb_nets_upper.items()
                    if not orig.startswith("$") and not up.startswith("NET_") and (norm == up or (len(norm) >= 4 and norm in up))
                ]
                if len(hits) == 1:
                    matched_net = hits[0]
                    source = "heuristic"
                    conf = 0.72
                    reason = f"Partial label token match ({p.label} -> {matched_net})"

        if matched_net is not None:
            v_swing = 3.3
            bindings.append(
                NetBinding(
                    firmware_pin=p.pin,
                    firmware_label=p.label or p.signal,
                    pcb_net=matched_net,
                    confidence=conf,
                    source=source,  # type: ignore[arg-type]
                    role=p.role,
                    category=p.category,
                    freq_hz=p.freq_hz,
                    rise_time_ns=p.rise_time_ns,
                    v_swing_v=v_swing,
                    reason=reason,
                )
            )
            bound_pcb_nets.add(matched_net)
        else:
            unmatched.append(p)

    # Add board-level power/motor/analog nets not directly tied to MCU pins
    for net_name in sorted(pcb_nets):
        if net_name in bound_pcb_nets or net_name.startswith("$"):
            continue
        info = _classify_board_net(net_name)
        if info is None:
            continue
        role, category, freq_hz, rise_ns, v_swing, reason = info
        bindings.append(
            NetBinding(
                firmware_pin=None,
                firmware_label=net_name,
                pcb_net=net_name,
                confidence=0.9,
                source="heuristic",
                role=role,  # type: ignore[arg-type]
                category=category,  # type: ignore[arg-type]
                freq_hz=freq_hz,
                rise_time_ns=rise_ns,
                v_swing_v=v_swing,
                reason=reason,
            )
        )

    return bindings, unmatched
