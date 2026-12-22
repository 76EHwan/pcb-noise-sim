from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class StackupConfig(BaseModel):
    layer_count: int = Field(default=2, ge=1, le=16)
    board_thickness_mm: float = Field(default=1.6, gt=0.1, le=6.0)
    copper_thickness_um: float = Field(default=35.0, gt=5.0, le=210.0)
    dielectric_er: float = Field(default=4.4, gt=1.0, le=15.0)
    dielectric_height_mm: float | None = Field(default=None, gt=0.01)

    @property
    def effective_h_mm(self) -> float:
        """Height from outer signal layer to nearest reference plane (mm)."""
        if self.dielectric_height_mm is not None:
            return self.dielectric_height_mm
        if self.layer_count <= 2:
            # 2-layer board: reference plane is opposite side (~board thickness minus copper)
            return max(0.1, self.board_thickness_mm - 2.0 * (self.copper_thickness_um / 1000.0))
        # Typical 4+ layer prepreg stackup approximation
        return max(0.1, min(0.35, self.board_thickness_mm / (self.layer_count * 1.5)))


class BoundsMM(BaseModel):
    min_x: float
    min_y: float
    max_x: float
    max_y: float


class ComponentIR(BaseModel):
    name: str
    layer: str  # "T" | "B"
    x: float
    y: float
    angle: float = 0.0


class PadIR(BaseModel):
    pin_name: str
    component: str
    x: float
    y: float
    layer: str  # "T" | "B" | "ALL"
    net: str | None = None
    size_x: float = 0.5
    size_y: float = 0.5
    hole_size_mm: float = 0.0
    pad_type: str = "SMD"
    angle: float = 0.0
    shape: str = "R"


class ViaIR(BaseModel):
    x: float
    y: float
    drill_mm: float
    net: str | None = None


class TrackIR(BaseModel):
    id: int
    layer: str  # "top" | "bottom" | "inner1" ...
    x1: float
    y1: float
    x2: float
    y2: float
    width_mm: float
    net: str | None = None


class CopperPourIR(BaseModel):
    id: int
    layer: str
    net: str | None = None
    polygon: list[tuple[float, float]]
    area_mm2: float


class NetSummaryIR(BaseModel):
    track_count: int = 0
    total_length_mm: float = 0.0
    via_count: int = 0
    pad_count: int = 0
    pour_count: int = 0


class BoardIR(BaseModel):
    name: str
    source_type: Literal["gerber_zip", "epro", "kicad"] = "gerber_zip"
    bounds_mm: BoundsMM
    stackup: StackupConfig
    outline: list[list[tuple[float, float]]] = Field(default_factory=list)
    components: list[ComponentIR] = Field(default_factory=list)
    pads: list[PadIR] = Field(default_factory=list)
    vias: list[ViaIR] = Field(default_factory=list)
    tracks: list[TrackIR] = Field(default_factory=list)
    copper_pours: list[CopperPourIR] = Field(default_factory=list)
    nets: dict[str, NetSummaryIR] = Field(default_factory=dict)
    has_netlist_source: bool = False
    warnings: list[str] = Field(default_factory=list)


SignalRole = Literal["aggressor", "victim", "power", "ground", "control"]
SignalCategory = Literal[
    "pwm",
    "high_speed_comm",
    "adc",
    "analog",
    "clock",
    "gpio",
    "power",
    "ground",
    "switching",
]


class PinSignal(BaseModel):
    pin: str
    label: str = ""
    signal: str = ""
    peripheral: str = ""
    role: SignalRole = "control"
    category: SignalCategory = "gpio"
    freq_hz: float | None = None
    rise_time_ns: float = 5.0
    gpio_speed: str | None = None
    notes: str = ""


class BusIR(BaseModel):
    name: str
    kind: str  # "SDMMC" | "SPI" | "I2C" | "USB" | "USART"
    freq_hz: float | None = None
    pins: list[str] = Field(default_factory=list)
    signals: list[str] = Field(default_factory=list)


