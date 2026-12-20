import { useEffect, useState } from "react";
import type { NoiseFinding, SpiceResult, StackupConfig } from "../types";

interface Props {
  initialResult: SpiceResult | null;
  selectedFinding: NoiseFinding | null;
  stackup: StackupConfig;
}

function SvgLineChart({
  xs,
  ys,
  color,
  title,
  xUnit,
  yUnit,
  height = 140,
}: {
  xs: number[];
  ys: number[];
  color: string;
  title: string;
  xUnit: string;
  yUnit: string;
  height?: number;
}) {
  const w = 380;
  const pad = { l: 42, r: 10, t: 16, b: 22 };
  if (xs.length < 2 || ys.length < 2) {
    return <div className="chart-empty">표시할 데이터가 없습니다.</div>;
  }
  const minX = Math.min(...xs);
  const maxX = Math.max(...xs) || 1;
  const minY = Math.min(...ys, 0);
  const maxY = Math.max(...ys, 1);
  const spanX = Math.max(1e-6, maxX - minX);
  const spanY = Math.max(1e-6, maxY - minY);

  const px = (x: number) => pad.l + ((x - minX) / spanX) * (w - pad.l - pad.r);
  const py = (y: number) => height - pad.b - ((y - minY) / spanY) * (height - pad.t - pad.b);

  const d = xs.map((x, i) => `${i === 0 ? "M" : "L"}${px(x).toFixed(1)},${py(ys[i]).toFixed(1)}`).join(" ");

  return (
    <div className="chart-card">
      <div className="chart-title">
        <span>{title}</span>
        <span className="muted">
          [{minY.toFixed(1)} ~ {maxY.toFixed(1)} {yUnit}]
        </span>
      </div>
      <svg viewBox={`0 0 ${w} ${height}`} className="chart-svg">
        <line x1={pad.l} y1={pad.t} x2={pad.l} y2={height - pad.b} stroke="#334155" />
        <line x1={pad.l} y1={height - pad.b} x2={w - pad.r} y2={height - pad.b} stroke="#334155" />
        {minY < 0 && maxY > 0 && (
          <line x1={pad.l} y1={py(0)} x2={w - pad.r} y2={py(0)} stroke="#475569" strokeDasharray="3,3" />
        )}
        <path d={d} fill="none" stroke={color} strokeWidth="1.8" />
        <text x={pad.l - 4} y={pad.t + 6} fontSize="9" fill="#94a3b8" textAnchor="end">{maxY.toFixed(0)}</text>
        <text x={pad.l - 4} y={height - pad.b} fontSize="9" fill="#94a3b8" textAnchor="end">{minY.toFixed(0)}</text>
        <text x={pad.l} y={height - 6} fontSize="9" fill="#94a3b8">{minX.toFixed(1)} {xUnit}</text>
        <text x={w - pad.r} y={height - 6} fontSize="9" fill="#94a3b8" textAnchor="end">{maxX.toFixed(1)} {xUnit}</text>
      </svg>
    </div>
  );
}

