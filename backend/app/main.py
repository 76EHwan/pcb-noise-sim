from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from app.engine.analyzer import analyze_board_and_firmware
from app.engine.spice_runner import find_ngspice_bin, run_crosstalk_spice
from app.ir.models import AnalysisReport, NoiseFinding, PinSignal, SpiceResult, StackupConfig
from app.llm.ollama_client import check_ollama_status, llm_generate_advice, llm_match_unmatched_pins

load_dotenv()

REPO_ROOT = Path(__file__).resolve().parents[2]
BENCHMARK_GERBER_ZIP = os.environ.get(
    "BENCHMARK_GERBER_ZIP",
    str(REPO_ROOT / "samples" / "blackpill_stm32f411_demo_gerber.zip"),
)
BENCHMARK_IOC = os.environ.get(
    "BENCHMARK_IOC",
    str(REPO_ROOT / "samples" / "blackpill_stm32f411_demo.ioc"),
)

app = FastAPI(title="pcb-noise-sim API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class AnalyzePathsRequest(BaseModel):
    gerber_zip_path: str = Field(default=BENCHMARK_GERBER_ZIP)
    ioc_path: str = Field(default=BENCHMARK_IOC)
    stackup: StackupConfig | None = None
    user_overrides: dict[str, str] | None = None
    auto_detect_layers: bool = False


class SpiceSimulateRequest(BaseModel):
    aggressor_net: str = "AGG"
    victim_net: str = "VIC"
    parallel_length_mm: float = Field(default=8.0, gt=0.1, le=300.0)
    min_gap_mm: float = Field(default=0.25, gt=0.05, le=10.0)
    freq_hz: float = Field(default=1e6, gt=100.0, le=500e6)
    rise_time_ns: float = Field(default=2.5, ge=0.5, le=50.0)
    v_swing_v: float = Field(default=3.3, ge=0.5, le=60.0)
    trace_width_mm: float = Field(default=0.25, ge=0.05, le=5.0)
    stackup: StackupConfig | None = None


class LlmMatchRequest(BaseModel):
    unmatched_pins: list[PinSignal]
    pcb_nets: list[str]
    model: str | None = None


class LlmAdviseRequest(BaseModel):
    findings: list[NoiseFinding]
    mcu_part: str = "STM32H743VIT6"
    model: str | None = None


@app.get("/api/health")
async def health() -> dict[str, Any]:
    ngspice_path = find_ngspice_bin()
    ollama = await check_ollama_status(timeout_s=1.5)
    return {
        "status": "ok",
        "benchmark_available": Path(BENCHMARK_GERBER_ZIP).exists() and Path(BENCHMARK_IOC).exists(),
        "benchmark_paths": {
            "gerber_zip_path": BENCHMARK_GERBER_ZIP,
            "ioc_path": BENCHMARK_IOC,
        },
        "ngspice": {
            "available": ngspice_path is not None,
            "path": ngspice_path,
        },
        "ollama": ollama,
    }


@app.post("/api/analyze/paths", response_model=AnalysisReport)
def analyze_paths(req: AnalyzePathsRequest) -> AnalysisReport:
    try:
        return analyze_board_and_firmware(
            gerber_zip_path=req.gerber_zip_path,
            ioc_path=req.ioc_path,
            stackup=req.stackup,
            user_overrides=req.user_overrides,
            auto_detect_layers=req.auto_detect_layers,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Analysis failed: {exc}") from exc


@app.post("/api/analyze/upload", response_model=AnalysisReport)
async def analyze_upload(
    gerber_zip: UploadFile = File(...),
    ioc_file: UploadFile = File(...),
    layer_count: int | None = Form(None),
    board_thickness_mm: float = Form(1.6),
    dielectric_er: float = Form(4.4),
) -> AnalysisReport:
    with tempfile.TemporaryDirectory() as td:
        z_path = Path(td) / (gerber_zip.filename or "board.zip")
        i_path = Path(td) / (ioc_file.filename or "firmware.ioc")
        with z_path.open("wb") as f:
            shutil.copyfileobj(gerber_zip.file, f)
        with i_path.open("wb") as f:
            shutil.copyfileobj(ioc_file.file, f)
        auto_detect = layer_count is None
        stackup = StackupConfig(
            layer_count=2 if layer_count is None else layer_count,
            board_thickness_mm=board_thickness_mm,
            dielectric_er=dielectric_er,
        )
        try:
            return analyze_board_and_firmware(
                str(z_path),
                str(i_path),
                stackup=stackup,
                auto_detect_layers=auto_detect,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Upload analysis failed: {exc}") from exc


@app.post("/api/simulate/crosstalk", response_model=SpiceResult)
def simulate_crosstalk(req: SpiceSimulateRequest) -> SpiceResult:
    try:
        return run_crosstalk_spice(
            aggressor_net=req.aggressor_net,
            victim_net=req.victim_net,
            parallel_length_mm=req.parallel_length_mm,
            min_gap_mm=req.min_gap_mm,
            freq_hz=req.freq_hz,
            rise_time_ns=req.rise_time_ns,
            v_swing_v=req.v_swing_v,
            trace_width_mm=req.trace_width_mm,
            stackup=req.stackup,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"SPICE simulation failed: {exc}") from exc


@app.post("/api/llm/match")
async def llm_match(req: LlmMatchRequest) -> dict[str, Any]:
    status = await check_ollama_status(timeout_s=1.5)
    if not status["available"]:
        raise HTTPException(status_code=503, detail="Ollama server is not reachable at localhost:11434")
    try:
        return await llm_match_unmatched_pins(
            unmatched_pins=req.unmatched_pins,
            candidate_pcb_nets=req.pcb_nets,
            model=req.model or status["default_model"],
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Ollama match failed: {exc}") from exc


@app.post("/api/llm/advise")
async def llm_advise(req: LlmAdviseRequest) -> dict[str, Any]:
    status = await check_ollama_status(timeout_s=1.5)
    if not status["available"]:
        raise HTTPException(status_code=503, detail="Ollama server is not reachable at localhost:11434")
    try:
        return await llm_generate_advice(
            findings=req.findings,
            mcu_part=req.mcu_part,
            model=req.model or status["default_model"],
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Ollama advice failed: {exc}") from exc
