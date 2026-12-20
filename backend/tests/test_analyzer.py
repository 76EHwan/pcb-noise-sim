from pathlib import Path

import pytest

from app.engine.analyzer import analyze_board_and_firmware
from app.engine.spice_runner import find_ngspice_bin, run_crosstalk_spice
from app.parsers.stm32_parser import parse_stm32_ioc

REPO_ROOT = Path(__file__).resolve().parents[2]
DEMO_GERBER = REPO_ROOT / "samples" / "blackpill_stm32f411_demo_gerber.zip"
DEMO_IOC = REPO_ROOT / "samples" / "blackpill_stm32f411_demo.ioc"


def test_stm32_ioc_parser_blackpill_demo():
    assert DEMO_IOC.exists(), f"Missing demo .ioc: {DEMO_IOC}"
    sig = parse_stm32_ioc(DEMO_IOC)
    assert sig.mcu_part == "STM32F411CEU6"
    assert sig.mcu_package == "UFQFPN48"
    assert sig.sysclk_hz == pytest.approx(100e6)

    pin_map = {p.pin: p for p in sig.pins}
    # TIM1 PWM: 100MHz / 2000 = 50 kHz
    assert pin_map["PA8"].freq_hz == pytest.approx(50e3, rel=0.02)
    # SPI1: 25 MHz
    assert pin_map["PA5"].freq_hz == pytest.approx(25e6, rel=0.02)
    # Buses present
    bus_names = {b.name for b in sig.buses}
    assert "SPI1" in bus_names
    assert "USB_OTG_FS" in bus_names
    # ADC pins recognized as victims
    assert pin_map["PA0"].role == "victim"
    assert pin_map["PA0"].category == "adc"


def test_blackpill_demo_full_analysis():
    assert DEMO_GERBER.exists(), f"Missing demo Gerber ZIP: {DEMO_GERBER}"
    report = analyze_board_and_firmware(str(DEMO_GERBER), str(DEMO_IOC))
    bs = report.board_summary
    ss = report.signal_summary
    assert bs["track_count"] >= 15
    assert bs["named_net_count"] >= 10
    assert bs["has_netlist_source"] is True
    assert ss["matched_pin_count"] >= 10

    domains = {f.domain for f in report.findings}
    assert domains == {"crosstalk", "si", "pi", "emi"}
    assert len(report.heatmap) > 0


def test_ngspice_crosstalk_simulation():
    res = run_crosstalk_spice(
        aggressor_net="PA5",
        victim_net="PA1",
        parallel_length_mm=12.0,
        min_gap_mm=0.22,
        freq_hz=25e6,
        rise_time_ns=2.5,
        v_swing_v=3.3,
    )
    assert res.v_pp_mv > 0
    assert len(res.time_us) > 20
    assert len(res.fft_freq_mhz) > 10
    if find_ngspice_bin() is not None:
        assert res.ngspice_used is True
