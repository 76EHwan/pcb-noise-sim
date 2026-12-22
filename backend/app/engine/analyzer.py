from __future__ import annotations

from collections import Counter

from app.engine.crosstalk import analyze_crosstalk
from app.engine.emi_checker import analyze_emi
from app.engine.pi_checker import analyze_pi
from app.engine.si_checker import analyze_si
from app.engine.spice_runner import run_crosstalk_spice
from app.engine.thermal_estimator import estimate_board_thermal
from app.ir.models import (
    AnalysisReport,
    BoardIR,
    RenderData,
    RenderPour,
    RenderTrack,
    RenderVia,
    SignalIR,
    StackupConfig,
)
from app.matching.matcher import match_signals_to_board
from app.parsers.gerber_parser import parse_gerber_zip
from app.parsers.stm32_parser import parse_stm32_ioc


def _build_render_data(board: BoardIR) -> RenderData:
    outline = [[[round(x, 3), round(y, 3)] for x, y in poly] for poly in board.outline]
    tracks = [
        RenderTrack(
            id=t.id,
            layer=t.layer,
            x1=round(t.x1, 3),
            y1=round(t.y1, 3),
            x2=round(t.x2, 3),
            y2=round(t.y2, 3),
            w=round(t.width_mm, 3),
            net=t.net or "",
        )
        for t in board.tracks
    ]
    pours = [
        RenderPour(
            id=p.id,
            layer=p.layer,
            net=p.net or "",
            pts=[[round(px, 2), round(py, 2)] for px, py in p.polygon],
        )
        for p in board.copper_pours
    ]
    vias = [RenderVia(x=round(v.x, 3), y=round(v.y, 3), d=round(v.drill_mm, 3), net=v.net or "") for v in board.vias]
    return RenderData(
        bounds_mm=board.bounds_mm,
        outline=outline,
        tracks=tracks,
        pours=pours,
        vias=vias,
    )


def analyze_board_and_firmware(
    gerber_zip_path: str,
    ioc_path: str,
    stackup: StackupConfig | None = None,
    user_overrides: dict[str, str] | None = None,
    auto_detect_layers: bool = False,
) -> AnalysisReport:
    board = parse_gerber_zip(gerber_zip_path, stackup=stackup, auto_detect_layers=auto_detect_layers)
    signal = parse_stm32_ioc(ioc_path)
    bindings, unmatched = match_signals_to_board(board, signal, user_overrides=user_overrides)

    xt_findings = analyze_crosstalk(board, bindings)
    si_findings = analyze_si(board, signal, bindings)
    pi_findings = analyze_pi(board, bindings)
    emi_findings, heatmap = analyze_emi(board, bindings, xt_findings + si_findings + pi_findings)
    thermal = estimate_board_thermal(board, signal, bindings)

    all_findings = sorted(xt_findings + si_findings + pi_findings + emi_findings, key=lambda f: f.score, reverse=True)

    # Auto-simulate the #1 crosstalk pair with ngspice
    top_spice = None
    if xt_findings:
        top = xt_findings[0]
        m = top.metrics
        top_spice = run_crosstalk_spice(
            aggressor_net=str(m["aggressor_net"]),
            victim_net=str(m["victim_net"]),
            parallel_length_mm=float(m["parallel_length_mm"]),
            min_gap_mm=float(m["min_gap_mm"]),
            freq_hz=float(m["freq_hz"]),
            rise_time_ns=float(m["rise_time_ns"]),
            v_swing_v=float(m.get("v_swing_v", 3.3)),
            stackup=board.stackup,
        )

    domain_counts = Counter(f.domain for f in all_findings)
    sev_counts = Counter(f.severity for f in all_findings)
    named_nets = sorted([n for n in board.nets.keys() if not n.startswith("$") and n != "UNASSIGNED"])

    board_summary = {
        "name": board.name,
        "source_type": board.source_type,
        "width_mm": round(board.bounds_mm.max_x - board.bounds_mm.min_x, 2),
        "height_mm": round(board.bounds_mm.max_y - board.bounds_mm.min_y, 2),
        "track_count": len(board.tracks),
        "via_count": len(board.vias),
        "pour_count": len(board.copper_pours),
        "component_count": len(board.components),
        "pad_count": len(board.pads),
        "named_net_count": len(named_nets),
        "total_net_count": len(board.nets),
        "has_netlist_source": board.has_netlist_source,
        "max_temp_c": thermal.max_temp_c,
        "thermal_level": thermal.level,
        "finding_counts_by_domain": dict(domain_counts),
        "finding_counts_by_severity": dict(sev_counts),
    }
    signal_summary = {
        "mcu_part": signal.mcu_part,
        "mcu_package": signal.mcu_package,
        "sysclk_mhz": round(signal.sysclk_hz / 1e6, 2),
        "configured_pin_count": len(signal.pins),
        "matched_pin_count": sum(1 for b in bindings if b.firmware_pin is not None),
        "unmatched_pin_count": len(unmatched),
        "bus_names": [b.name for b in signal.buses],
    }

    return AnalysisReport(
        board_summary=board_summary,
        signal_summary=signal_summary,
        bindings=bindings,
        unmatched_pins=unmatched,
        pcb_nets=sorted(board.nets.keys()),
        findings=all_findings,
        heatmap=heatmap,
        thermal=thermal,
        top_crosstalk_spice=top_spice,
        render_data=_build_render_data(board),
        stackup=board.stackup,
        warnings=board.warnings + signal.warnings,
    )
