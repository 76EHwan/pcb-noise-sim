from pathlib import Path
import zipfile

import pytest
from fastapi.testclient import TestClient
from shapely.geometry import Polygon

from app.engine.analyzer import analyze_board_and_firmware
from app.engine.crosstalk import analyze_crosstalk
from app.engine.emi_checker import analyze_emi
from app.engine.si_checker import analyze_si
from app.engine.spice_runner import find_ngspice_bin, run_crosstalk_spice
from app.ir.models import (
    BoardIR,
    BoundsMM,
    BusIR,
    CopperPourIR,
    NetBinding,
    NetSummaryIR,
    PadIR,
    SignalIR,
    StackupConfig,
    TrackIR,
)
from app.main import app
from app.parsers.gerber_parser import assign_nets_to_geometry, parse_gerber_zip, parse_rs274x_with_polys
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


def test_parse_rs274x_excludes_copper_clear_polarity_and_keeps_tracks_and_arcs():
    gerber = """G04 Layer: TopLayer*
%FSLAX45Y45*%
%MOMM*%
%TA.AperFunction,Conductor*%
%ADD10C,0.20000*%
%TD.AperFunction*%
%TA.AperFunction,AntiPad*%
%ADD11C,0.30000*%
%TD.AperFunction*%
%TA.AperFunction,CopperPour*%
%ADD12C,0.20000*%
%TD.AperFunction*%
G75*
G04 Copper Start*
G54D10*
G01X0Y0D02*
G01X1000000Y0D01*
G01X1000000Y1000000D01*
G01X0Y1000000D01*
G01X0Y0D01*
G04 Copper End*
%LPC*%
G54D10*
G01X200000Y200000D02*
G01X800000Y200000D01*
%LPD*%
G54D11*
G01X200000Y400000D02*
G01X800000Y400000D01*
G54D12*
G01X200000Y600000D02*
G01X800000Y600000D01*
G54D10*
G01X0Y0D02*
G01X500000Y0D01*
G03X500000Y200000I0J100000D01*
M02*
"""
    tracks, pours, _polys, _outline, _, _ = parse_rs274x_with_polys(gerber, "top", 1, 1)
    assert len(pours) == 0
    # Only the 1 G01 conductor track + G03 arc segments should remain
    assert len(tracks) >= 5
    # Verify none of the Copper Start / %LPC / AntiPad / CopperPour strokes slipped in
    assert all(t.y1 < 2.1 and t.y2 < 2.1 for t in tracks)
    assert all(not (abs(t.y1 - 2.0) < 1e-3 and abs(t.y2 - 2.0) < 1e-3) for t in tracks)
    assert any(abs(t.x1 - 0.0) < 1e-3 and abs(t.x2 - 5.0) < 1e-3 and abs(t.y1 - 0.0) < 1e-3 for t in tracks)


