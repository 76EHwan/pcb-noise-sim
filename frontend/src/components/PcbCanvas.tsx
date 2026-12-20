import { useEffect, useRef, useState } from "react";
import type { HeatmapCell, NoiseFinding, RenderData } from "../types";

interface Props {
  data: RenderData;
  heatmap: HeatmapCell[];
  selectedFinding: NoiseFinding | null;
}

export default function PcbCanvas({ data, heatmap, selectedFinding }: Props) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);

  const [showTop, setShowTop] = useState(true);
  const [showBottom, setShowBottom] = useState(true);
  const [showPours, setShowPours] = useState(true);
  const [showVias, setShowVias] = useState(true);
  const [showOutline, setShowOutline] = useState(true);
  const [showHeatmap, setShowHeatmap] = useState(true);

  const [view, setView] = useState({ scale: 8, ox: 0, oy: 0 });
  const dragRef = useRef<{ active: boolean; sx: number; sy: number; ox: number; oy: number }>({
    active: false,
    sx: 0,
    sy: 0,
    ox: 0,
    oy: 0,
  });

  const fitView = () => {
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
  };

  useEffect(() => {
    fitView();
    const onResize = () => fitView();
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data.bounds_mm.min_x, data.bounds_mm.max_x, data.bounds_mm.min_y, data.bounds_mm.max_y]);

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

    // Heatmap overlay
    if (showHeatmap && heatmap.length > 0) {
      const radius = Math.max(10, 3.6 * view.scale);
      for (const cell of heatmap) {
        const px = sx(cell.x);
        const py = sy(cell.y);
        const g = ctx.createRadialGradient(px, py, 0, px, py, radius);
        const a = Math.min(0.52, cell.intensity * 0.45);
        g.addColorStop(0, `rgba(255, 70, 50, ${a})`);
        g.addColorStop(0.5, `rgba(250, 204, 21, ${a * 0.55})`);
        g.addColorStop(1, "rgba(250, 204, 21, 0)");
        ctx.fillStyle = g;
        ctx.beginPath();
        ctx.arc(px, py, radius, 0, Math.PI * 2);
        ctx.fill();
      }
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
  }, [data, heatmap, selectedFinding, view, showTop, showBottom, showPours, showVias, showOutline, showHeatmap]);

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

  return (
    <div className="canvas-wrapper">
      <div className="canvas-toolbar">
        <label className="chip"><input type="checkbox" checked={showTop} onChange={(e) => setShowTop(e.target.checked)} /> 상면(Top)</label>
        <label className="chip"><input type="checkbox" checked={showBottom} onChange={(e) => setShowBottom(e.target.checked)} /> 하면(Bottom)</label>
        <label className="chip"><input type="checkbox" checked={showPours} onChange={(e) => setShowPours(e.target.checked)} /> 구리 포어</label>
        <label className="chip"><input type="checkbox" checked={showVias} onChange={(e) => setShowVias(e.target.checked)} /> 비아</label>
        <label className="chip"><input type="checkbox" checked={showOutline} onChange={(e) => setShowOutline(e.target.checked)} /> 외곽선</label>
        <label className="chip hot"><input type="checkbox" checked={showHeatmap} onChange={(e) => setShowHeatmap(e.target.checked)} /> 히트맵</label>
        <button className="btn-sm" onClick={fitView}>보드 맞춤</button>
        <div className="legend">
          <span className="dot agg" /> 공격선(Aggressor)
          <span className="dot vic" /> 피해선(Victim)
        </div>
      </div>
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
      </div>
      {selectedFinding && (
        <div className="canvas-callout">
          <strong>{selectedFinding.title}</strong>
          <span>{selectedFinding.summary}</span>
        </div>
      )}
    </div>
  );
}
