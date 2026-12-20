from __future__ import annotations

import ast
import operator
import re
from collections import defaultdict
from pathlib import Path

from app.ir.models import BusIR, PinSignal, SignalCategory, SignalIR, SignalRole

_SAFE_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


def _safe_eval_int(expr: str, default: int = 0) -> int:
    """Safely evaluate simple arithmetic expressions like '9600-1' or '24-1'."""
    expr = expr.strip()
    if not expr:
        return default
    try:
        node = ast.parse(expr, mode="eval").body

        def _eval(n: ast.AST) -> float:
            if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
                return float(n.value)
            if isinstance(n, ast.BinOp) and type(n.op) in _SAFE_OPS:
                return _SAFE_OPS[type(n.op)](_eval(n.left), _eval(n.right))
            if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
                return -_eval(n.operand)
            raise ValueError("Unsupported expression")

        return int(round(_eval(node)))
    except Exception:
        m = re.search(r"\d+", expr)
        return int(m.group(0)) if m else default


def _parse_baud_hz(raw: str) -> float | None:
    if not raw:
        return None
    m = re.search(r"([\d.]+)\s*([KMG]?)\s*Bits/s", raw, re.IGNORECASE)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2).upper()
    mult = {"": 1.0, "K": 1e3, "M": 1e6, "G": 1e9}.get(unit, 1.0)
    return val * mult


def _gpio_speed_to_rise_ns(speed: str | None, category: SignalCategory) -> float:
    if speed:
        s = speed.upper()
        if "VERY_HIGH" in s:
            return 1.5
        if "HIGH" in s:
            return 2.5
        if "MEDIUM" in s:
            return 5.0
        if "LOW" in s:
            return 8.0
    if category in ("high_speed_comm", "clock"):
        return 2.5
    if category in ("pwm", "switching"):
        return 3.5
    return 6.0


def _normalize_pin_name(raw_pin: str) -> str:
    """Turn 'PA13 (JTMS/SWDIO)' -> 'PA13', 'PC14-OSC32_IN (OSC32_IN)' -> 'PC14'."""
    unescaped = raw_pin.replace("\\ ", " ").strip()
    m = re.match(r"^(P[A-K]\d+(?:_C)?)\b", unescaped)
    return m.group(1) if m else unescaped.split()[0]


def _parse_key_value_ioc(text: str) -> dict[str, str]:
    kv: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.replace("\\ ", " ").replace("\\#", "#").strip()
        v = v.replace("\\:", ":").strip()
        kv[k] = v
    return kv