def test_assign_nets_th_pad_antipad_holes_and_fine_pitch_isolation():
    # Bottom-layer trace starts at TH pad (DIP, LAYER='T', hole>0) -> must inherit PB4
    tracks = [
        TrackIR(id=1, layer="bottom", x1=1.0, y1=1.0, x2=5.0, y2=1.0, width_mm=0.15),
        # Fine-pitch neighbor trace passing 0.45mm away from pad (2.0, 2.0) size 0.6x0.3 -> must NOT inherit U1_A
        TrackIR(id=2, layer="top", x1=1.5, y1=2.45, x2=2.5, y2=2.45, width_mm=0.15),
        TrackIR(id=3, layer="top", x1=2.0, y1=2.0, x2=2.0, y2=3.0, width_mm=0.15),
    ]
    pads = [
        PadIR(pin_name="J2_19", component="J2", x=1.0, y=1.0, layer="T", net="PB4", size_x=1.5, size_y=1.5, hole_size_mm=1.0, pad_type="DIP", shape="C"),
        PadIR(pin_name="U1_A", component="U1", x=2.0, y=2.0, layer="T", net="SIG_A", size_x=0.6, size_y=0.3, hole_size_mm=0.0, pad_type="SMD", shape="R"),
    ]
    # Inner plane pour with an anti-pad hole around (10, 10) where a GND pad sits; +3V3 pads sit in solid copper
    plane_poly = Polygon(
        [(5, 5), (20, 5), (20, 20), (5, 20), (5, 5)],
        holes=[[(8, 8), (12, 8), (12, 12), (8, 12), (8, 8)]],
    )
    pads.extend(
        [
            PadIR(pin_name="J1_1", component="J1", x=10.0, y=10.0, layer="T", net="GND", size_x=1.5, size_y=1.5, hole_size_mm=1.0, pad_type="DIP", shape="C"),
            PadIR(pin_name="J1_2", component="J1", x=15.0, y=15.0, layer="T", net="+3V3", size_x=1.5, size_y=1.5, hole_size_mm=1.0, pad_type="DIP", shape="C"),
        ]
    )
    pour = CopperPourIR(id=1, layer="inner2", net=None, polygon=[(5, 5), (20, 5), (20, 20), (5, 20), (5, 5)], area_mm2=209.0)

    has_netlist, _ = assign_nets_to_geometry(tracks, [], pads, [pour], pour_polys={1: plane_poly})
    assert has_netlist is True
    assert tracks[0].net == "PB4"
    assert tracks[1].net is None
    assert tracks[2].net == "SIG_A"
    assert pour.net == "+3V3"


def test_crosstalk_ignores_top_bottom_pair_shielded_by_inner_plane():
    board = BoardIR(
        name="shielded_4L",
        bounds_mm=BoundsMM(min_x=0, min_y=0, max_x=30, max_y=20),
        stackup=StackupConfig(layer_count=4, board_thickness_mm=1.6),
        tracks=[
            TrackIR(id=1, layer="top", x1=2.0, y1=10.0, x2=22.0, y2=10.0, width_mm=0.15, net="SPI_SCK"),
            TrackIR(id=2, layer="bottom", x1=2.0, y1=10.1, x2=22.0, y2=10.1, width_mm=0.15, net="ADC_IN"),
        ],
        copper_pours=[
            CopperPourIR(
                id=1,
                layer="inner1",
                net="GND",
                polygon=[(0, 0), (30, 0), (30, 20), (0, 20), (0, 0)],
                area_mm2=600.0,
            )
        ],
    )
    bindings = [
        NetBinding(pcb_net="SPI_SCK", role="aggressor", category="high_speed_comm", freq_hz=10e6, rise_time_ns=2.5, v_swing_v=3.3),
        NetBinding(pcb_net="ADC_IN", role="victim", category="adc", freq_hz=None, rise_time_ns=10.0, v_swing_v=3.3),
    ]
    findings = analyze_crosstalk(board, bindings)
    assert findings == []


def test_emi_skips_zero_and_tiny_edge_gaps():
    board = BoardIR(
        name="emi_4L_solid_gnd",
        bounds_mm=BoundsMM(min_x=0, min_y=0, max_x=30, max_y=20),
        stackup=StackupConfig(layer_count=4, board_thickness_mm=1.6),
        tracks=[
            # 100% covered by inner1 GND plane even at high freq / long trace
            TrackIR(id=1, layer="top", x1=2.0, y1=10.0, x2=22.0, y2=10.0, width_mm=0.15, net="SPI_CLK"),
            # Tiny 0.8 mm overhang past GND plane (< 1.2 mm & < 12%)
            TrackIR(id=2, layer="top", x1=2.0, y1=12.0, x2=22.8, y2=12.0, width_mm=0.15, net="SPI_MOSI"),
        ],
        copper_pours=[
            CopperPourIR(
                id=1,
                layer="inner1",
                net="GND",
                polygon=[(0, 0), (22, 0), (22, 20), (0, 20), (0, 0)],
                area_mm2=440.0,
            )
        ],
    )
    bindings = [
        NetBinding(pcb_net="SPI_CLK", role="aggressor", category="high_speed_comm", freq_hz=20e6, rise_time_ns=2.5, v_swing_v=3.3),
        NetBinding(pcb_net="SPI_MOSI", role="aggressor", category="high_speed_comm", freq_hz=20e6, rise_time_ns=2.5, v_swing_v=3.3),
    ]
    emi_findings, _ = analyze_emi(board, bindings, [])
    assert emi_findings == []


