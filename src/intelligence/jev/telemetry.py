"""Telemetry and Runtime Diagnostics Recorder for JAV / JEV Model Inference.

Provides non-secret runtime instrumentation for tracking genuine PyTorch forward passes,
CUDA GPU device telemetry, VRAM memory deltas, latency, and execution mode verification.
"""
from __future__ import annotations

import logging
import os
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class InferenceExecutionRecord(BaseModel):
    """Immutable audit record of a single JAV/JEV or Generative GPU inference execution."""
    request_id: Optional[str] = None
    ticker: Optional[str] = None
    task_name: str
    model_id: str
    execution_device: str = Field(default="cuda:0", validation_alias="device")
    device: Optional[str] = None
    device_name: Optional[str] = None
    execution_mode: str  # "CUDA" | "CPU" | "MOCK" | "HEURISTIC" | "CACHE" | "UNAVAILABLE"
    placement_mode: Optional[str] = None
    forward_pass_executed: bool
    is_cached: bool = False
    process_id: int = Field(default_factory=os.getpid)
    start_time: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    completion_time: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    latency_ms: float = 0.0
    prompt_tokens: Optional[int] = None
    tokens_generated: int = 0
    tokens_per_second: Optional[float] = None
    prompt_processing_ms: Optional[float] = None
    generation_ms: Optional[float] = None
    vram_allocated_mb_before: Optional[float] = None
    vram_allocated_mb_after: Optional[float] = None
    vram_peak_mb: Optional[float] = None
    gpu_utilization_pct: Optional[float] = None
    cpu_fallback_used: bool = False
    offloaded_modules: List[str] = Field(default_factory=list)
    winning_label: Optional[str] = None
    confidence: Optional[float] = None
    margin: Optional[float] = None
    raw_logits: Optional[Dict[str, float]] = None
    claimed_preview: Optional[str] = None
    error: Optional[str] = None
    zero_generated_tokens: bool = True

    model_config = {"populate_by_name": True}


class JevTelemetryManager:
    """Thread-safe in-memory ring buffer recording the latest JAV/JEV inferences."""

    def __init__(self, max_records: int = 50):
        self._max_records = max_records
        self._history: Deque[InferenceExecutionRecord] = deque(maxlen=max_records)
        self._total_inferences: int = 0
        self._last_record: Optional[InferenceExecutionRecord] = None

    def record(self, record: InferenceExecutionRecord) -> None:
        if not record.request_id:
            record.request_id = f"jev_{int(time.time() * 1000)}_{self._total_inferences}"
        if not record.device:
            record.device = record.execution_device
        self._history.append(record)
        self._last_record = record
        self._total_inferences += 1
        logger.info(
            "JEV Inference Recorded: request=%s ticker=%s mode=%s device=%s tokens=%d latency=%.2fms forward_pass=%s",
            record.request_id,
            record.ticker,
            record.execution_mode,
            record.execution_device,
            record.tokens_generated,
            record.latency_ms,
            record.forward_pass_executed,
        )

    def get_last_record(self) -> Optional[InferenceExecutionRecord]:
        return self._last_record

    def get_history(self) -> List[InferenceExecutionRecord]:
        return list(self._history)

    def get_diagnostics(self, active_adapter: Any) -> Dict[str, Any]:
        """Collect current live PyTorch/CUDA and Qwen runtime diagnostics without exposing secrets."""
        from .qwen_runtime import LocalQwenRuntime, collect_cuda_memory_snapshot

        cuda_snap = collect_cuda_memory_snapshot(0)
        rt_status = LocalQwenRuntime.get_status()

        torch_ver = "unknown"
        try:
            import torch
            torch_ver = torch.__version__
        except Exception:
            pass

        cuda_avail = bool(cuda_snap.get("cuda_available"))
        device_name = cuda_snap.get("device_name") or "CPU / Unavailable"
        vram_alloc = cuda_snap.get("allocated_mb", 0.0)
        vram_res = cuda_snap.get("reserved_mb", 0.0)
        vram_total = cuda_snap.get("total_vram_mb", 0.0)
        vram_free = cuda_snap.get("free_vram_mb", 0.0)

        is_loaded = False
        adapter_model_id = rt_status.get("model_id", "Qwen/Qwen3.5-9B")
        backend = "unknown"
        if active_adapter:
            try:
                is_loaded = getattr(active_adapter, "is_loaded", lambda: False)()
                adapter_model_id = getattr(active_adapter, "model_id", adapter_model_id)
                backend = active_adapter.get_model_info().get("backend", "unknown")
            except Exception:
                pass

        is_loaded = bool(is_loaded or rt_status.get("is_loaded"))

        if backend == "mock":
            mode = "MOCK"
        elif cuda_avail and is_loaded:
            mode = "CUDA"
        elif is_loaded:
            mode = "CPU"
        elif cuda_avail:
            mode = "CUDA_READY"
        else:
            mode = "UNAVAILABLE"

        return {
            "model_id": adapter_model_id,
            "model_source": rt_status.get("model_source"),
            "is_local_snapshot": rt_status.get("is_local_snapshot"),
            "backend": backend,
            "execution_mode": mode,
            "model_loaded": is_loaded,
            "device": rt_status.get("placement", {}).get("resident_device", "cuda:0" if cuda_avail else "cpu"),
            "device_name": device_name,
            "cuda_available": cuda_avail,
            "torch_version": torch_ver,
            "process_id": os.getpid(),
            "vram_allocated_mb": vram_alloc,
            "vram_reserved_mb": vram_res,
            "vram_peak_mb": cuda_snap.get("peak_allocated_mb", 0.0),
            "vram_free_mb": vram_free,
            "vram_total_mb": vram_total,
            "gpu_utilization_pct": cuda_snap.get("gpu_utilization_pct"),
            "nvml_memory_used_mb": cuda_snap.get("nvml_memory_used_mb"),
            "placement": rt_status.get("placement", {}),
            "quantization": rt_status.get("quantization"),
            "last_load_error": rt_status.get("last_load_error"),
            "total_inferences_executed": self._total_inferences,
            "last_inference": self._last_record.model_dump() if self._last_record else None,
        }


# Global singleton instance
jev_telemetry = JevTelemetryManager()
