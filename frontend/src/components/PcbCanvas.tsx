import { useCallback, useEffect, useRef, useState } from "react";
import type { HeatmapCell, NoiseFinding, RenderData, ThermalSummary } from "../types";

interface Props {
  data: RenderData;
  heatmap: HeatmapCell[];
  thermal?: ThermalSummary;
  selectedFinding: NoiseFinding | null;
}

const THERMAL_LEVEL_META: Record<
  ThermalSummary["level"],
  { label: string; color: string }
> = {
  cool: { label: "쾌적", color: "#34d399" },
  warm: { label: "보통", color: "#facc15" },
  hot: { label: "주의", color: "#fb923c" },
  critical: { label: "과열", color: "#f87171" },
};

function thermalRgb(intensity: number): [number, number, number] {
  const t = Math.max(0, Math.min(1, intensity));
  if (t < 0.25) {
    const k = t / 0.25;
    return [Math.round(30 + 0 * k), Math.round(144 + 75 * k), Math.round(255 - 55 * k)];
  }
  if (t < 0.5) {
    const k = (t - 0.25) / 0.25;
    return [Math.round(30 + 215 * k), Math.round(219 - 15 * k), Math.round(200 - 170 * k)];
  }
  if (t < 0.78) {
    const k = (t - 0.5) / 0.28;
    return [Math.round(245 + 10 * k), Math.round(204 - 74 * k), Math.round(30 - 10 * k)];
  }
  const k = (t - 0.78) / 0.22;
  return [255, Math.round(130 - 80 * k), Math.round(20 + 20 * k)];
}

