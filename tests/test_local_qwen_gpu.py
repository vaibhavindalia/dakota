"""Verification tests for Dakota Local Qwen3.5-9B GPU runtime, routing, and telemetry."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.intelligence.jev.qwen_runtime import LocalQwenRuntime, resolve_qwen_model_source
from src.intelligence.jev.telemetry import InferenceExecutionRecord, JevTelemetryManager
from src.intelligence.provider import get_ai_provider, LocalQwenProvider, test_provider_connectivity as run_provider_diag


def test_resolve_qwen_model_source_does_not_return_dead_vdish_paths():
    src, is_local = resolve_qwen_model_source()
    assert "vdish" not in src.lower()
    if is_local:
        assert Path(src).is_dir()
        assert (Path(src) / "config.json").is_file()
    else:
        assert src == "Qwen/Qwen3.5-9B"


def test_telemetry_manager_tracks_tokens_and_vram():
    mgr = JevTelemetryManager(max_records=5)
    rec = InferenceExecutionRecord(
        ticker="INFY",
        task_name="qwen_generative_inference",
        model_id="Qwen/Qwen3.5-9B",
        device="cuda:0",
        device_name="NVIDIA GeForce RTX 4060 Laptop GPU",
        execution_mode="CUDA",
        placement_mode="CUDA_WITH_SELECTIVE_CPU_OFFLOAD",
        forward_pass_executed=True,
        latency_ms=420.5,
        prompt_tokens=120,
        tokens_generated=48,
        tokens_per_second=114.1,
        vram_allocated_mb_before=5200.0,
        vram_allocated_mb_after=5310.0,
        vram_peak_mb=5480.0,
        gpu_utilization_pct=88.0,
        cpu_fallback_used=False,
        zero_generated_tokens=False,
    )
    mgr.record(rec)
    last = mgr.get_last_record()
    assert last is not None
    assert last.tokens_generated == 48
    assert last.tokens_per_second == 114.1
    assert last.execution_mode == "CUDA"


def test_provider_connectivity_includes_local_qwen_diagnostics():
    diag = run_provider_diag()
    assert "local_qwen" in diag
    assert "priority_order" in diag
    assert diag["priority_order"][0] == "local_qwen_gpu"


def test_get_ai_provider_includes_local_qwen_when_cuda_ready():
    import torch

    _, is_local = resolve_qwen_model_source()
    if torch.cuda.is_available() and is_local:
        prov = get_ai_provider()
        chain_names = prov.get_status().get("priority_chain") or [prov.get_status().get("provider")]
        assert "local_qwen_gpu" in chain_names
        assert isinstance(LocalQwenProvider().get_status(), dict)


def test_conceptual_query_not_hijacked_by_portfolio_or_stopwords():
    from src.intelligence.retriever import IntelligenceRetriever

    retriever = IntelligenceRetriever()
    ent = retriever.extract_entities("Explain what a stock market portfolio is in three sentences.")
    assert ent["tickers"] == []
    assert ent["is_conceptual"] is True
    assert ent["is_portfolio"] is False
    items = retriever.retrieve("Explain what a stock market portfolio is in three sentences.")
    assert items == []


def test_runtime_status_resolves_local_snapshot_before_load():
    status = LocalQwenRuntime.get_status()
    _, expected_local = resolve_qwen_model_source()
    assert status["is_local_snapshot"] is expected_local
    assert "vdish" not in str(status["model_source"]).lower()
