import { useState } from "react";
import type { NetBinding, NoiseFinding, PinSignal } from "../types";

interface Props {
  bindings: NetBinding[];
  unmatchedPins: PinSignal[];
  pcbNets: string[];
  findings: NoiseFinding[];
  mcuPart: string;
  ollamaAvailable: boolean;
  ollamaModel: string;
  onApplySuggestions: (suggestions: NetBinding[]) => void;
}

const ROLE_LABELS: Record<NetBinding["role"], string> = {
  aggressor: "공격선",
  victim: "피해선",
  power: "전원",
  ground: "GND",
  control: "제어",
};

const SOURCE_LABELS: Record<NetBinding["source"], string> = {
  exact: "정확",
  heuristic: "추론",
  llm: "LLM",
  user: "사용자",
};

export default function MappingPanel({
  bindings,
  unmatchedPins,
  pcbNets,
  findings,
  mcuPart,
  ollamaAvailable,
  ollamaModel,
  onApplySuggestions,
}: Props) {
  const [matching, setMatching] = useState(false);
  const [advising, setAdvising] = useState(false);
  const [advice, setAdvice] = useState<string>("");
  const [statusMsg, setStatusMsg] = useState<string>("");
  const [filter, setFilter] = useState("");

  const runLlmMatch = async () => {
    setMatching(true);
    setStatusMsg("");
    try {
      const resp = await fetch("/api/llm/match", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ unmatched_pins: unmatchedPins, pcb_nets: pcbNets, model: ollamaModel }),
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: "LLM 핀 매칭에 실패했습니다." }));
        setStatusMsg(err.detail || "LLM 핀 매칭에 실패했습니다.");
        return;
      }
      const data = await resp.json();
      const sugs: NetBinding[] = data.suggestions || [];
      onApplySuggestions(sugs);
      setStatusMsg(`${data.model} 모델이 ${sugs.length}개의 핀 매핑을 새로 제안했습니다.`);
    } finally {
      setMatching(false);
    }
  };

  const runLlmAdvise = async () => {
    setAdvising(true);
    setStatusMsg("");
    try {
      const resp = await fetch("/api/llm/advise", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ findings, mcu_part: mcuPart, model: ollamaModel }),
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: "AI 개선 가이드 생성에 실패했습니다." }));
        setStatusMsg(err.detail || "AI 개선 가이드 생성에 실패했습니다.");
        return;
      }
      const data = await resp.json();
      setAdvice(data.advice || "");
    } finally {
      setAdvising(false);
    }
  };

  const filtered = bindings.filter((b) => {
    const q = filter.trim().toLowerCase();
    if (!q) return true;
    return (
      b.pcb_net.toLowerCase().includes(q) ||
      (b.firmware_pin || "").toLowerCase().includes(q) ||
      b.firmware_label.toLowerCase().includes(q) ||
      b.role.toLowerCase().includes(q) ||
      ROLE_LABELS[b.role].includes(q)
    );
  });

  return (
    <div className="panel-body">
      <div className="llm-actions">
        <button className="btn-primary" onClick={runLlmMatch} disabled={matching || !ollamaAvailable || unmatchedPins.length === 0}>
          {matching ? "매칭 중..." : `로컬 LLM 핀 매칭 (미매칭 ${unmatchedPins.length}개)`}
        </button>
        <button className="btn-secondary" onClick={runLlmAdvise} disabled={advising || !ollamaAvailable || findings.length === 0}>
          {advising ? "생성 중..." : "AI 개선 가이드 생성"}
        </button>
      </div>
      {!ollamaAvailable && (
        <div className="muted small">Ollama가 오프라인 상태입니다. ({ollamaModel} 사용을 위해 로컬에서 Ollama를 실행해 주세요.)</div>
      )}
      {statusMsg && <div className="status-note">{statusMsg}</div>}

      {advice && (
        <div className="advice-box">
          <div className="advice-title">로컬 LLM 엔지니어링 가이드 ({ollamaModel})</div>
          <pre>{advice}</pre>
        </div>
      )}

      <input
        className="search-input"
        placeholder="핀, 라벨, 넷 이름, 역할 검색..."
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
      />

      <div className="table-wrap">
        <table className="map-table">
          <thead>
            <tr>
              <th>MCU 핀</th>
              <th>PCB 넷</th>
              <th>역할</th>
              <th>출처</th>
            </tr>
          </thead>
          <tbody>
            {filtered.map((b, idx) => (
              <tr key={`${b.firmware_pin ?? "board"}-${b.pcb_net}-${idx}`}>
                <td>
                  <div>{b.firmware_pin ?? "—"}</div>
                  <div className="muted tiny">{b.firmware_label}</div>
                </td>
                <td><b>{b.pcb_net}</b></td>
                <td><span className={`role-tag ${b.role}`}>{ROLE_LABELS[b.role]}</span></td>
                <td><span className={`src-tag ${b.source}`}>{SOURCE_LABELS[b.source]}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