export default function PcbCanvas({ data, heatmap, thermal, selectedFinding }: Props) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);

  const [showTop, setShowTop] = useState(true);
  const [showBottom, setShowBottom] = useState(true);
  const [showPours, setShowPours] = useState(true);
  const [showVias, setShowVias] = useState(true);
  const [showOutline, setShowOutline] = useState(true);
  const [showHeatmap, setShowHeatmap] = useState(true);
  const [selectedHotspotId, setSelectedHotspotId] = useState<string | null>(null);

  const [view, setView] = useState({ scale: 8, ox: 0, oy: 0 });
  const dragRef = useRef<{ active: boolean; sx: number; sy: number; ox: number; oy: number }>({
    active: false,
    sx: 0,
    sy: 0,
    ox: 0,
    oy: 0,
  });

  const fitView = useCallback(() => {
    const el = containerRef.current;
    if (!el) return;
    const w = el.clientWidth || 800;
    const h = el.clientHeight || 600;
    const bw = Math.max(1, data.bounds_mm.max_x - data.bounds_mm.min_x);
    const bh = Math.max(1, data.bounds_mm.max_y - data.bounds_mm.min_y);
    const scale = Math.min((w * 0.88) / bw, (h * 0.88) / bh);
    const cx = (data.bounds_mm.min_x + data.bounds_mm.max_x) / 2;
    const cy = (data.bounds_mm.min_y + data.bounds_mm.max_y) / 2;
    setView({
      scale,
      ox: w / 2 - cx * scale,
      oy: h / 2 + cy * scale,
    });
  }, [data.bounds_mm.min_x, data.bounds_mm.max_x, data.bounds_mm.min_y, data.bounds_mm.max_y]);

  useEffect(() => {
    fitView();
    const el = containerRef.current;
    const onResize = () => fitView();
    window.addEventListener("resize", onResize);
    let ro: ResizeObserver | null = null;
    if (el && typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(() => fitView());
      ro.observe(el);
    }
    return () => {
      window.removeEventListener("resize", onResize);
      ro?.disconnect();
    };
  }, [fitView]);

  useEffect(() => {
    setSelectedHotspotId(null);
  }, [data]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const el = containerRef.current;
    if (!canvas || !el) return;

    const dpr = window.devicePixelRatio || 1;
    const w = el.clientWidth || 800;
    const h = el.clientHeight || 600;
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    canvas.style.width = `${w}px`;
    canvas.style.height = `${h}px`;

    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    // Background
    ctx.fillStyle = "#0a0f18";
    ctx.fillRect(0, 0, w, h);

    const sx = (mmX: number) => mmX * view.scale + view.ox;
    const sy = (mmY: number) => -mmY * view.scale + view.oy;

    const gridMm = view.scale > 15 ? 2 : view.scale > 6 ? 5 : 10;
    ctx.strokeStyle = "rgba(148,163,184,0.06)";
    ctx.lineWidth = 1;
    const xStart = Math.floor((-view.ox / view.scale) / gridMm) * gridMm;
    const xEnd = Math.ceil(((w - view.ox) / view.scale) / gridMm) * gridMm;
    const yStart = Math.floor(((view.oy - h) / view.scale) / gridMm) * gridMm;
    const yEnd = Math.ceil((view.oy / view.scale) / gridMm) * gridMm;
    ctx.beginPath();
    for (let gx = xStart; gx <= xEnd; gx += gridMm) {
      const px = sx(gx);
      ctx.moveTo(px, 0);
      ctx.lineTo(px, h);
    }
    for (let gy = yStart; gy <= yEnd; gy += gridMm) {
      const py = sy(gy);
      ctx.moveTo(0, py);
      ctx.lineTo(w, py);
    }
    ctx.stroke();

    // Copper pours
    if (showPours) {
      for (const pour of data.pours) {
        if (pour.layer === "top" && !showTop) continue;
        if (pour.layer === "bottom" && !showBottom) continue;
        if (pour.pts.length < 3) continue;
        ctx.beginPath();
        ctx.moveTo(sx(pour.pts[0][0]), sy(pour.pts[0][1]));
        for (let i = 1; i < pour.pts.length; i++) {
          ctx.lineTo(sx(pour.pts[i][0]), sy(pour.pts[i][1]));
        }
        ctx.closePath();
        ctx.fillStyle =
          pour.layer === "top" ? "rgba(16, 185, 129, 0.14)" : "rgba(59, 130, 246, 0.14)";
        ctx.fill();
        ctx.strokeStyle =
          pour.layer === "top" ? "rgba(16, 185, 129, 0.30)" : "rgba(59, 130, 246, 0.30)";
        ctx.lineWidth = 0.7;
        ctx.stroke();
      }
    }

    // Unified heatmap (thermal) overlay: crisp FEA/thermal-camera grid tiles without radial blur
    const hasThermalMap = !!(thermal && thermal.thermal_map.length > 0);
    if (showHeatmap && hasThermalMap && thermal) {
      const minStep = (vals: number[], fallback: number) => {
        const sorted = Array.from(new Set(vals)).sort((a, b) => a - b);
        let best = Infinity;
        for (let i = 1; i < sorted.length; i++) {
          const d = sorted[i] - sorted[i - 1];
          if (d > 1e-3 && d < best) best = d;
        }
        return Number.isFinite(best) ? best : fallback;
      };
      const bw = Math.max(1, data.bounds_mm.max_x - data.bounds_mm.min_x);
      const bh = Math.max(1, data.bounds_mm.max_y - data.bounds_mm.min_y);
      const stepX = minStep(
        thermal.thermal_map.map((c) => c.x),
        bw / 36
      );
      const stepY = minStep(
        thermal.thermal_map.map((c) => c.y),
        bh / 26
      );
      const pw = stepX * view.scale;
      const ph = stepY * view.scale;
      for (const cell of thermal.thermal_map) {
        const px = sx(cell.x);
        const py = sy(cell.y);
        const q = Math.round(cell.intensity * 10) / 10;
        const [r, g, b] = thermalRgb(q);
        const alpha = Math.min(0.46, 0.12 + cell.intensity * 0.34);
        ctx.fillStyle = `rgba(${r}, ${g}, ${b}, ${alpha})`;
        ctx.fillRect(px - pw / 2, py - ph / 2, pw + 0.6, ph + 0.6);
      }
    } else if (showHeatmap && !hasThermalMap && heatmap.length > 0) {
      const minStep = (vals: number[], fallback: number) => {
        const sorted = Array.from(new Set(vals)).sort((a, b) => a - b);
        let best = Infinity;
        for (let i = 1; i < sorted.length; i++) {
          const d = sorted[i] - sorted[i - 1];
          if (d > 1e-3 && d < best) best = d;
        }
        return Number.isFinite(best) ? best : fallback;
      };
      const bw = Math.max(1, data.bounds_mm.max_x - data.bounds_mm.min_x);
      const bh = Math.max(1, data.bounds_mm.max_y - data.bounds_mm.min_y);
      const stepX = minStep(
        heatmap.map((c) => c.x),
        bw / 24
      );
      const stepY = minStep(
        heatmap.map((c) => c.y),
        bh / 18
      );
      const pw = stepX * view.scale;
      const ph = stepY * view.scale;
      for (const cell of heatmap) {
        const px = sx(cell.x);
        const py = sy(cell.y);
        const q = Math.round(cell.intensity * 10) / 10;
        const [r, g, b] = thermalRgb(q);
        const alpha = Math.min(0.44, 0.1 + cell.intensity * 0.34);
        ctx.fillStyle = `rgba(${r}, ${g}, ${b}, ${alpha})`;
        ctx.fillRect(px - pw / 2, py - ph / 2, pw + 0.6, ph + 0.6);
      }
    }

    const aggSet = new Set(selectedFinding?.aggressor_track_ids ?? []);
    const vicSet = new Set(selectedFinding?.victim_track_ids ?? []);
    const hiSet = new Set(selectedFinding?.highlight_track_ids ?? []);
    const hasSelection = !!selectedFinding;

    // Tracks
    ctx.lineCap = "round";
    for (const t of data.tracks) {
      if (t.layer === "top" && !showTop) continue;
      if (t.layer === "bottom" && !showBottom) continue;
      const isAgg = aggSet.has(t.id);
      const isVic = vicSet.has(t.id);
      const isHi = hiSet.has(t.id);
      if (isAgg || isVic || isHi) continue;

      ctx.beginPath();
      ctx.moveTo(sx(t.x1), sy(t.y1));
      ctx.lineTo(sx(t.x2), sy(t.y2));
      ctx.lineWidth = Math.max(0.9, t.w * view.scale);
      if (t.layer === "top") {
        ctx.strokeStyle = hasSelection ? "rgba(239, 68, 68, 0.22)" : "rgba(248, 113, 113, 0.65)";
      } else {
        ctx.strokeStyle = hasSelection ? "rgba(56, 189, 248, 0.22)" : "rgba(56, 189, 248, 0.65)";
      }
      ctx.stroke();
    }

    // Highlighted tracks on top
    if (hasSelection) {
      for (const t of data.tracks) {
        const isAgg = aggSet.has(t.id);
        const isVic = vicSet.has(t.id);
        const isHi = hiSet.has(t.id);
        if (!isAgg && !isVic && !isHi) continue;
        ctx.beginPath();
        ctx.moveTo(sx(t.x1), sy(t.y1));
        ctx.lineTo(sx(t.x2), sy(t.y2));
        ctx.lineWidth = Math.max(2.6, t.w * view.scale * 1.6);
        if (isAgg) {
          ctx.strokeStyle = "#ff4d4f";
          ctx.shadowColor = "#ff4d4f";
          ctx.shadowBlur = 8;
        } else if (isVic) {
          ctx.strokeStyle = "#22d3ee";
          ctx.shadowColor = "#22d3ee";
          ctx.shadowBlur = 8;
        } else {
          ctx.strokeStyle = "#facc15";
          ctx.shadowColor = "#facc15";
          ctx.shadowBlur = 6;
        }
        ctx.stroke();
        ctx.shadowBlur = 0;
      }
    }

    // Vias
    if (showVias) {
      for (const v of data.vias) {
        const px = sx(v.x);
        const py = sy(v.y);
        const r = Math.max(1.2, (v.d / 2) * view.scale * 1.5);
        ctx.beginPath();
        ctx.arc(px, py, r, 0, Math.PI * 2);
        ctx.fillStyle = "#cbd5e1";
        ctx.fill();
        ctx.beginPath();
        ctx.arc(px, py, r * 0.48, 0, Math.PI * 2);
        ctx.fillStyle = "#0a0f18";
        ctx.fill();
      }
    }

    // Board outline
    if (showOutline) {
      ctx.strokeStyle = "#f59e0b";
      ctx.lineWidth = 1.6;
      for (const path of data.outline) {
        if (path.length < 2) continue;
        ctx.beginPath();
        ctx.moveTo(sx(path[0][0]), sy(path[0][1]));
        for (let i = 1; i < path.length; i++) {
          ctx.lineTo(sx(path[i][0]), sy(path[i][1]));
        }
        ctx.stroke();
      }
    }

    // Thermal hotspot labels, pinpoint markers & selection ring
    if (thermal && (showHeatmap || selectedHotspotId)) {
      ctx.font = "600 10px Inter, 'Segoe UI', sans-serif";
      ctx.textBaseline = "middle";
      for (const h of thermal.hotspots) {
        const isSel = h.id === selectedHotspotId;
        if (!showHeatmap && !isSel) continue;
        const px = sx(h.x);
        const py = sy(h.y);
        const [r, g, b] = thermalRgb(Math.min(1, h.delta_t_c / 60));
        // Crisp pinpoint ring & center dot marking exact heat source
        const ringR = Math.max(4, 1.2 * view.scale);
        ctx.beginPath();
        ctx.arc(px, py, ringR, 0, Math.PI * 2);
        ctx.strokeStyle = `rgba(${r}, ${g}, ${b}, 0.9)`;
        ctx.lineWidth = isSel ? 2.2 : 1.1;
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(px, py, 2.2, 0, Math.PI * 2);
        ctx.fillStyle = `rgb(${r}, ${g}, ${b})`;
        ctx.fill();
        if (isSel) {
          ctx.beginPath();
          ctx.arc(px, py, Math.max(14, ringR + 5), 0, Math.PI * 2);
          ctx.strokeStyle = "#fb923c";
          ctx.lineWidth = 2.0;
          ctx.stroke();
        }
        const label = `${h.component} ${Math.round(h.temp_c)}°C`;
        const tw = ctx.measureText(label).width;
        const lx = px + 8;
        const ly = py - 10;
        ctx.fillStyle = "rgba(10, 15, 24, 0.84)";
        ctx.strokeStyle = `rgba(${r}, ${g}, ${b}, 0.85)`;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.roundRect(lx - 4, ly - 7, tw + 8, 14, 4);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = `rgb(${r}, ${g}, ${b})`;
        ctx.fillText(label, lx, ly);
      }
    }

    // Selected finding hotspot marker
    if (selectedFinding) {
      const [fx, fy] = selectedFinding.location_mm;
      const px = sx(fx);
      const py = sy(fy);
      ctx.beginPath();
      ctx.arc(px, py, 14, 0, Math.PI * 2);
      ctx.strokeStyle = "#fbbf24";
      ctx.lineWidth = 2;
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(px, py, 4, 0, Math.PI * 2);
      ctx.fillStyle = "#fef08a";
      ctx.fill();
    }
  }, [
    data,
    heatmap,
    thermal,
    selectedFinding,
    selectedHotspotId,
    view,
    showTop,
    showBottom,
    showPours,
    showVias,
    showOutline,
    showHeatmap,
  ]);

  const handleWheel = (e: React.WheelEvent<HTMLCanvasElement>) => {
    e.preventDefault();
    const rect = e.currentTarget.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const factor = e.deltaY < 0 ? 1.15 : 0.87;
    setView((prev) => {
      const nextScale = Math.max(1.5, Math.min(80, prev.scale * factor));
      const worldX = (mx - prev.ox) / prev.scale;
      const worldY = (prev.oy - my) / prev.scale;
      return {
        scale: nextScale,
        ox: mx - worldX * nextScale,
        oy: my + worldY * nextScale,
      };
    });
  };

  const levelMeta = thermal ? THERMAL_LEVEL_META[thermal.level] : null;
  const maxTempPct = thermal
    ? Math.max(0, Math.min(100, ((thermal.max_temp_c - 25) / 75) * 100))
    : 0;

  return (
    <div className="canvas-wrapper">
      <div className="canvas-toolbar">
        <label className="chip"><input type="checkbox" checked={showTop} onChange={(e) => setShowTop(e.target.checked)} /> 상면(Top)</label>
        <label className="chip"><input type="checkbox" checked={showBottom} onChange={(e) => setShowBottom(e.target.checked)} /> 하면(Bottom)</label>
        <label className="chip"><input type="checkbox" checked={showPours} onChange={(e) => setShowPours(e.target.checked)} /> 구리 포어</label>
        <label className="chip"><input type="checkbox" checked={showVias} onChange={(e) => setShowVias(e.target.checked)} /> 비아</label>
        <label className="chip"><input type="checkbox" checked={showOutline} onChange={(e) => setShowOutline(e.target.checked)} /> 외곽선</label>
        <label className="chip hot"><input type="checkbox" checked={showHeatmap} onChange={(e) => setShowHeatmap(e.target.checked)} /> 히트맵 (발열)</label>
        <button className="btn-sm" onClick={fitView}>보드 맞춤</button>
        <div className="legend">
          <span className="dot agg" /> 공격선(Aggressor)
          <span className="dot vic" /> 피해선(Victim)
        </div>
      </div>
      <div className="canvas-stage">
        {thermal && (
          <aside className="thermal-rail" aria-label="발열 정도 패널">
            <div className="thermal-head">
              <strong>발열 정도</strong>
              {levelMeta && (
                <span className={`thermal-badge ${thermal.level}`}>{levelMeta.label}</span>
              )}
            </div>
            <div className="thermal-kpi">
              <div className="thermal-peak" style={{ color: levelMeta?.color ?? "#e2e8f0" }}>
                {thermal.max_temp_c.toFixed(1)}°C
              </div>
              <div className="thermal-sub">
                <span>ΔT +{thermal.max_delta_t_c.toFixed(1)}°C</span>
                <span>평균 {thermal.avg_temp_c.toFixed(1)}°C</span>
                <span>총 {thermal.total_power_w.toFixed(2)} W</span>
              </div>
            </div>

            <div className="thermal-scale-wrap">
              <div className="thermal-ticks">
                <span>100°C</span>
                <span>60°C</span>
                <span>25°C</span>
              </div>
              <div className="thermal-bar">
                <div
                  className="thermal-needle"
                  style={{ bottom: `${maxTempPct}%` }}
                  title={`최고 ${thermal.max_temp_c.toFixed(1)}°C`}
                />
              </div>
            </div>

            <div className="thermal-section-title">주요 발열원 ({thermal.hotspots.length})</div>
            <div className="hotspot-list">
              {thermal.hotspots.map((h) => {
                const meterPct = Math.max(6, Math.min(100, ((h.temp_c - 25) / 75) * 100));
                const [r, g, b] = thermalRgb(Math.min(1, h.delta_t_c / 60));
                const active = selectedHotspotId === h.id;
                return (
                  <button
                    key={h.id}
                    type="button"
                    className={`hotspot-item ${active ? "active" : ""}`}
                    title={h.note}
                    onClick={() => setSelectedHotspotId(active ? null : h.id)}
                  >
                    <div className="hotspot-top">
                      <span className="hotspot-name">{h.component}</span>
                      <span className="hotspot-role">{h.role}</span>
                      <span className="hotspot-temp" style={{ color: `rgb(${r}, ${g}, ${b})` }}>
                        {h.temp_c.toFixed(1)}°C
                      </span>
                    </div>
                    <div className="hotspot-meter">
                      <div
                        className="hotspot-fill"
                        style={{
                          width: `${meterPct}%`,
                          background: `rgb(${r}, ${g}, ${b})`,
                        }}
                      />
                    </div>
                    <div className="hotspot-meta">
                      <span>{h.power_w.toFixed(2)} W</span>
                      <span>θJA {h.theta_ja_c_per_w.toFixed(0)} °C/W</span>
                    </div>
                  </button>
                );
              })}
            </div>
            <div className="thermal-foot">25°C 자연대류 추정</div>
          </aside>
        )}

        <div className="canvas-host" ref={containerRef}>
          <canvas
            ref={canvasRef}
            onWheel={handleWheel}
            onMouseDown={(e) => {
              dragRef.current = { active: true, sx: e.clientX, sy: e.clientY, ox: view.ox, oy: view.oy };
            }}
            onMouseMove={(e) => {
              if (!dragRef.current.active) return;
              const dx = e.clientX - dragRef.current.sx;
              const dy = e.clientY - dragRef.current.sy;
              setView((prev) => ({ ...prev, ox: dragRef.current.ox + dx, oy: dragRef.current.oy + dy }));
            }}
            onMouseUp={() => {
              dragRef.current.active = false;
            }}
            onMouseLeave={() => {
              dragRef.current.active = false;
            }}
          />
          {selectedFinding && (
            <div className="canvas-callout">
              <strong>{selectedFinding.title}</strong>
              <span>{selectedFinding.summary}</span>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
