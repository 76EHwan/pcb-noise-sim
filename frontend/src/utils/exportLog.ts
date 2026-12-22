import type { AnalysisReport, NoiseFinding } from "../types";

export type ExportLogFormat = "json" | "md" | "csv";

const DOMAIN_LABELS: Record<string, string> = {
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

export function sanitizeFilename(name: string): string {
  const cleaned = name.replace(/[<>:"/\\|?*\x00-\x1f]/g, "_").trim();
  return cleaned || "pcb-noise-sim";
}

export function formatTimestampForFilename(date: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return (
    `${date.getFullYear()}${pad(date.getMonth() + 1)}${pad(date.getDate())}` +
    `-${pad(date.getHours())}${pad(date.getMinutes())}${pad(date.getSeconds())}`
  );
}

function escapeCsvCell(value: unknown): string {
  const str = value === null || value === undefined ? "" : String(value);
  if (/[",\r\n]/.test(str)) {
    return `"${str.replace(/"/g, '""')}"`;
  }
  return str;
}

export function buildDiagnosticLogJson(
  report: AnalysisReport,
  findings: NoiseFinding[],
  domainFilter: string
): string {
  const payload = {
    exported_at: new Date().toISOString(),
    domain_filter: domainFilter,
    board_summary: report.board_summary,
    signal_summary: report.signal_summary,
    stackup: report.stackup,
    warnings: report.warnings,
    findings_count: findings.length,
    findings,
    thermal: report.thermal
      ? {
          ambient_c: report.thermal.ambient_c,
          max_temp_c: report.thermal.max_temp_c,
          avg_temp_c: report.thermal.avg_temp_c,
          max_delta_t_c: report.thermal.max_delta_t_c,
          total_power_w: report.thermal.total_power_w,
          level: report.thermal.level,
          note: report.thermal.note,
          hotspots: report.thermal.hotspots,
        }
      : undefined,
    bindings: report.bindings,
    unmatched_pins: report.unmatched_pins,
    top_crosstalk_spice: report.top_crosstalk_spice,
  };
  return JSON.stringify(payload, null, 2);
}

export function buildDiagnosticLogMarkdown(
  report: AnalysisReport,
  findings: NoiseFinding[],
  domainFilter: string
): string {
  const bs = report.board_summary;
  const ss = report.signal_summary;
  const st = report.stackup;
  const lines: string[] = [];

  lines.push(`# ${bs.name} 리스크 진단 로그`);
  lines.push("");
  lines.push(`- **내보내기 시각**: ${new Date().toLocaleString("ko-KR")}`);
  lines.push(`- **필터**: ${DOMAIN_LABELS[domainFilter] ?? domainFilter} (${findings.length}건)`);
  lines.push(`- **보드 크기**: ${bs.width_mm} × ${bs.height_mm} mm`);
  lines.push(`- **스택업**: ${st.layer_count}층, 두께 ${st.board_thickness_mm} mm, 동박 ${st.copper_thickness_um} µm, Er=${st.dielectric_er}`);
  lines.push(`- **MCU**: ${ss.mcu_part} (${ss.sysclk_mhz} MHz)`);
  lines.push(`- **트랙 / 비아 / 포어**: ${bs.track_count} / ${bs.via_count} / ${bs.pour_count}`);
  lines.push(`- **핀 매칭**: ${ss.matched_pin_count}/${ss.configured_pin_count}`);
  if (report.thermal) {
    lines.push(
      `- **추정 발열**: 최고 ${report.thermal.max_temp_c.toFixed(1)}°C (ΔT +${report.thermal.max_delta_t_c.toFixed(1)}°C, 평균 ${report.thermal.avg_temp_c.toFixed(1)}°C, 총 ${report.thermal.total_power_w.toFixed(2)} W, 등급: ${report.thermal.level})`
    );
  }
  lines.push("");

  if (report.thermal && report.thermal.hotspots.length > 0) {
    lines.push(`## 주요 발열원 (${report.thermal.hotspots.length}개)`);
    lines.push("");
    for (const h of report.thermal.hotspots) {
      lines.push(
        `- **${h.component}** (${h.role}): ${h.temp_c.toFixed(1)}°C (ΔT +${h.delta_t_c.toFixed(1)}°C, ${h.power_w.toFixed(2)} W, θJA ${h.theta_ja_c_per_w.toFixed(1)} °C/W) — ${h.note}`
      );
    }
    lines.push("");
  }

  if (report.warnings.length > 0) {
    lines.push("## 경고");
    lines.push("");
    for (const w of report.warnings) {
      lines.push(`- ${w}`);
    }
    lines.push("");
  }

  lines.push(`## 리스크 진단 목록 (${findings.length}건)`);
  lines.push("");

  if (findings.length === 0) {
    lines.push("표시할 진단 항목이 없습니다.");
    lines.push("");
    return lines.join("\n");
  }

  findings.forEach((f, idx) => {
    const sev = SEVERITY_LABELS[f.severity] ?? f.severity;
    const dom = DOMAIN_LABELS[f.domain] ?? f.domain;
    const [lx, ly] = f.location_mm;
    lines.push(`### ${idx + 1}. [${sev} · ${dom} · ${f.score.toFixed(1)}점] ${f.title}`);
    lines.push("");
    lines.push(`- **ID**: \`${f.id}\``);
    lines.push(`- **넷**: ${f.nets.length > 0 ? f.nets.map((n) => `\`${n}\``).join(", ") : "-"}`);
    lines.push(`- **위치**: (${lx.toFixed(2)}, ${ly.toFixed(2)}) mm`);
    lines.push(`- **내용**: ${f.summary}`);
    if (f.metrics && Object.keys(f.metrics).length > 0) {
      lines.push(`- **지표**: \`${JSON.stringify(f.metrics)}\``);
    }
    lines.push(`- **권고**: ${f.recommendation}`);
    lines.push("");
  });

  return lines.join("\n");
}

export function buildDiagnosticLogCsv(findings: NoiseFinding[]): string {
  const header = [
    "id",
    "domain",
    "severity",
    "score",
    "title",
    "nets",
    "location_x_mm",
    "location_y_mm",
    "summary",
    "recommendation",
    "metrics_json",
  ];
  const rows = [header.join(",")];
  for (const f of findings) {
    rows.push(
      [
        f.id,
        f.domain,
        f.severity,
        f.score.toFixed(1),
        f.title,
        f.nets.join("; "),
        f.location_mm[0].toFixed(3),
        f.location_mm[1].toFixed(3),
        f.summary,
        f.recommendation,
        JSON.stringify(f.metrics ?? {}),
      ]
        .map(escapeCsvCell)
        .join(",")
    );
  }
  return `\uFEFF${rows.join("\r\n")}\r\n`;
}

export function downloadTextFile(content: string, filename: string, mimeType: string): void {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

export function exportDiagnosticLog(
  report: AnalysisReport,
  findings: NoiseFinding[],
  domainFilter: string,
  format: ExportLogFormat
): void {
  const safeName = sanitizeFilename(report.board_summary.name);
  const ts = formatTimestampForFilename();
  const base = `${safeName}_risk-log_${ts}`;

  if (format === "json") {
    downloadTextFile(
      buildDiagnosticLogJson(report, findings, domainFilter),
      `${base}.json`,
      "application/json;charset=utf-8"
    );
    return;
  }
  if (format === "md") {
    downloadTextFile(
      buildDiagnosticLogMarkdown(report, findings, domainFilter),
      `${base}.md`,
      "text/markdown;charset=utf-8"
    );
    return;
  }
  downloadTextFile(buildDiagnosticLogCsv(findings), `${base}.csv`, "text/csv;charset=utf-8");
}