export default function SpicePanel({ initialResult, selectedFinding, stackup }: Props) {
  const [result, setResult] = useState<SpiceResult | null>(initialResult);
  const [aggNet, setAggNet] = useState(initialResult?.aggressor_net ?? "AGG");
  const [vicNet, setVicNet] = useState(initialResult?.victim_net ?? "VIC");
  const [parLen, setParLen] = useState(initialResult?.parallel_length_mm ?? 10);
  const [gapMm, setGapMm] = useState(initialResult?.min_gap_mm ?? 0.25);
  const [freqMhz, setFreqMhz] = useState(Math.max(0.025, (initialResult?.freq_hz ?? 1e6) / 1e6));
  const [riseNs, setRiseNs] = useState(initialResult?.rise_time_ns ?? 2.5);
  const [vSwing, setVSwing] = useState(initialResult?.v_swing_v ?? 3.3);
  const [running, setRunning] = useState(false);

  useEffect(() => {
    if (initialResult) {
      setResult(initialResult);
      setAggNet(initialResult.aggressor_net);
      setVicNet(initialResult.victim_net);
      setParLen(initialResult.parallel_length_mm);
      setGapMm(initialResult.min_gap_mm);
      setFreqMhz(Math.max(0.025, Number((initialResult.freq_hz / 1e6).toFixed(3))));
      setRiseNs(initialResult.rise_time_ns);
      setVSwing(initialResult.v_swing_v);
    }
  }, [initialResult]);

  useEffect(() => {
    if (!selectedFinding || selectedFinding.domain !== "crosstalk") return;
    const m = selectedFinding.metrics;
    setAggNet(String(m.aggressor_net ?? "AGG"));
    setVicNet(String(m.victim_net ?? "VIC"));
    setParLen(Number(m.parallel_length_mm ?? 8));
    setGapMm(Number(m.min_gap_mm ?? 0.25));
    setFreqMhz(Math.max(0.025, Number((Number(m.freq_hz ?? 1e6) / 1e6).toFixed(3))));
    setRiseNs(Number(m.rise_time_ns ?? 2.5));
    setVSwing(Number(m.v_swing_v ?? 3.3));
  }, [selectedFinding]);

  const runSim = async () => {
    setRunning(true);
    try {
      const resp = await fetch("/api/simulate/crosstalk", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          aggressor_net: aggNet,
          victim_net: vicNet,
          parallel_length_mm: parLen,
          min_gap_mm: gapMm,
          freq_hz: freqMhz * 1e6,
          rise_time_ns: riseNs,
          v_swing_v: vSwing,
          stackup,
        }),
      });
      if (resp.ok) {
        setResult(await resp.json());
      }
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="panel-body">
      <div className="spice-header">
        <strong>결합 RLC 시뮬레이션 ({aggNet} → {vicNet})</strong>
        <span className={`pill ${result?.ngspice_used ? "ok" : "warn"}`}>
          {result?.ngspice_used ? "ngspice" : "해석 근사"}
        </span>
      </div>

      <div className="sliders">
        <label>
          <span>상승 시간 (GPIO 슬루레이트): <b>{riseNs.toFixed(1)} ns</b></span>
          <input type="range" min={1} max={20} step={0.5} value={riseNs} onChange={(e) => setRiseNs(Number(e.target.value))} />
        </label>
        <label>
          <span>주파수: <b>{freqMhz >= 1 ? `${freqMhz.toFixed(2)} MHz` : `${(freqMhz * 1000).toFixed(0)} kHz`}</b></span>
          <input type="range" min={0.025} max={50} step={0.25} value={freqMhz} onChange={(e) => setFreqMhz(Number(e.target.value))} />
        </label>
        <label>
          <span>전압 스윙: <b>{vSwing.toFixed(1)} V</b></span>
          <input type="range" min={1.8} max={24} step={0.1} value={vSwing} onChange={(e) => setVSwing(Number(e.target.value))} />
        </label>
        <label>
          <span>트레이스 간격: <b>{gapMm.toFixed(2)} mm</b></span>
          <input type="range" min={0.1} max={2.0} step={0.05} value={gapMm} onChange={(e) => setGapMm(Number(e.target.value))} />
        </label>
        <label>
          <span>평행 결합 길이: <b>{parLen.toFixed(1)} mm</b></span>
          <input type="range" min={1} max={60} step={0.5} value={parLen} onChange={(e) => setParLen(Number(e.target.value))} />
        </label>
      </div>

      <button className="btn-primary full" onClick={runSim} disabled={running}>
        {running ? "ngspice 실행 중..." : "ngspice 시뮬레이션 실행"}
      </button>

      {result && (
        <>
          <div className="kpi-row">
            <div className="kpi">
              <span className="kpi-lbl">피크 노이즈</span>
              <span className="kpi-val">{result.v_peak_mv.toFixed(1)} mV</span>
            </div>
            <div className="kpi">
              <span className="kpi-lbl">유기 전압 (Vpp)</span>
              <span className="kpi-val">{result.v_pp_mv.toFixed(1)} mV</span>
            </div>
            <div className="kpi">
              <span className="kpi-lbl">결합 정전/인덕턴스</span>
              <span className="kpi-val">{result.coupling_cm_pf.toFixed(2)}pF / {result.coupling_lm_nh.toFixed(2)}nH</span>
            </div>
          </div>

          <SvgLineChart
            xs={result.time_us}
            ys={result.v_victim_mv}
            color="#22d3ee"
            title="피해선 유기 노이즈 파형"
            xUnit="µs"
            yUnit="mV"
          />
          <SvgLineChart
            xs={result.fft_freq_mhz}
            ys={result.fft_mag_mv}
            color="#f97316"
            title="노이즈 주파수 스펙트럼 (FFT)"
            xUnit="MHz"
            yUnit="mV"
          />
          <div className="muted small">{result.solver_message}</div>
        </>
      )}
    </div>
  );
}
