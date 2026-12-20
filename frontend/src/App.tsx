import { useEffect, useState } from "react";
import MappingPanel from "./components/MappingPanel";
import PcbCanvas from "./components/PcbCanvas";
import SpicePanel from "./components/SpicePanel";
import type { AnalysisReport, HealthStatus, NetBinding, NoiseFinding } from "./types";

type Tab = "findings" | "spice" | "mapping";
type DomainFilter = "all" | "crosstalk" | "si" | "pi" | "emi";

const DOMAIN_LABELS: Record<DomainFilter, string> = {
  all: "전체",
  crosstalk: "크로스토크",
  si: "SI",
  pi: "PI",
  emi: "EMI",
};

const SEVERITY_LABELS: Record<NoiseFinding["severity"], string> = {
  critical: "치명",
  high: "높음",
  medium: "보통",
  low: "낮음",
};

export default function App() {
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [report, setReport] = useState<AnalysisReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string>("");
  const [tab, setTab] = useState<Tab>("findings");
  const [domainFilter, setDomainFilter] = useState<DomainFilter>("all");
  const [selectedFinding, setSelectedFinding] = useState<NoiseFinding | null>(null);
  const [layerCount, setLayerCount] = useState(2);
  const [boardThicknessMm, setBoardThicknessMm] = useState(1.6);

  useEffect(() => {
    fetch("/api/health")
      .then((r) => r.json())
      .then((d: HealthStatus) => setHealth(d))
      .catch(() => setHealth(null));
  }, []);

  const loadBenchmark = async () => {
    setLoading(true);
    setError("");
    try {
      const resp = await fetch("/api/analyze/paths", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          stackup: {
            layer_count: layerCount,
            board_thickness_mm: boardThicknessMm,
            copper_thickness_um: 35,
            dielectric_er: 4.4,
          },
        }),
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: "분석 요청에 실패했습니다." }));
        throw new Error(err.detail || "분석 요청에 실패했습니다.");
      }
      const data: AnalysisReport = await resp.json();
      setReport(data);
      setSelectedFinding(data.findings[0] ?? null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  };

  const handleUpload = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const zf = form.get("gerber_zip") as File | null;
    const ic = form.get("ioc_file") as File | null;
    if (!zf?.size || !ic?.size) {
      setError("거버 .zip 파일과 STM32 .ioc 파일을 모두 선택해 주세요.");
      return;
    }
    form.set("layer_count", String(layerCount));
    form.set("board_thickness_mm", String(boardThicknessMm));
    setLoading(true);
    setError("");
    try {
      const resp = await fetch("/api/analyze/upload", { method: "POST", body: form });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: "업로드 분석에 실패했습니다." }));
        throw new Error(err.detail || "업로드 분석에 실패했습니다.");
      }
      const data: AnalysisReport = await resp.json();
      setReport(data);
      setSelectedFinding(data.findings[0] ?? null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  };

  const visibleFindings = (report?.findings ?? []).filter(
    (f) => domainFilter === "all" || f.domain === domainFilter
  );

  const applyLlmSuggestions = (sugs: NetBinding[]) => {
    if (!report || sugs.length === 0) return;
    const matchedPins = new Set(sugs.map((s) => s.firmware_pin));
    setReport({
      ...report,
      bindings: [...sugs, ...report.bindings],
      unmatched_pins: report.unmatched_pins.filter((p) => !matchedPins.has(p.pin)),
    });
  };

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <div className="brand-dot" />
          <div>
            <h1>pcb-noise-sim</h1>
            <span className="muted tiny">펌웨어 연동 PCB 노이즈 통합 분석기</span>
          </div>
        </div>

        <div className="controls">
          <label className="stack-select">
            적층 수:
            <select value={layerCount} onChange={(e) => setLayerCount(Number(e.target.value))}>
              <option value={2}>2층</option>
              <option value={4}>4층</option>
              <option value={6}>6층</option>
              <option value={8}>8층</option>
            </select>
          </label>
          <label className="stack-select">
            PCB 두께:
            <select
              value={boardThicknessMm}
              onChange={(e) => setBoardThicknessMm(Number(e.target.value))}
            >
              <option value={0.6}>0.6 mm</option>
              <option value={0.8}>0.8 mm</option>
              <option value={1.0}>1.0 mm</option>
              <option value={1.2}>1.2 mm</option>
              <option value={1.6}>1.6 mm</option>
              <option value={2.0}>2.0 mm</option>
            </select>
          </label>
          <button className="btn-primary" onClick={loadBenchmark} disabled={loading}>
            {loading ? "데모 보드 분석 중..." : "데모 보드 불러오기 (STM32 Black Pill)"}
          </button>
          <div className="badges">
            <span className={`pill ${health?.ngspice.available ? "ok" : "warn"}`}>
              ngspice {health?.ngspice.available ? "준비됨" : "오프라인"}
            </span>
            <span className={`pill ${health?.ollama.available ? "ok" : "warn"}`}>
              Ollama {health?.ollama.available ? health.ollama.default_model : "오프라인"}
            </span>
          </div>
        </div>
      </header>

      {error && <div className="error-bar">{error}</div>}

      {!report ? (
        <main className="empty-state">
          <div className="welcome-card">
            <h2>PCB 레이아웃 + 펌웨어 통합 노이즈 분석</h2>
            <p>
              거버(Gerber) ZIP과 STM32 <code>.ioc</code> 파일만으로 크로스토크, 신호 무결성(SI),
              전원 무결성(PI), EMI 귀환 경로 위험을 진단합니다. 실시간{" "}
              <code>ngspice</code> 결합 RLC 시뮬레이션과 로컬 Ollama 기반 분석을 함께 제공합니다.
            </p>
            <div className="welcome-actions">
              <button className="btn-primary lg" onClick={loadBenchmark} disabled={loading}>
                {loading ? "데모 보드 분석 중..." : "데모 보드 불러오기 (STM32 Black Pill)"}
              </button>
            </div>
            <form className="upload-form" onSubmit={handleUpload}>
              <div className="upload-row">
                <label>
                  거버 ZIP 파일
                  <input type="file" name="gerber_zip" accept=".zip" />
                </label>
                <label>
                  STM32 .ioc 파일
                  <input type="file" name="ioc_file" accept=".ioc" />
                </label>
              </div>
              <button className="btn-secondary" type="submit" disabled={loading}>
                커스텀 보드 업로드 및 분석
              </button>
            </form>
          </div>
        </main>
      ) : (
        <main className="workspace">
          <section className="left-pane">
            <div className="summary-strip">
              <div><span className="muted">보드:</span> <b>{report.board_summary.name}</b> ({report.board_summary.width_mm}×{report.board_summary.height_mm} mm)</div>
              <div><span className="muted">스택업:</span> <b>{report.stackup.layer_count}층 · {report.stackup.board_thickness_mm}mm</b></div>
              <div><span className="muted">MCU:</span> <b>{report.signal_summary.mcu_part}</b> ({report.signal_summary.sysclk_mhz} MHz)</div>
              <div><span className="muted">트랙:</span> <b>{report.board_summary.track_count}</b>개</div>
              <div><span className="muted">매칭:</span> <b>{report.signal_summary.matched_pin_count}/{report.signal_summary.configured_pin_count}</b>핀</div>
              <div><span className="muted">리스크:</span> <b>{report.findings.length}</b>건</div>
            </div>
            <PcbCanvas
              data={report.render_data}
              heatmap={report.heatmap}
              selectedFinding={selectedFinding}
            />
          </section>

          <aside className="right-pane">
            <div className="tabs">
              <button className={tab === "findings" ? "active" : ""} onClick={() => setTab("findings")}>
                리스크 진단 ({report.findings.length})
              </button>
              <button className={tab === "spice" ? "active" : ""} onClick={() => setTab("spice")}>
                SPICE 시뮬레이션
              </button>
              <button className={tab === "mapping" ? "active" : ""} onClick={() => setTab("mapping")}>
                핀 매핑 &amp; 로컬 LLM
              </button>
            </div>

            {tab === "findings" && (
              <div className="panel-body">
                <div className="filter-row">
                  {(["all", "crosstalk", "si", "pi", "emi"] as DomainFilter[]).map((d) => (
                    <button
                      key={d}
                      className={`chip-btn ${domainFilter === d ? "active" : ""}`}
                      onClick={() => setDomainFilter(d)}
                    >
                      {DOMAIN_LABELS[d]}
                    </button>
                  ))}
                </div>
                <div className="finding-list">
                  {visibleFindings.map((f) => (
                    <div
                      key={f.id}
                      className={`finding-card ${selectedFinding?.id === f.id ? "selected" : ""}`}
                      onClick={() => setSelectedFinding(f)}
                    >
                      <div className="fc-top">
                        <span className={`sev ${f.severity}`}>{SEVERITY_LABELS[f.severity]}</span>
                        <span className="dom">{DOMAIN_LABELS[f.domain]}</span>
                        <span className="score">{f.score.toFixed(0)}점</span>
                      </div>
                      <div className="fc-title">{f.title}</div>
                      <div className="fc-desc">{f.summary}</div>
                      <div className="fc-rec">{f.recommendation}</div>
                      {f.domain === "crosstalk" && (
                        <button
                          className="btn-link"
                          onClick={(ev) => {
                            ev.stopPropagation();
                            setSelectedFinding(f);
                            setTab("spice");
                          }}
                        >
                          이 신호 쌍을 ngspice로 시뮬레이션 →
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )}

            {tab === "spice" && (
              <SpicePanel
                initialResult={report.top_crosstalk_spice}
                selectedFinding={selectedFinding}
                stackup={report.stackup}
              />
            )}

            {tab === "mapping" && (
              <MappingPanel
                bindings={report.bindings}
                unmatchedPins={report.unmatched_pins}
                pcbNets={report.pcb_nets}
                findings={report.findings}
                mcuPart={report.signal_summary.mcu_part}
                ollamaAvailable={!!health?.ollama.available}
                ollamaModel={health?.ollama.default_model ?? "qwen2.5-coder:7b"}
                onApplySuggestions={applyLlmSuggestions}
              />
            )}
          </aside>
        </main>
      )}
    </div>
  );
}
