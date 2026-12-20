from __future__ import annotations

import json
import os
from typing import Any

import httpx

from app.ir.models import NetBinding, NoiseFinding, PinSignal

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
DEFAULT_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5-coder:7b")


async def check_ollama_status(timeout_s: float = 2.0) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            resp = await client.get(f"{OLLAMA_URL}/api/tags")
            resp.raise_for_status()
            data = resp.json()
            models = [m.get("name", "") for m in data.get("models", []) if m.get("name")]
            active = DEFAULT_MODEL if DEFAULT_MODEL in models else (models[0] if models else DEFAULT_MODEL)
            return {
                "available": True,
                "url": OLLAMA_URL,
                "models": models,
                "default_model": active,
            }
    except Exception as exc:
        return {
            "available": False,
            "url": OLLAMA_URL,
            "models": [],
            "default_model": DEFAULT_MODEL,
            "error": str(exc),
        }


async def llm_match_unmatched_pins(
    unmatched_pins: list[PinSignal],
    candidate_pcb_nets: list[str],
    model: str | None = None,
) -> dict[str, Any]:
    if not unmatched_pins or not candidate_pcb_nets:
        return {"model": model or DEFAULT_MODEL, "suggestions": [], "note": "Nothing to match."}

    # Keep prompt compact for fast local CPU inference
    pin_lines = [
        {"pin": p.pin, "label": p.label, "signal": p.signal, "category": p.category}
        for p in unmatched_pins[:25]
    ]
    net_candidates = [n for n in candidate_pcb_nets if not n.startswith("$")][:140]

    prompt = (
        "You are an embedded hardware engineer mapping STM32 firmware pins to PCB net names.\n"
        "Return STRICT JSON with key \"matches\" containing a list of objects:\n"
        "{\"firmware_pin\": \"...\", \"pcb_net\": \"...\", \"confidence\": 0.0-1.0, \"reason\": \"short reason\"}\n"
        "Only map pins when you have a genuine match in candidate_pcb_nets. Never invent net names.\n\n"
        f"unmatched_pins: {json.dumps(pin_lines, ensure_ascii=False)}\n"
        f"candidate_pcb_nets: {json.dumps(net_candidates, ensure_ascii=False)}\n"
    )

    chosen_model = model or DEFAULT_MODEL
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(
            f"{OLLAMA_URL}/api/generate",
            json={
                "model": chosen_model,
                "prompt": prompt,
                "format": "json",
                "stream": False,
                "options": {"temperature": 0.1, "num_ctx": 4096},
            },
        )
        resp.raise_for_status()
        payload = resp.json()

    raw_text = payload.get("response", "{}")
    parsed = json.loads(raw_text) if isinstance(raw_text, str) else {}
    raw_matches = parsed.get("matches", []) if isinstance(parsed, dict) else []

    net_set = set(candidate_pcb_nets)
    pin_map = {p.pin.upper(): p for p in unmatched_pins}
    suggestions: list[dict[str, Any]] = []
    for item in raw_matches:
        if not isinstance(item, dict):
            continue
        fp = str(item.get("firmware_pin", "")).upper()
        pn = str(item.get("pcb_net", ""))
        if fp not in pin_map or pn not in net_set:
            continue
        p = pin_map[fp]
        conf = max(0.0, min(1.0, float(item.get("confidence", 0.5))))
        suggestions.append(
            NetBinding(
                firmware_pin=p.pin,
                firmware_label=p.label or p.signal,
                pcb_net=pn,
                confidence=round(conf, 2),
                source="llm",
                role=p.role,
                category=p.category,
                freq_hz=p.freq_hz,
                rise_time_ns=p.rise_time_ns,
                reason=str(item.get("reason", "Suggested by local LLM")),
            ).model_dump()
        )

    return {"model": chosen_model, "suggestions": suggestions}


async def llm_generate_advice(
    findings: list[NoiseFinding],
    mcu_part: str,
    model: str | None = None,
) -> dict[str, Any]:
    if not findings:
        return {"model": model or DEFAULT_MODEL, "advice": "No noise findings to analyze."}

    compact = [
        {
            "domain": f.domain,
            "severity": f.severity,
            "score": f.score,
            "title": f.title,
            "nets": f.nets,
            "metrics": f.metrics,
        }
        for f in findings[:10]
    ]

    prompt = (
        f"You are a senior hardware/EMI engineer advising on a {mcu_part} PCB.\n"
        "Based ONLY on the physical analysis findings below, write a concise, actionable Korean engineering guide:\n"
        "1. Immediate firmware mitigations (STM32 HAL: GPIO_SPEED_FREQ_*, timer/PWM, ADC sampling time, spread spectrum)\n"
        "2. Next-rev PCB layout fixes\n"
        "3. Bench verification checklist (oscilloscope / near-field probe)\n\n"
        f"Findings JSON:\n{json.dumps(compact, ensure_ascii=False)}\n"
    )

    chosen_model = model or DEFAULT_MODEL
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(
            f"{OLLAMA_URL}/api/generate",
            json={
                "model": chosen_model,
                "prompt": prompt,
                "stream": False,
                "options": {"temperature": 0.25, "num_ctx": 4096},
            },
        )
        resp.raise_for_status()
        payload = resp.json()

    return {
        "model": chosen_model,
        "advice": payload.get("response", "").strip(),
    }