def parse_stm32_ioc(ioc_path: str | Path) -> SignalIR:
    path = Path(ioc_path)
    if not path.exists():
        raise FileNotFoundError(f"STM32 .ioc file not found: {path}")

    text = path.read_text(encoding="utf-8", errors="ignore")
    kv = _parse_key_value_ioc(text)

    mcu_part = kv.get("Mcu.CPN") or kv.get("Mcu.Name") or "UNKNOWN_STM32"
    mcu_package = kv.get("Mcu.Package", "")

    clocks: dict[str, float] = {}
    for k, v in kv.items():
        if k.startswith("RCC.") and (k.endswith("Freq_Value") or k.endswith("Freq_VALUE")):
            name = k[len("RCC.") :].replace("Freq_Value", "").replace("Freq_VALUE", "")
            try:
                clocks[name] = float(v)
            except ValueError:
                pass

    sysclk_hz = clocks.get("SYSCLK", clocks.get("CpuClock", 0.0))
    tim1_clk = clocks.get("Tim1Output", clocks.get("APB2", sysclk_hz / 2))
    tim2_clk = clocks.get("Tim2Output", clocks.get("APB1", sysclk_hz / 2))
    sdmmc_clk = clocks.get("SDMMC", 48e6)

    # Compute timer PWM frequencies
    tim_freqs: dict[str, float] = {}
    tim_apb2 = {"TIM1", "TIM8", "TIM15", "TIM16", "TIM17"}
    for k, v in kv.items():
        m = re.match(r"^(TIM\d+)\.Period$", k)
        if not m:
            continue
        tim = m.group(1)
        arr = _safe_eval_int(v, 0)
        psc = _safe_eval_int(kv.get(f"{tim}.Prescaler", "0"), 0)
        base_clk = tim1_clk if tim in tim_apb2 else tim2_clk
        if base_clk > 0 and arr > 0:
            tim_freqs[tim] = round(base_clk / ((psc + 1) * (arr + 1)), 2)

    # Peripheral bus speeds
    spi_freqs: dict[str, float] = {}
    for k, v in kv.items():
        m = re.match(r"^(SPI\d+)\.CalculateBaudRate$", k)
        if m:
            f = _parse_baud_hz(v)
            if f:
                spi_freqs[m.group(1)] = f

    sdmmc_div = _safe_eval_int(kv.get("SDMMC1.ClockDiv", "0"), 0)
    sdmmc_bus_freq = sdmmc_clk / (2 * sdmmc_div) if sdmmc_div > 0 else sdmmc_clk

    # Group pin properties
    pin_props: dict[str, dict[str, str]] = defaultdict(dict)
    pin_re = re.compile(r"^(P[A-K]\d+(?:_C)?(?:\s*\([^)]+\))?(?:-[A-Z0-9_]+)?)\.(.+)$")
    for k, v in kv.items():
        m = pin_re.match(k)
        if not m:
            continue
        norm_pin = _normalize_pin_name(m.group(1))
        prop = m.group(2)
        pin_props[norm_pin][prop] = v

    pins: list[PinSignal] = []
    bus_pins: dict[str, list[str]] = defaultdict(list)
    bus_sigs: dict[str, list[str]] = defaultdict(list)

    for pin_name in sorted(pin_props.keys()):
        props = pin_props[pin_name]
        sig = props.get("Signal", "")
        label = props.get("GPIO_Label", "")
        gpio_speed = props.get("GPIO_Speed")
        if not sig and not label:
            continue

        peripheral = ""
        role: SignalRole = "control"
        category: SignalCategory = "gpio"
        freq_hz: float | None = None
        notes = ""

        sig_u = sig.upper()
        lbl_u = label.upper()

        if "ADC" in sig_u or "ADC" in lbl_u:
            role = "victim"
            category = "adc"
            peripheral = "ADC"
            notes = "Analog sensing input (high crosstalk sensitivity)"
        elif "DAC" in sig_u or "DAC" in lbl_u:
            role = "victim"
            category = "analog"
            peripheral = "DAC1"
            notes = "Analog DAC output"
        elif "OSC" in sig_u or "RCC_OSC" in sig_u:
            role = "victim"
            category = "clock"
            peripheral = "RCC"
            freq_hz = clocks.get("HSE", 25e6) if "OSC_IN" in sig_u and "32" not in sig_u else 32768.0
            notes = "Crystal oscillator pin (sensitive to nearby switching)"
        elif "SDMMC" in sig_u:
            m_b = re.match(r"(SDMMC\d+)", sig_u)
            peripheral = m_b.group(1) if m_b else "SDMMC1"
            role = "aggressor"
            category = "high_speed_comm"
            freq_hz = round(sdmmc_bus_freq, 2)
            bus_pins[peripheral].append(pin_name)
            bus_sigs[peripheral].append(sig)
            notes = f"SDMMC 4-bit bus ({freq_hz / 1e6:.1f} MHz clock)"
        elif re.match(r"^SPI\d+_", sig_u):
            m_b = re.match(r"(SPI\d+)", sig_u)
            peripheral = m_b.group(1) if m_b else "SPI"
            role = "aggressor"
            category = "high_speed_comm"
            freq_hz = spi_freqs.get(peripheral)
            bus_pins[peripheral].append(pin_name)
            bus_sigs[peripheral].append(sig)
            if freq_hz:
                notes = f"{peripheral} @ {freq_hz / 1e6:.2f} MHz"
        elif "USB_OTG" in sig_u:
            peripheral = "USB_OTG_FS"
            role = "aggressor"
            category = "high_speed_comm"
            freq_hz = 12e6
            bus_pins[peripheral].append(pin_name)
            bus_sigs[peripheral].append(sig)
            notes = "USB Full-Speed differential pair (12 Mbps)"
        elif re.match(r"^I2C\d+_", sig_u):
            m_b = re.match(r"(I2C\d+)", sig_u)
            peripheral = m_b.group(1) if m_b else "I2C1"
            role = "control"
            category = "high_speed_comm"
            freq_hz = 400e3
            bus_pins[peripheral].append(pin_name)
            bus_sigs[peripheral].append(sig)
            notes = "I2C bus (default 400 kHz Fast-Mode)"
        elif "TIM" in sig_u:
            m_t = re.search(r"(TIM\d+)", sig_u)
            peripheral = m_t.group(1) if m_t else "TIM"
            # Check if PWM output vs encoder/hall input
            if "PWM" in lbl_u or "WS2812" in lbl_u or peripheral in ("TIM1", "TIM5", "TIM15"):
                role = "aggressor"
                category = "pwm"
                freq_hz = tim_freqs.get(peripheral)
                if freq_hz:
                    notes = f"{peripheral} PWM ({freq_hz / 1e3:.1f} kHz)"
            else:
                role = "victim" if "ENC" in lbl_u else "control"
                category = "gpio"
                notes = f"{peripheral} input/capture"
        elif "USART" in sig_u or "UART" in sig_u:
            m_u = re.search(r"(U?S?ART\d+)", sig_u)
            peripheral = m_u.group(1) if m_u else "USART"
            role = "control"
            category = "high_speed_comm"
            freq_hz = 115200.0
            bus_pins[peripheral].append(pin_name)
            bus_sigs[peripheral].append(sig)
        elif "PWM" in lbl_u:
            role = "aggressor"
            category = "pwm"
        elif "DEBUG" in sig_u or "SWDIO" in sig_u or "SWCLK" in sig_u:
            role = "control"
            category = "clock"
            peripheral = "DEBUG"
        elif "GPIO_Output" in sig or "GPIO_Input" in sig or "GPXTI" in sig_u:
            role = "control"
            category = "gpio"
            if "HIGH" in (gpio_speed or "").upper() and "CS" in lbl_u:
                role = "aggressor"
                category = "high_speed_comm"

        rise_ns = _gpio_speed_to_rise_ns(gpio_speed, category)
        pins.append(
            PinSignal(
                pin=pin_name,
                label=label,
                signal=sig,
                peripheral=peripheral,
                role=role,
                category=category,
                freq_hz=freq_hz,
                rise_time_ns=rise_ns,
                gpio_speed=gpio_speed,
                notes=notes,
            )
        )

    buses: list[BusIR] = []
    for bname, bpins in sorted(bus_pins.items()):
        kind = re.sub(r"\d+$", "", bname)
        freq = (
            sdmmc_bus_freq
            if bname.startswith("SDMMC")
            else spi_freqs.get(bname)
            if bname.startswith("SPI")
            else (12e6 if bname.startswith("USB") else (400e3 if bname.startswith("I2C") else 115200.0))
        )
        buses.append(
            BusIR(
                name=bname,
                kind=kind,
                freq_hz=round(freq, 2) if freq else None,
                pins=bpins,
                signals=bus_sigs[bname],
            )
        )

    warnings: list[str] = []
    if not pins:
        warnings.append("No configured pins were extracted from the .ioc file.")

    return SignalIR(
        mcu_part=mcu_part,
        mcu_package=mcu_package,
        sysclk_hz=sysclk_hz,
        clocks=clocks,
        pins=pins,
        buses=buses,
        warnings=warnings,
    )
