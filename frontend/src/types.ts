export interface StackupConfig {
  layer_count: number;
  board_thickness_mm: number;
  copper_thickness_um: number;
  dielectric_er: number;
  dielectric_height_mm?: number | null;
}

export interface BoundsMM {
  min_x: number;
  min_y: number;
  max_x: number;
  max_y: number;
}

export interface PinSignal {
  pin: string;
  label: string;
  signal: string;
  peripheral: string;
  role: "aggressor" | "victim" | "power" | "ground" | "control";
  category: string;
  freq_hz: number | null;
  rise_time_ns: number;
  gpio_speed: string | null;
  notes: string;
}

export interface NetBinding {
  firmware_pin: string | null;
  firmware_label: string;
  pcb_net: string;
  confidence: number;
  source: "exact" | "heuristic" | "llm" | "user";
  role: "aggressor" | "victim" | "power" | "ground" | "control";
  category: string;
  freq_hz: number | null;
  rise_time_ns: number;
  v_swing_v: number;
  reason: string;
}

export interface NoiseFinding {
  id: string;
  domain: "crosstalk" | "si" | "pi" | "emi";
  severity: "critical" | "high" | "medium" | "low";
  score: number;
  title: string;
  summary: string;
  nets: string[];
  location_mm: [number, number];
  highlight_track_ids: number[];
  aggressor_track_ids: number[];
  victim_track_ids: number[];
  metrics: Record<string, number | string | string[]>;
  recommendation: string;
}

export interface HeatmapCell {
  x: number;
  y: number;
  intensity: number;
  dominant_domain: "crosstalk" | "si" | "pi" | "emi";
}

export interface ThermalHotspot {
  id: string;
  component: string;
  role: string;
  x: number;
  y: number;
  power_w: number;
  theta_ja_c_per_w: number;
  delta_t_c: number;
  temp_c: number;
  note: string;
}

export interface ThermalCell {
  x: number;
  y: number;
  temp_c: number;
  delta_t_c: number;
  intensity: number;
}

export interface ThermalSummary {
  ambient_c: number;
  max_temp_c: number;
  avg_temp_c: number;
  max_delta_t_c: number;
  total_power_w: number;
  level: "cool" | "warm" | "hot" | "critical";
  hotspots: ThermalHotspot[];
  thermal_map: ThermalCell[];
  note: string;
}

export interface SpiceResult {
  aggressor_net: string;
  victim_net: string;
  freq_hz: number;
  rise_time_ns: number;
  v_swing_v: number;
  coupling_cm_pf: number;
  coupling_lm_nh: number;
  parallel_length_mm: number;
  min_gap_mm: number;
  v_peak_mv: number;
  v_pp_mv: number;
  time_us: number[];
  v_aggressor_v: number[];
  v_victim_mv: number[];
  fft_freq_mhz: number[];
  fft_mag_mv: number[];
  ngspice_used: boolean;
  solver_message: string;
}

export interface RenderData {
  bounds_mm: BoundsMM;
  outline: number[][][];
  tracks: { id: number; layer: string; x1: number; y1: number; x2: number; y2: number; w: number; net: string }[];
  pours: { id: number; layer: string; net: string; pts: number[][] }[];
  vias: { x: number; y: number; d: number; net: string }[];
}

export interface AnalysisReport {
  board_summary: {
    name: string;
    source_type: string;
    width_mm: number;
    height_mm: number;
    track_count: number;
    via_count: number;
    pour_count: number;
    component_count: number;
    pad_count: number;
    named_net_count: number;
    total_net_count: number;
    has_netlist_source: boolean;
    max_temp_c?: number;
    thermal_level?: "cool" | "warm" | "hot" | "critical";
    finding_counts_by_domain: Record<string, number>;
    finding_counts_by_severity: Record<string, number>;
  };
  signal_summary: {
    mcu_part: string;
    mcu_package: string;
    sysclk_mhz: number;
    configured_pin_count: number;
    matched_pin_count: number;
    unmatched_pin_count: number;
    bus_names: string[];
  };
  bindings: NetBinding[];
  unmatched_pins: PinSignal[];
  pcb_nets: string[];
  findings: NoiseFinding[];
  heatmap: HeatmapCell[];
  thermal?: ThermalSummary;
  top_crosstalk_spice: SpiceResult | null;
  render_data: RenderData;
  stackup: StackupConfig;
  warnings: string[];
}

export interface HealthStatus {
  status: string;
  benchmark_available: boolean;
  benchmark_paths: { gerber_zip_path: string; ioc_path: string };
  ngspice: { available: boolean; path: string | null };
  ollama: { available: boolean; url: string; models: string[]; default_model: string };
}