class SignalIR(BaseModel):
    mcu_part: str
    mcu_package: str = ""
    sysclk_hz: float = 0.0
    clocks: dict[str, float] = Field(default_factory=dict)
    pins: list[PinSignal] = Field(default_factory=list)
    buses: list[BusIR] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class NetBinding(BaseModel):
    firmware_pin: str | None = None
    firmware_label: str = ""
    pcb_net: str
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    source: Literal["exact", "heuristic", "llm", "user"] = "exact"
    role: SignalRole = "control"
    category: SignalCategory = "gpio"
    freq_hz: float | None = None
    rise_time_ns: float = 5.0
    v_swing_v: float = 3.3
    reason: str = ""


class NoiseFinding(BaseModel):
    id: str
    domain: Literal["crosstalk", "si", "pi", "emi"]
    severity: Literal["critical", "high", "medium", "low"]
    score: float = Field(ge=0.0, le=100.0)
    title: str
    summary: str
    nets: list[str] = Field(default_factory=list)
    location_mm: tuple[float, float] = (0.0, 0.0)
    highlight_track_ids: list[int] = Field(default_factory=list)
    aggressor_track_ids: list[int] = Field(default_factory=list)
    victim_track_ids: list[int] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    recommendation: str = ""


class HeatmapCell(BaseModel):
    x: float
    y: float
    intensity: float = Field(ge=0.0, le=1.0)
    dominant_domain: Literal["crosstalk", "si", "pi", "emi"]


class ThermalHotspotIR(BaseModel):
    id: str
    component: str
    role: str
    x: float
    y: float
    power_w: float
    theta_ja_c_per_w: float
    delta_t_c: float
    temp_c: float
    note: str = ""


class ThermalCell(BaseModel):
    x: float
    y: float
    temp_c: float
    delta_t_c: float
    intensity: float = Field(ge=0.0, le=1.0)


class ThermalSummaryIR(BaseModel):
    ambient_c: float = 25.0
    max_temp_c: float = 25.0
    avg_temp_c: float = 25.0
    max_delta_t_c: float = 0.0
    total_power_w: float = 0.0
    level: Literal["cool", "warm", "hot", "critical"] = "cool"
    hotspots: list[ThermalHotspotIR] = Field(default_factory=list)
    thermal_map: list[ThermalCell] = Field(default_factory=list)
    note: str = ""


class SpiceResult(BaseModel):
    aggressor_net: str
    victim_net: str
    freq_hz: float
    rise_time_ns: float
    v_swing_v: float = 3.3
    coupling_cm_pf: float
    coupling_lm_nh: float
    parallel_length_mm: float
    min_gap_mm: float
    v_peak_mv: float
    v_pp_mv: float
    time_us: list[float]
    v_aggressor_v: list[float]
    v_victim_mv: list[float]
    fft_freq_mhz: list[float]
    fft_mag_mv: list[float]
    ngspice_used: bool = False
    solver_message: str = ""


class RenderTrack(BaseModel):
    id: int
    layer: str
    x1: float
    y1: float
    x2: float
    y2: float
    w: float
    net: str


class RenderPour(BaseModel):
    id: int
    layer: str
    net: str
    pts: list[list[float]]


class RenderVia(BaseModel):
    x: float
    y: float
    d: float
    net: str


class RenderData(BaseModel):
    bounds_mm: BoundsMM
    outline: list[list[list[float]]]
    tracks: list[RenderTrack]
    pours: list[RenderPour]
    vias: list[RenderVia]


class AnalysisReport(BaseModel):
    board_summary: dict[str, Any]
    signal_summary: dict[str, Any]
    bindings: list[NetBinding]
    unmatched_pins: list[PinSignal]
    pcb_nets: list[str]
    findings: list[NoiseFinding]
    heatmap: list[HeatmapCell]
    thermal: ThermalSummaryIR = Field(default_factory=ThermalSummaryIR)
    top_crosstalk_spice: SpiceResult | None = None
    render_data: RenderData
    stackup: StackupConfig
    warnings: list[str] = Field(default_factory=list)