def test_crosstalk_4L_short_3h_suppressed_and_tight_run_flagged():
    # Case 1: short 2.5mm parallel at 0.90mm gap on 4L board (h ~ 0.267mm, 3H = 0.80mm) -> negligible, suppressed
    board_ok = BoardIR(
        name="xt_4L_ok",
        bounds_mm=BoundsMM(min_x=0, min_y=0, max_x=20, max_y=20),
        stackup=StackupConfig(layer_count=4, board_thickness_mm=1.6),
        tracks=[
            TrackIR(id=1, layer="top", x1=2.0, y1=10.0, x2=4.5, y2=10.0, width_mm=0.1, net="PWM1"),
            TrackIR(id=2, layer="top", x1=2.0, y1=11.0, x2=4.5, y2=11.0, width_mm=0.1, net="ADC1"),
        ],
    )
    bindings = [
        NetBinding(pcb_net="PWM1", role="aggressor", category="pwm", freq_hz=80e3, rise_time_ns=3.5, v_swing_v=3.3),
        NetBinding(pcb_net="ADC1", role="victim", category="adc", freq_hz=None, rise_time_ns=6.0, v_swing_v=3.3),
    ]
    assert analyze_crosstalk(board_ok, bindings) == []

    # Case 2: tight 12mm parallel at 0.20mm gap -> still flagged, and recommendation respects target_gap
    board_tight = BoardIR(
        name="xt_4L_tight",
        bounds_mm=BoundsMM(min_x=0, min_y=0, max_x=20, max_y=20),
        stackup=StackupConfig(layer_count=4, board_thickness_mm=1.6),
        tracks=[
            TrackIR(id=1, layer="top", x1=2.0, y1=10.0, x2=14.0, y2=10.0, width_mm=0.1, net="PWM1"),
            TrackIR(id=2, layer="top", x1=2.0, y1=10.3, x2=14.0, y2=10.3, width_mm=0.1, net="ADC1"),
        ],
    )
    findings = analyze_crosstalk(board_tight, bindings)
    assert len(findings) == 1
    assert findings[0].metrics["est_next_mv"] > 1.0
    assert "0.80 mm 이상 띄우거나" in findings[0].recommendation


def test_si_recommendation_reports_compliant_skew():
    board = BoardIR(
        name="si_ok_skew",
        bounds_mm=BoundsMM(min_x=0, min_y=0, max_x=20, max_y=20),
        stackup=StackupConfig(layer_count=4, board_thickness_mm=1.6),
        tracks=[
            TrackIR(id=1, layer="top", x1=0, y1=0, x2=10.0, y2=0, width_mm=0.1, net="PB3"),
            TrackIR(id=2, layer="top", x1=0, y1=2, x2=15.5, y2=2, width_mm=0.1, net="PB4"),
        ],
        nets={
            "PB3": NetSummaryIR(track_count=1, total_length_mm=10.0, via_count=1, pad_count=2),
            "PB4": NetSummaryIR(track_count=1, total_length_mm=15.5, via_count=1, pad_count=2),
        },
    )
    sig = SignalIR(
        mcu_part="STM32H743VIH6",
        buses=[BusIR(name="SPI1", kind="SPI", freq_hz=7.5e6, pins=["PB3", "PB4"])],
    )
    bindings = [
        NetBinding(firmware_pin="PB3", pcb_net="PB3", role="aggressor", category="high_speed_comm", freq_hz=7.5e6),
        NetBinding(firmware_pin="PB4", pcb_net="PB4", role="aggressor", category="high_speed_comm", freq_hz=7.5e6),
    ]
    findings = analyze_si(board, sig, bindings)
    assert len(findings) == 1
    assert "허용 범위" in findings[0].recommendation
    assert "실동작 영향은 낮음" in findings[0].recommendation


