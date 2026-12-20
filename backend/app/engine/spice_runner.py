from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from app.engine.crosstalk import coupled_rlc_params
from app.ir.models import SpiceResult, StackupConfig


def find_ngspice_bin() -> str | None:
    env_bin = os.environ.get("NGSPICE_BIN")
    if env_bin and Path(env_bin).exists():
        return env_bin
    in_path = shutil.which("ngspice_con") or shutil.which("ngspice")
    if in_path:
        return in_path
    for candidate in (
        r"E:\tools\ngspice\Spice64\bin\ngspice_con.exe",
        r"D:\tools\ngspice\Spice64\bin\ngspice_con.exe",
        r"C:\tools\ngspice\Spice64\bin\ngspice_con.exe",
        r"C:\Program Files\Spice64\bin\ngspice_con.exe",
    ):
        if Path(candidate).exists():
            return candidate
    return None


def _compute_fft_mv(time_s: np.ndarray, sig_v: np.ndarray, max_freq_mhz: float = 250.0) -> tuple[list[float], list[float]]:
    if len(time_s) < 16:
        return [], []
    # Resample onto uniform grid for accurate FFT
    n_pts = 1024
    t_u = np.linspace(time_s[0], time_s[-1], n_pts)
    y_u = np.interp(t_u, time_s, sig_v)
    y_u = y_u - np.mean(y_u)
    dt = float(t_u[1] - t_u[0])
    if dt <= 0:
        return [], []
    window = np.hanning(n_pts)
    spec = np.fft.rfft(y_u * window)
    freqs_mhz = np.fft.rfftfreq(n_pts, d=dt) / 1e6
    mags_mv = (2.0 / np.sum(window)) * np.abs(spec) * 1000.0

    mask = freqs_mhz <= max_freq_mhz
    f_out = freqs_mhz[mask]
    m_out = mags_mv[mask]
    # Limit JSON size while preserving peaks
    step = max(1, len(f_out) // 160)
    return [round(float(x), 3) for x in f_out[::step]], [round(float(x), 3) for x in m_out[::step]]


def _downsample_xy(t_us: np.ndarray, va: np.ndarray, vv_mv: np.ndarray, max_pts: int = 240):
    if len(t_us) <= max_pts:
        return t_us, va, vv_mv
    idx = np.linspace(0, len(t_us) - 1, max_pts).astype(int)
    return t_us[idx], va[idx], vv_mv[idx]


def _analytical_fallback(
    aggressor_net: str,
    victim_net: str,
    parallel_length_mm: float,
    min_gap_mm: float,
    freq_hz: float,
    rise_time_ns: float,
    v_swing_v: float,
    rlc: dict[str, float],
    reason: str,
) -> SpiceResult:
    period_s = min(4e-6, max(1.0 / max(1e3, freq_hz), 400e-9))
    t_end = max(period_s * 2.0, 1.2e-6)
    n_pts = 400
    t = np.linspace(0, t_end, n_pts)
    tr = max(0.5e-9, rise_time_ns * 1e-9)
    half_p = period_s * 0.5
    phase = np.mod(t, period_s)
    # Trapezoidal pulse
    va = np.where(
        phase < tr,
        v_swing_v * (phase / tr),
        np.where(
            phase < half_p,
            v_swing_v,
            np.where(phase < half_p + tr, v_swing_v * (1.0 - (phase - half_p) / tr), 0.0),
        ),
    )
    dv_dt = np.gradient(va, t)
    # Simple coupled RC+M derivative response
    cm = rlc["cm_pf"] * 1e-12
    lm = rlc["lm_nh"] * 1e-9
    r_vic = 1000.0
    vv = (cm * r_vic + lm / 50.0) * dv_dt
    vv_mv = vv * 1000.0
    fft_f, fft_m = _compute_fft_mv(t, vv)
    t_us, va_d, vv_d = _downsample_xy(t * 1e6, va, vv_mv)
    return SpiceResult(
        aggressor_net=aggressor_net,
        victim_net=victim_net,
        freq_hz=freq_hz,
        rise_time_ns=rise_time_ns,
        v_swing_v=v_swing_v,
        coupling_cm_pf=rlc["cm_pf"],
        coupling_lm_nh=rlc["lm_nh"],
        parallel_length_mm=round(parallel_length_mm, 2),
        min_gap_mm=round(min_gap_mm, 3),
        v_peak_mv=round(float(np.max(np.abs(vv_mv))), 2),
        v_pp_mv=round(float(np.max(vv_mv) - np.min(vv_mv)), 2),
        time_us=[round(float(x), 4) for x in t_us],
        v_aggressor_v=[round(float(x), 3) for x in va_d],
        v_victim_mv=[round(float(x), 3) for x in vv_d],
        fft_freq_mhz=fft_f,
        fft_mag_mv=fft_m,
        ngspice_used=False,
        solver_message=reason,
    )


def run_crosstalk_spice(
    aggressor_net: str,
    victim_net: str,
    parallel_length_mm: float,
    min_gap_mm: float,
    freq_hz: float,
    rise_time_ns: float,
    v_swing_v: float = 3.3,
    trace_width_mm: float = 0.25,
    stackup: StackupConfig | None = None,
) -> SpiceResult:
    """Run a 3-section coupled-RLC transient simulation in ngspice_con and compute FFT."""
    st = stackup or StackupConfig()
    rlc = coupled_rlc_params(parallel_length_mm, min_gap_mm, trace_width_mm, st)
    ngspice_bin = find_ngspice_bin()
    if ngspice_bin is None:
        return _analytical_fallback(
            aggressor_net,
            victim_net,
            parallel_length_mm,
            min_gap_mm,
            freq_hz,
            rise_time_ns,
            v_swing_v,
            rlc,
            "ngspice_con을 찾을 수 없어 해석 근사치를 표시합니다.",
        )

    # Simulate a clean window capturing sharp edges even for lower-frequency PWM (25 kHz)
    sim_freq = max(freq_hz, 500e3)  # Cap window period to 2 us so edges resolve crisply in <1s
    effective_period_s = 1.0 / sim_freq
    tr_s = max(0.5e-9, rise_time_ns * 1e-9)
    pw_s = max(tr_s * 4.0, effective_period_s * 0.5 - tr_s)
    t_stop_s = effective_period_s * 2.0
    t_step_s = max(0.1e-9, min(tr_s / 6.0, t_stop_s / 600.0))

    # Divide total L, C, Cm across 3 lumped pi/T sections
    n_sec = 3
    l_sec = max(0.05, rlc["l_nh"] / n_sec)
    c_sec = max(0.05, rlc["c_pf"] / n_sec)
    cm_sec = max(0.01, rlc["cm_pf"] / n_sec)
    k_val = max(0.01, min(0.9, rlc["k_ind"]))
    r_sec = max(0.01, (parallel_length_mm * 0.018) / n_sec)  # ~18 mOhm/mm copper

    with tempfile.TemporaryDirectory() as td:
        cir_path = Path(td) / "xtalk.cir"
        out_path = Path(td) / "wave.txt"
        out_posix = str(out_path).replace("\\", "/")

        netlist = f"""* Coupled Microstrip Crosstalk ({aggressor_net} -> {victim_net})
Vagg agg_src 0 PULSE(0 {v_swing_v:.3f} {tr_s*2:.3e} {tr_s:.3e} {tr_s:.3e} {pw_s:.3e} {effective_period_s:.3e})
Rdrv agg_src agg0 33

* Victim quiescent source & ADC input termination
Vvic vic_src 0 DC 0
Rvic_s vic_src vic0 1000

* 3-section coupled RLC line
R_a1 agg0 agg1m {r_sec:.4f}
L_a1 agg1m agg1 {l_sec:.4f}n
C_a1 agg1 0 {c_sec:.4f}p
R_v1 vic0 vic1m {r_sec:.4f}
L_v1 vic1m vic1 {l_sec:.4f}n
C_v1 vic1 0 {c_sec:.4f}p
K1 L_a1 L_v1 {k_val:.4f}
Cm1 agg1 vic1 {cm_sec:.4f}p

R_a2 agg1 agg2m {r_sec:.4f}
L_a2 agg2m agg2 {l_sec:.4f}n
C_a2 agg2 0 {c_sec:.4f}p
R_v2 vic1 vic2m {r_sec:.4f}
L_v2 vic2m vic2 {l_sec:.4f}n
C_v2 vic2 0 {c_sec:.4f}p
K2 L_a2 L_v2 {k_val:.4f}
Cm2 agg2 vic2 {cm_sec:.4f}p

R_a3 agg2 agg3m {r_sec:.4f}
L_a3 agg3m agg3 {l_sec:.4f}n
C_a3 agg3 0 {c_sec:.4f}p
R_v3 vic2 vic3m {r_sec:.4f}
L_v3 vic3m vic3 {l_sec:.4f}n
C_v3 vic3 0 {c_sec:.4f}p
K3 L_a3 L_v3 {k_val:.4f}
Cm3 agg3 vic3 {cm_sec:.4f}p

* Far-end loads (MCU GPIO input / ADC sampling cap)
Rload_a agg3 0 100k
Cload_a agg3 0 5p
Rload_v vic3 0 10k
Cload_v vic3 0 5p

.tran {t_step_s:.3e} {t_stop_s:.3e}
.control
set wr_vecnames
option numdgt=7
run
wrdata {out_posix} v(agg3) v(vic3)
quit
.endc
.end
"""
        cir_path.write_text(netlist, encoding="utf-8")

        try:
            proc = subprocess.run(
                [ngspice_bin, "-b", str(cir_path)],
                capture_output=True,
                text=True,
                timeout=15,
            )
        except Exception as exc:
            return _analytical_fallback(
                aggressor_net,
                victim_net,
                parallel_length_mm,
                min_gap_mm,
                freq_hz,
                rise_time_ns,
                v_swing_v,
                rlc,
                f"ngspice 실행 실패 ({exc}) — 해석 근사치로 대체합니다.",
            )

        if not out_path.exists() or out_path.stat().st_size == 0:
            err_tail = (proc.stderr or proc.stdout or "")[-200:]
            return _analytical_fallback(
                aggressor_net,
                victim_net,
                parallel_length_mm,
                min_gap_mm,
                freq_hz,
                rise_time_ns,
                v_swing_v,
                rlc,
                f"ngspice 파형 출력이 비어 있습니다 ({err_tail}) — 해석 근사치로 대체합니다.",
            )

        times: list[float] = []
        vaggs: list[float] = []
        vvics: list[float] = []
        for line in out_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or not (line[0].isdigit() or line[0] in ("-", "+")):
                continue
            parts = line.split()
            # wrdata format: time v(agg3) time v(vic3)
            if len(parts) >= 4:
                try:
                    times.append(float(parts[0]))
                    vaggs.append(float(parts[1]))
                    vvics.append(float(parts[3]))
                except ValueError:
                    continue
            elif len(parts) == 3:
                try:
                    times.append(float(parts[0]))
                    vaggs.append(float(parts[1]))
                    vvics.append(float(parts[2]))
                except ValueError:
                    continue

        if len(times) < 8:
            return _analytical_fallback(
                aggressor_net,
                victim_net,
                parallel_length_mm,
                min_gap_mm,
                freq_hz,
                rise_time_ns,
                v_swing_v,
                rlc,
                "ngspice 데이터 포인트가 부족하여 해석 근사치로 대체합니다.",
            )

        t_arr = np.array(times, dtype=float)
        va_arr = np.array(vaggs, dtype=float)
        vv_arr = np.array(vvics, dtype=float)
        vv_mv = vv_arr * 1000.0

        fft_f, fft_m = _compute_fft_mv(t_arr, vv_arr)
        t_us, va_d, vv_d = _downsample_xy(t_arr * 1e6, va_arr, vv_mv)

        note = f"ngspice 해석 완료 ({Path(ngspice_bin).name})"
        if freq_hz < 500e3:
            note += f" • 에지 해상도를 위해 시뮬레이션 창을 {sim_freq/1e3:.0f} kHz 기준으로 정규화"

        return SpiceResult(
            aggressor_net=aggressor_net,
            victim_net=victim_net,
            freq_hz=freq_hz,
            rise_time_ns=rise_time_ns,
            v_swing_v=v_swing_v,
            coupling_cm_pf=rlc["cm_pf"],
            coupling_lm_nh=rlc["lm_nh"],
            parallel_length_mm=round(parallel_length_mm, 2),
            min_gap_mm=round(min_gap_mm, 3),
            v_peak_mv=round(float(np.max(np.abs(vv_mv))), 2),
            v_pp_mv=round(float(np.max(vv_mv) - np.min(vv_mv)), 2),
            time_us=[round(float(x), 4) for x in t_us],
            v_aggressor_v=[round(float(x), 3) for x in va_d],
            v_victim_mv=[round(float(x), 3) for x in vv_d],
            fft_freq_mhz=fft_f,
            fft_mag_mv=fft_m,
            ngspice_used=True,
            solver_message=note,
        )