def _make_synthetic_4layer_gerber_zip(zip_path: Path) -> None:
    empty_gbr = "G04 Layer*\n%FSLAX45Y45*%\n%MOMM*%\n%ADD10C,0.20000*%\nM02*\n"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("Gerber_TopLayer.GTL", empty_gbr)
        zf.writestr("Gerber_InnerLayer1.G1", empty_gbr)
        zf.writestr("Gerber_InnerLayer2.G2", empty_gbr)
        zf.writestr("Gerber_BottomLayer.GBL", empty_gbr)


def test_parse_gerber_zip_auto_detect_layers(tmp_path: Path):
    zpath = tmp_path / "board4L.zip"
    _make_synthetic_4layer_gerber_zip(zpath)

    # auto_detect_layers=True overrides initial 2-layer config while preserving board thickness
    board_auto = parse_gerber_zip(
        zpath,
        stackup=StackupConfig(layer_count=2, board_thickness_mm=1.2),
        auto_detect_layers=True,
    )
    assert board_auto.stackup.layer_count == 4
    assert board_auto.stackup.board_thickness_mm == pytest.approx(1.2)

    # auto_detect_layers=False respects explicit user choice (for re-analysis)
    board_manual = parse_gerber_zip(
        zpath,
        stackup=StackupConfig(layer_count=6, board_thickness_mm=1.6),
        auto_detect_layers=False,
    )
    assert board_manual.stackup.layer_count == 6


def test_upload_endpoint_auto_detects_and_allows_override(tmp_path: Path):
    zpath = tmp_path / "board4L.zip"
    _make_synthetic_4layer_gerber_zip(zpath)
    ioc_bytes = DEMO_IOC.read_bytes()
    zip_bytes = zpath.read_bytes()

    client = TestClient(app)

    # Omitting layer_count triggers auto-detection -> 4 layers
    resp_auto = client.post(
        "/api/analyze/upload",
        files={
            "gerber_zip": ("board4L.zip", zip_bytes, "application/zip"),
            "ioc_file": ("demo.ioc", ioc_bytes, "text/plain"),
        },
        data={"board_thickness_mm": "1.2"},
    )
    assert resp_auto.status_code == 200, resp_auto.text
    assert resp_auto.json()["stackup"]["layer_count"] == 4
    assert resp_auto.json()["stackup"]["board_thickness_mm"] == pytest.approx(1.2)

    # Explicit layer_count overrides auto-detection (re-analysis path)
    resp_manual = client.post(
        "/api/analyze/upload",
        files={
            "gerber_zip": ("board4L.zip", zip_bytes, "application/zip"),
            "ioc_file": ("demo.ioc", ioc_bytes, "text/plain"),
        },
        data={"layer_count": "6", "board_thickness_mm": "1.6"},
    )
    assert resp_manual.status_code == 200, resp_manual.text
    assert resp_manual.json()["stackup"]["layer_count"] == 6
    assert resp_manual.json()["stackup"]["board_thickness_mm"] == pytest.approx(1.6)


def test_thermal_estimator_blackpill_and_layer_cooling():
    rep_2l = analyze_board_and_firmware(
        str(DEMO_GERBER),
        str(DEMO_IOC),
        stackup=StackupConfig(layer_count=2, board_thickness_mm=1.6),
    )
    th2 = rep_2l.thermal
    assert th2.max_temp_c > th2.ambient_c
    assert th2.total_power_w > 0
    assert len(th2.hotspots) >= 1
    assert len(th2.thermal_map) >= 1
    assert th2.level in ("cool", "warm", "hot", "critical")

    rep_4l = analyze_board_and_firmware(
        str(DEMO_GERBER),
        str(DEMO_IOC),
        stackup=StackupConfig(layer_count=4, board_thickness_mm=1.6),
    )
    assert rep_4l.thermal.max_temp_c < th2.max_temp_c
