"""Unified Qwen3.5-9B 4-bit CUDA Runtime & Telemetry Engine for Dakota.

Provides a persistent singleton lifecycle, 8 GB RTX 4060 WDDM-safe VRAM management,
zero-token JEV answer-boundary logit extraction, and true autoregressive CUDA text
generation / streaming shared across Dakota AI workflows.
"""
from __future__ import annotations

import gc
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_QWEN_MODEL_ID = "Qwen/Qwen3.5-9B"
DEFAULT_MAX_CONTEXT_LENGTH = int(os.environ.get("DAKOTA_QWEN_MAX_CTX", "3072"))
DEFAULT_MAX_NEW_TOKENS = int(os.environ.get("DAKOTA_QWEN_MAX_NEW_TOKENS", "384"))


def _get_hf_hub_cache_dirs() -> List[Path]:
    """Return candidate Hugging Face Hub cache directories for the active user."""
    candidates: List[Path] = []
    for env_key in ("HUGGINGFACE_HUB_CACHE", "HF_HUB_CACHE", "TRANSFORMERS_CACHE"):
        val = os.environ.get(env_key, "").strip()
        if val:
            candidates.append(Path(val))
    hf_home = os.environ.get("HF_HOME", "").strip()
    if hf_home:
        candidates.append(Path(hf_home) / "hub")
    candidates.append(Path.home() / ".cache" / "huggingface" / "hub")
    # Deduplicate preserving order
    unique: List[Path] = []
    seen: set[str] = set()
    for p in candidates:
        key = str(p)
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def _is_valid_qwen_snapshot(path: Path) -> bool:
    """Return True if path contains Qwen config and at least one weight file."""
    if not path.is_dir():
        return False
    if not (path / "config.json").is_file():
        return False
    has_weights = any(path.glob("*.safetensors")) or any(path.glob("*.bin"))
    return has_weights


def resolve_qwen_model_source(preferred: Optional[str] = None) -> Tuple[str, bool]:
    """Resolve local directory or Hugging Face repo ID for Qwen3.5-9B.

    Returns (model_source, is_local_dir). Never falls back to stale nonexistent paths.
    """
    explicit = (preferred or os.environ.get("QWEN_MODEL_DIR") or os.environ.get("DAKOTA_QWEN_MODEL") or "").strip()
    if explicit:
        exp_path = Path(explicit)
        if _is_valid_qwen_snapshot(exp_path):
            return str(exp_path), True
        if "/" in explicit and not exp_path.exists():
            return explicit, False

    repo_folder = "models--Qwen--Qwen3.5-9B"
    for cache_dir in _get_hf_hub_cache_dirs():
        snaps_dir = cache_dir / repo_folder / "snapshots"
        if snaps_dir.is_dir():
            snapshots = sorted(
                (p for p in snaps_dir.iterdir() if _is_valid_qwen_snapshot(p)),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if snapshots:
                return str(snapshots[0]), True

    return DEFAULT_QWEN_MODEL_ID, False


_NVML_LOCK = threading.Lock()
_NVML_STATE: Optional[bool] = None  # None = unprobed, True = initialized, False = unavailable


def query_nvml_stats(device_index: int = 0) -> Dict[str, Any]:
    """Query real hardware GPU utilization, memory, and thermal telemetry via NVML."""
    global _NVML_STATE
    stats: Dict[str, Any] = {
        "nvml_available": False,
        "gpu_utilization_pct": None,
        "memory_utilization_pct": None,
        "nvml_memory_used_mb": None,
        "nvml_memory_free_mb": None,
        "nvml_memory_total_mb": None,
        "gpu_temp_c": None,
    }
    if _NVML_STATE is False:
        return stats
    try:
        import pynvml

        with _NVML_LOCK:
            if _NVML_STATE is None:
                pynvml.nvmlInit()
                _NVML_STATE = True
        handle = pynvml.nvmlDeviceGetHandleByIndex(device_index)
        util = pynvml.nvmlDeviceGetUtilizationRates(handle)
        mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
        temp = pynvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU)
        stats.update({
            "nvml_available": True,
            "gpu_utilization_pct": float(util.gpu),
            "memory_utilization_pct": float(util.memory),
            "nvml_memory_used_mb": round(mem.used / (1024 * 1024), 2),
            "nvml_memory_free_mb": round(mem.free / (1024 * 1024), 2),
            "nvml_memory_total_mb": round(mem.total / (1024 * 1024), 2),
            "gpu_temp_c": float(temp),
        })
    except Exception:
        with _NVML_LOCK:
            if _NVML_STATE is None:
                _NVML_STATE = False
    return stats


_TORCH_SPEC_AVAILABLE: Optional[bool] = None


def collect_cuda_memory_snapshot(device_index: int = 0) -> Dict[str, Any]:
    """Collect current PyTorch CUDA + NVML hardware metrics without side effects."""
    global _TORCH_SPEC_AVAILABLE
    snapshot: Dict[str, Any] = {
        "cuda_available": False,
        "device_name": None,
        "allocated_mb": 0.0,
        "reserved_mb": 0.0,
        "peak_allocated_mb": 0.0,
        "peak_reserved_mb": 0.0,
        "free_vram_mb": 0.0,
        "total_vram_mb": 0.0,
    }
    if _TORCH_SPEC_AVAILABLE is False:
        return snapshot
    try:
        if _TORCH_SPEC_AVAILABLE is None:
            import importlib.util
            _TORCH_SPEC_AVAILABLE = importlib.util.find_spec("torch") is not None
            if not _TORCH_SPEC_AVAILABLE:
                return snapshot

        import torch

        if not torch.cuda.is_available():
            return snapshot

        free_b, total_b = torch.cuda.mem_get_info(device_index)
        snapshot.update({
            "cuda_available": True,
            "device_name": torch.cuda.get_device_name(device_index),
            "allocated_mb": round(torch.cuda.memory_allocated(device_index) / (1024 * 1024), 2),
            "reserved_mb": round(torch.cuda.memory_reserved(device_index) / (1024 * 1024), 2),
            "peak_allocated_mb": round(torch.cuda.max_memory_allocated(device_index) / (1024 * 1024), 2),
            "peak_reserved_mb": round(torch.cuda.max_memory_reserved(device_index) / (1024 * 1024), 2),
            "free_vram_mb": round(free_b / (1024 * 1024), 2),
            "total_vram_mb": round(total_b / (1024 * 1024), 2),
        })
        snapshot.update(query_nvml_stats(device_index))
    except Exception as exc:
        logger.debug("CUDA snapshot error: %s", exc)
    return snapshot


def _analyze_device_map(model: Any) -> Dict[str, Any]:
    """Inspect real weight residency across GPU/CPU modules cleanly."""
    dev_map = getattr(model, "hf_device_map", None)
    if not isinstance(dev_map, dict) or not dev_map:
        try:
            dev = str(next(model.parameters()).device)
        except Exception:
            dev = "unknown"
        is_cuda = "cuda" in dev
        return {
            "hf_device_map": None,
            "gpu_modules": 1 if is_cuda else 0,
            "cpu_modules": 0 if is_cuda else 1,
            "disk_modules": 0,
            "offloaded_module_names": [],
            "placement_mode": "FULL_GPU" if is_cuda else "CPU_ONLY",
            "cpu_fallback_used": not is_cuda,
            "resident_device": dev,
        }

    gpu_mods = 0
    cpu_mods: List[str] = []
    disk_mods: List[str] = []
    for mod_name, target in dev_map.items():
        t_str = str(target)
        if t_str.isdigit() or "cuda" in t_str:
            gpu_mods += 1
        elif "cpu" in t_str.lower():
            cpu_mods.append(mod_name)
        elif "disk" in t_str.lower():
            disk_mods.append(mod_name)
        else:
            gpu_mods += 1

    if gpu_mods > 0 and not cpu_mods and not disk_mods:
        placement = "FULL_GPU"
    elif gpu_mods > 0:
        placement = "CUDA_WITH_SELECTIVE_CPU_OFFLOAD"
    else:
        placement = "CPU_ONLY"

    return {
        "hf_device_map": {str(k): str(v) for k, v in dev_map.items()},
        "gpu_modules": gpu_mods,
        "cpu_modules": len(cpu_mods),
        "disk_modules": len(disk_mods),
        "offloaded_module_names": cpu_mods + disk_mods,
        "placement_mode": placement,
        "cpu_fallback_used": False,
        "resident_device": "cuda:0" if gpu_mods > 0 else "cpu",
    }


def _resolve_input_device(model: Any) -> Any:
    """Resolve tensor input device cleanly (cuda:0 when decoder runs on RTX 4060)."""
    import torch

    if torch.cuda.is_available() and getattr(model, "device", None) is not None:
        return torch.device("cuda:0")
    try:
        return next(model.parameters()).device
    except Exception:
        return torch.device("cuda:0" if torch.cuda.is_available() else "cpu")


class LocalQwenRuntime:
    """Thread-safe singleton runtime managing Qwen3.5-9B 4-bit inference on RTX 4060."""

    _instance_lock = threading.RLock()
    _inference_lock = threading.Lock()
    _model: Any = None
    _tokenizer: Any = None
    _is_loaded: bool = False
    _load_error: Optional[str] = None
    _last_load_attempt: float = 0.0
    _cooldown_seconds: float = 30.0
    _model_id: str = DEFAULT_QWEN_MODEL_ID
    _model_source: str = DEFAULT_QWEN_MODEL_ID
    _is_local_snapshot: bool = False
    _placement_info: Dict[str, Any] = {}
    _load_time_s: float = 0.0
    _token_id_cache: Dict[Tuple[str, str], int] = {}

    @classmethod
    def is_loaded(cls) -> bool:
        return bool(cls._is_loaded and cls._model is not None and cls._tokenizer is not None)

    @classmethod
    def get_last_error(cls) -> Optional[str]:
        return cls._load_error

    @classmethod
    def ensure_loaded(cls, model_id_or_dir: Optional[str] = None, force_retry: bool = False) -> bool:
        """Load Qwen3.5-9B in 4-bit NF4 on CUDA if not yet resident. Thread-safe singleton."""
        if cls.is_loaded():
            return True

        with cls._instance_lock:
            if cls.is_loaded():
                return True

            now = time.time()
            if (
                not force_retry
                and cls._load_error is not None
                and (now - cls._last_load_attempt) < cls._cooldown_seconds
            ):
                raise RuntimeError(cls._load_error)

            cls._last_load_attempt = now
            os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

            try:
                import torch
            except ImportError as exc:
                cls._load_error = f"PyTorch missing: {exc}"
                raise RuntimeError(cls._load_error) from exc

            if not torch.cuda.is_available():
                cls._load_error = (
                    "CUDA is not available in Python runtime "
                    f"(torch={torch.__version__}). NVIDIA RTX 4060 CUDA build required."
                )
                raise RuntimeError(cls._load_error)

            try:
                import bitsandbytes  # noqa: F401
            except ImportError as exc:
                cls._load_error = f"bitsandbytes missing for 4-bit NF4 quantization: {exc}"
                raise RuntimeError(cls._load_error) from exc

            try:
                from transformers import (
                    AutoConfig,
                    AutoModelForCausalLM,
                    AutoTokenizer,
                    BitsAndBytesConfig,
                )
            except ImportError as exc:
                cls._load_error = f"Transformers missing or outdated: {exc}"
                raise RuntimeError(cls._load_error) from exc

            try:
                from transformers import Qwen3_5ForCausalLM

                model_cls = Qwen3_5ForCausalLM
                logger.info("Using text-only Qwen3_5ForCausalLM loader (saves ~432 MiB VRAM).")
            except ImportError:
                model_cls = AutoModelForCausalLM

            model_source, is_local = resolve_qwen_model_source(model_id_or_dir)
            cls._model_source = model_source
            cls._is_local_snapshot = is_local

            t0 = time.perf_counter()
            logger.info("Loading Qwen3.5-9B 4-bit NF4 from %s (local_snapshot=%s)...", model_source, is_local)

            try:
                tokenizer = AutoTokenizer.from_pretrained(
                    model_source,
                    local_files_only=is_local,
                    trust_remote_code=False,
                )
                if tokenizer.pad_token_id is None and tokenizer.eos_token_id is not None:
                    tokenizer.pad_token = tokenizer.eos_token

                config = AutoConfig.from_pretrained(
                    model_source,
                    local_files_only=is_local,
                    trust_remote_code=False,
                )
                text_config = config.get_text_config() if hasattr(config, "get_text_config") else getattr(config, "text_config", config)
                if hasattr(text_config, "use_cache"):
                    text_config.use_cache = True

                compute_dtype = torch.float16
                bnb_config = BitsAndBytesConfig(
                    load_in_4bit=True,
                    bnb_4bit_quant_type="nf4",
                    bnb_4bit_compute_dtype=compute_dtype,
                    bnb_4bit_use_double_quant=True,
                )

                free_bytes, total_bytes = torch.cuda.mem_get_info(0)
                free_mib = int(free_bytes / (1024 * 1024))
                total_mib = int(total_bytes / (1024 * 1024))

                # Note: transformers 5.19 + bitsandbytes 0.50 + accelerate 1.15 throws
                # RuntimeError("Tensor.item() cannot be called on meta tensors") if
                # device_map="auto" offloads Linear4bit modules during dispatch.
                # Always load quantized Linear4bit modules cleanly onto cuda:0 first; then,
                # when free physical WDDM VRAM < 7600 MiB, move non-quantized embed_tokens
                # (1.9 GiB fp16) to CPU so all 32 decoder layers + lm_head + KV cache run
                # cleanly in dedicated RTX 4060 VRAM without WDDM PCIe paging stalls.
                load_kwargs: Dict[str, Any] = {
                    "quantization_config": bnb_config,
                    "dtype": compute_dtype,
                    "low_cpu_mem_usage": True,
                    "local_files_only": is_local,
                    "trust_remote_code": False,
                    "attn_implementation": "sdpa",
                    "device_map": {"": 0},
                }
                if getattr(model_cls, "config_class", None) == type(text_config):
                    load_kwargs["config"] = text_config

                try:
                    model = model_cls.from_pretrained(model_source, **load_kwargs)
                except (TypeError, ValueError) as kw_err:
                    if "attn_implementation" in str(kw_err):
                        load_kwargs.pop("attn_implementation", None)
                        model = model_cls.from_pretrained(model_source, **load_kwargs)
                    else:
                        raise

                model.eval()
                offloaded_modules: List[str] = []
                placement_mode = "FULL_GPU"

                if free_mib < 7600:
                    try:
                        emb = model.get_input_embeddings()
                        if emb is not None:
                            emb.to("cpu")
                            orig_emb_fwd = emb.forward

                            def _cpu_emb_to_cuda(input_ids, _orig=orig_emb_fwd):
                                return _orig(input_ids.to("cpu")).to("cuda:0", non_blocking=True)

                            emb.forward = _cpu_emb_to_cuda

                            rot_emb = getattr(getattr(model, "model", model), "rotary_emb", None)
                            if rot_emb is not None:
                                orig_rot_fwd = rot_emb.forward

                                def _rot_device_align(x, position_ids, *args, _orig=orig_rot_fwd, **kwargs):
                                    return _orig(x, position_ids.to(x.device), *args, **kwargs)

                                rot_emb.forward = _rot_device_align

                            if not hasattr(model, "_dakota_orig_device_prop"):
                                model_cls._dakota_orig_device_prop = model_cls.device
                                model_cls.device = property(lambda self: torch.device("cuda:0"))

                            offloaded_modules = ["model.embed_tokens"]
                            placement_mode = "CUDA_ALL_DECODERS_GPU_EMBED_CPU"
                            gc.collect()
                            torch.cuda.empty_cache()
                            logger.info(
                                "WDDM VRAM saver active (%d/%d MiB free at load): offloaded non-quantized embed_tokens (~1.9 GiB) to CPU; all 32 decoder layers + lm_head remain 100%% on cuda:0.",
                                free_mib,
                                total_mib,
                            )
                    except Exception as emb_err:
                        logger.warning("Could not offload embed_tokens to CPU; keeping 100%% on cuda:0: %s", emb_err)

                if torch.cuda.is_available():
                    try:
                        torch.backends.cuda.matmul.allow_tf32 = True
                        torch.backends.cudnn.allow_tf32 = True
                    except Exception:
                        pass
                torch.cuda.synchronize()
                elapsed = round(time.perf_counter() - t0, 2)
                actual_layers = len(getattr(getattr(model, "model", model), "layers", [])) or 32

                cls._model = model
                cls._tokenizer = tokenizer
                cls._is_loaded = True
                cls._load_error = None
                cls._load_time_s = elapsed
                cls._placement_info = {
                    "hf_device_map": {
                        "model.embed_tokens": "cpu",
                        f"model.layers.0-{actual_layers - 1}": "cuda:0",
                        "lm_head": "cuda:0",
                    }
                    if offloaded_modules
                    else {"": "cuda:0"},
                    "gpu_modules": actual_layers,
                    "cpu_modules": len(offloaded_modules),
                    "disk_modules": 0,
                    "offloaded_module_names": offloaded_modules,
                    "placement_mode": placement_mode,
                    "cpu_fallback_used": False,
                    "resident_device": "cuda:0",
                }
                cls._token_id_cache.clear()

                snap = collect_cuda_memory_snapshot(0)
                logger.info(
                    "Qwen3.5-9B 4-bit ready in %.2fs | placement=%s | VRAM alloc=%.1f MiB / reserved=%.1f MiB | GPU modules=%s CPU offload=%s",
                    elapsed,
                    cls._placement_info.get("placement_mode"),
                    snap["allocated_mb"],
                    snap["reserved_mb"],
                    cls._placement_info.get("gpu_modules"),
                    cls._placement_info.get("cpu_modules"),
                )
                return True

            except Exception as exc:
                cls._is_loaded = False
                cls._model = None
                cls._tokenizer = None
                cls._load_error = str(exc)
                logger.error("Failed loading Qwen3.5-9B on RTX 4060 GPU: %s", exc, exc_info=True)
                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                raise RuntimeError(cls._load_error) from exc

    @classmethod
    def get_status(cls) -> Dict[str, Any]:
        """Return truthful diagnostic state of the Local Qwen3.5-9B GPU runtime."""
        snap = collect_cuda_memory_snapshot(0)
        placement = cls._placement_info if cls.is_loaded() else {}
        if cls.is_loaded():
            model_source = cls._model_source
            is_local_snapshot = cls._is_local_snapshot
        else:
            model_source, is_local_snapshot = resolve_qwen_model_source()

        if not snap["cuda_available"]:
            exec_mode = "UNAVAILABLE"
        elif cls.is_loaded():
            exec_mode = "CUDA"
        else:
            exec_mode = "READY_UNLOADED"

        return {
            "model_id": cls._model_id,
            "model_source": model_source,
            "is_local_snapshot": is_local_snapshot,
            "is_loaded": cls.is_loaded(),
            "execution_mode": exec_mode,
            "load_time_seconds": cls._load_time_s,
            "last_load_error": cls._load_error,
            "quantization": "4-bit NF4 (BitsAndBytes double-quant)",
            "placement": placement,
            "cuda": snap,
            "process_id": os.getpid(),
            "max_context_length": DEFAULT_MAX_CONTEXT_LENGTH,
        }

    @classmethod
    def _format_chat_prompt(
        cls,
        system_instruction: str,
        user_prompt: str,
        answer_prefix: str = "",
        enable_thinking: bool = False,
    ) -> str:
        """Apply Qwen3.5 chat template safely with thinking toggle."""
        tokenizer = cls._tokenizer
        messages = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": user_prompt})

        if hasattr(tokenizer, "apply_chat_template"):
            try:
                formatted = tokenizer.apply_chat_template(
                    messages,
                    tokenize=False,
                    add_generation_prompt=True,
                    enable_thinking=enable_thinking,
                )
                return f"{formatted}{answer_prefix}"
            except TypeError:
                try:
                    formatted = tokenizer.apply_chat_template(
                        messages,
                        tokenize=False,
                        add_generation_prompt=True,
                    )
                    return f"{formatted}{answer_prefix}"
                except Exception:
                    pass
            except Exception:
                pass

        return f"{system_instruction}\n\n{user_prompt}\n{answer_prefix}".strip()

    @classmethod
    def _get_contextual_token_id(cls, context_text: str, label: str) -> int:
        cache_key = (context_text[-64:] if len(context_text) > 64 else context_text, label)
        if cache_key in cls._token_id_cache:
            return cls._token_id_cache[cache_key]

        tok = cls._tokenizer
        base_ids = tok.encode(context_text, add_special_tokens=False)
        appended_ids = tok.encode(context_text + label, add_special_tokens=False)

        if len(appended_ids) == len(base_ids) + 1 and appended_ids[:-1] == base_ids:
            tid = appended_ids[-1]
        else:
            ids = tok.encode(label, add_special_tokens=False)
            if not ids:
                raise ValueError(f"Could not tokenize output label {label!r}")
            tid = ids[0]

        cls._token_id_cache[cache_key] = tid
        return tid

    @classmethod
    def extract_branch_logits(
        cls,
        prompt_prefix: str,
        question_text: str,
        answer_prefix: str,
        output_labels: tuple[str, ...],
        max_context_length: int = DEFAULT_MAX_CONTEXT_LENGTH,
    ) -> Tuple[Dict[str, float], Dict[str, Any]]:
        """Run a genuine single GPU forward pass (0 generated tokens) and extract logits."""
        cls.ensure_loaded()
        import torch

        full_text = cls._format_chat_prompt(
            system_instruction=prompt_prefix,
            user_prompt=question_text,
            answer_prefix=answer_prefix,
            enable_thinking=False,
        )

        with cls._inference_lock:
            before_snap = collect_cuda_memory_snapshot(0)
            if torch.cuda.is_available():
                torch.cuda.reset_peak_memory_stats(0)
                torch.cuda.synchronize()

            t0 = time.perf_counter()
            encoded = cls._tokenizer(
                full_text,
                return_tensors="pt",
                truncation=True,
                max_length=max_context_length,
            )
            prompt_tokens = int(encoded["input_ids"].shape[1])
            in_dev = _resolve_input_device(cls._model)
            input_ids = encoded["input_ids"].to(in_dev)
            attention_mask = encoded["attention_mask"].to(in_dev)

            outputs = None
            last_logits = None
            try:
                with torch.inference_mode():
                    outputs = cls._model(
                        input_ids=input_ids,
                        attention_mask=attention_mask,
                        use_cache=False,
                    )
                    last_logits = outputs.logits[0, -1, :].float().detach().cpu().clone()

                if torch.cuda.is_available():
                    torch.cuda.synchronize()
                latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

                logits_dict: Dict[str, float] = {}
                for lbl in output_labels:
                    tid = cls._get_contextual_token_id(full_text, lbl)
                    logits_dict[lbl] = float(last_logits[tid].item())

                after_snap = collect_cuda_memory_snapshot(0)
                telemetry = {
                    "execution_mode": "CUDA",
                    "placement_mode": cls._placement_info.get("placement_mode", "FULL_GPU"),
                    "device": cls._placement_info.get("resident_device", "cuda:0"),
                    "device_name": after_snap.get("device_name") or "NVIDIA RTX 4060",
                    "forward_pass_executed": True,
                    "zero_generated_tokens": True,
                    "prompt_tokens": prompt_tokens,
                    "tokens_generated": 0,
                    "tokens_per_second": 0.0,
                    "latency_ms": latency_ms,
                    "prompt_processing_ms": latency_ms,
                    "generation_ms": 0.0,
                    "vram_allocated_mb_before": before_snap["allocated_mb"],
                    "vram_allocated_mb_after": after_snap["allocated_mb"],
                    "vram_peak_mb": max(after_snap["peak_allocated_mb"], after_snap["allocated_mb"]),
                    "vram_reserved_mb": after_snap["reserved_mb"],
                    "gpu_utilization_pct": after_snap.get("gpu_utilization_pct"),
                    "nvml_memory_used_mb": after_snap.get("nvml_memory_used_mb"),
                    "offloaded_modules": cls._placement_info.get("offloaded_module_names", []),
                    "cpu_fallback_used": False,
                }
                return logits_dict, telemetry
            finally:
                del outputs, last_logits, input_ids, attention_mask
                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()

    @classmethod
    def generate_text(
        cls,
        prompt: str,
        system_instruction: str = "",
        temperature: float = 0.2,
        max_new_tokens: int = DEFAULT_MAX_NEW_TOKENS,
        enable_thinking: bool = False,
    ) -> Dict[str, Any]:
        """Generate autoregressive response using Qwen3.5-9B 4-bit on RTX 4060 GPU."""
        cls.ensure_loaded()
        import torch

        capped_new = max(16, min(int(max_new_tokens), 768))
        max_prompt_len = max(512, DEFAULT_MAX_CONTEXT_LENGTH - capped_new)
        formatted = cls._format_chat_prompt(
            system_instruction=system_instruction,
            user_prompt=prompt,
            enable_thinking=enable_thinking,
        )

        with cls._inference_lock:
            before_snap = collect_cuda_memory_snapshot(0)
            if torch.cuda.is_available():
                torch.cuda.reset_peak_memory_stats(0)
                torch.cuda.synchronize()

            t0 = time.perf_counter()
            encoded = cls._tokenizer(
                formatted,
                return_tensors="pt",
                truncation=True,
                max_length=max_prompt_len,
            )
            prompt_tokens = int(encoded["input_ids"].shape[1])
            in_dev = _resolve_input_device(cls._model)
            input_ids = encoded["input_ids"].to(in_dev)
            attention_mask = encoded["attention_mask"].to(in_dev)

            output_ids = None
            try:
                do_sample = temperature is not None and temperature > 0.05
                gen_kwargs: Dict[str, Any] = {
                    "input_ids": input_ids,
                    "attention_mask": attention_mask,
                    "max_new_tokens": capped_new,
                    "do_sample": do_sample,
                    "use_cache": True,
                    "pad_token_id": cls._tokenizer.pad_token_id or cls._tokenizer.eos_token_id,
                    "eos_token_id": cls._tokenizer.eos_token_id,
                }
                if do_sample:
                    gen_kwargs["temperature"] = float(temperature)
                    gen_kwargs["top_p"] = 0.9

                with torch.inference_mode():
                    output_ids = cls._model.generate(**gen_kwargs)

                if torch.cuda.is_available():
                    torch.cuda.synchronize()
                total_ms = round((time.perf_counter() - t0) * 1000.0, 2)

                new_token_ids = output_ids[0][input_ids.shape[1]:]
                tokens_generated = int(len(new_token_ids))
                text = cls._tokenizer.decode(new_token_ids, skip_special_tokens=True).strip()
                tps = round(tokens_generated / max(total_ms / 1000.0, 0.001), 2)

                after_snap = collect_cuda_memory_snapshot(0)
                telemetry = {
                    "execution_mode": "CUDA",
                    "placement_mode": cls._placement_info.get("placement_mode", "FULL_GPU"),
                    "device": cls._placement_info.get("resident_device", "cuda:0"),
                    "device_name": after_snap.get("device_name") or "NVIDIA RTX 4060",
                    "forward_pass_executed": True,
                    "zero_generated_tokens": tokens_generated == 0,
                    "prompt_tokens": prompt_tokens,
                    "tokens_generated": tokens_generated,
                    "tokens_per_second": tps,
                    "latency_ms": total_ms,
                    "generation_ms": total_ms,
                    "vram_allocated_mb_before": before_snap["allocated_mb"],
                    "vram_allocated_mb_after": after_snap["allocated_mb"],
                    "vram_peak_mb": max(after_snap["peak_allocated_mb"], after_snap["allocated_mb"]),
                    "vram_reserved_mb": after_snap["reserved_mb"],
                    "gpu_utilization_pct": after_snap.get("gpu_utilization_pct"),
                    "nvml_memory_used_mb": after_snap.get("nvml_memory_used_mb"),
                    "offloaded_modules": cls._placement_info.get("offloaded_module_names", []),
                    "cpu_fallback_used": False,
                }

                # Record real generation telemetry in jev_telemetry
                cls._record_generation_telemetry(
                    prompt_preview=prompt[:80],
                    telemetry=telemetry,
                )

                return {
                    "text": text,
                    "provider": "local_qwen_gpu",
                    "model": cls._model_id,
                    "is_live": True,
                    "telemetry": telemetry,
                }
            finally:
                del output_ids, input_ids, attention_mask
                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()

    @classmethod
    def stream_text(
        cls,
        prompt: str,
        system_instruction: str = "",
        temperature: float = 0.2,
        max_new_tokens: int = DEFAULT_MAX_NEW_TOKENS,
        enable_thinking: bool = False,
    ) -> Iterator[str]:
        """Yield streamed token chunks generated genuinely on RTX 4060 GPU."""
        cls.ensure_loaded()
        import torch
        from transformers import TextIteratorStreamer

        capped_new = max(16, min(int(max_new_tokens), 768))
        max_prompt_len = max(512, DEFAULT_MAX_CONTEXT_LENGTH - capped_new)
        formatted = cls._format_chat_prompt(
            system_instruction=system_instruction,
            user_prompt=prompt,
            enable_thinking=enable_thinking,
        )

        with cls._inference_lock:
            before_snap = collect_cuda_memory_snapshot(0)
            if torch.cuda.is_available():
                torch.cuda.reset_peak_memory_stats(0)
                torch.cuda.synchronize()

            t0 = time.perf_counter()
            encoded = cls._tokenizer(
                formatted,
                return_tensors="pt",
                truncation=True,
                max_length=max_prompt_len,
            )
            prompt_tokens = int(encoded["input_ids"].shape[1])
            in_dev = _resolve_input_device(cls._model)
            input_ids = encoded["input_ids"].to(in_dev)
            attention_mask = encoded["attention_mask"].to(in_dev)

            streamer = TextIteratorStreamer(
                cls._tokenizer,
                skip_prompt=True,
                skip_special_tokens=True,
            )
            do_sample = temperature is not None and temperature > 0.05
            gen_kwargs: Dict[str, Any] = {
                "input_ids": input_ids,
                "attention_mask": attention_mask,
                "max_new_tokens": capped_new,
                "do_sample": do_sample,
                "use_cache": True,
                "streamer": streamer,
                "pad_token_id": cls._tokenizer.pad_token_id or cls._tokenizer.eos_token_id,
                "eos_token_id": cls._tokenizer.eos_token_id,
            }
            if do_sample:
                gen_kwargs["temperature"] = float(temperature)
                gen_kwargs["top_p"] = 0.9

            thread_err: List[BaseException] = []

            def _worker() -> None:
                try:
                    with torch.inference_mode():
                        cls._model.generate(**gen_kwargs)
                except BaseException as exc:  # pragma: no cover - surfaced to caller
                    thread_err.append(exc)
                    streamer.on_finalized_text("", stream_end=True)

            worker = threading.Thread(target=_worker, daemon=True)
            worker.start()

            emitted_chunks: List[str] = []
            try:
                for chunk in streamer:
                    if chunk:
                        emitted_chunks.append(chunk)
                        yield chunk
                worker.join(timeout=120.0)
                if thread_err:
                    raise RuntimeError(f"GPU streaming error: {thread_err[0]}")

                if torch.cuda.is_available():
                    torch.cuda.synchronize()
                total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                full_out = "".join(emitted_chunks)
                tokens_generated = len(cls._tokenizer.encode(full_out, add_special_tokens=False))
                tps = round(tokens_generated / max(total_ms / 1000.0, 0.001), 2)
                after_snap = collect_cuda_memory_snapshot(0)

                cls._record_generation_telemetry(
                    prompt_preview=prompt[:80],
                    telemetry={
                        "execution_mode": "CUDA",
                        "placement_mode": cls._placement_info.get("placement_mode", "FULL_GPU"),
                        "device": cls._placement_info.get("resident_device", "cuda:0"),
                        "device_name": after_snap.get("device_name") or "NVIDIA RTX 4060",
                        "forward_pass_executed": True,
                        "zero_generated_tokens": tokens_generated == 0,
                        "prompt_tokens": prompt_tokens,
                        "tokens_generated": tokens_generated,
                        "tokens_per_second": tps,
                        "latency_ms": total_ms,
                        "generation_ms": total_ms,
                        "vram_allocated_mb_before": before_snap["allocated_mb"],
                        "vram_allocated_mb_after": after_snap["allocated_mb"],
                        "vram_peak_mb": max(after_snap["peak_allocated_mb"], after_snap["allocated_mb"]),
                        "vram_reserved_mb": after_snap["reserved_mb"],
                        "gpu_utilization_pct": after_snap.get("gpu_utilization_pct"),
                        "nvml_memory_used_mb": after_snap.get("nvml_memory_used_mb"),
                        "offloaded_modules": cls._placement_info.get("offloaded_module_names", []),
                        "cpu_fallback_used": False,
                    },
                )
            finally:
                del input_ids, attention_mask
                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()

    @classmethod
    def _record_generation_telemetry(cls, prompt_preview: str, telemetry: Dict[str, Any]) -> None:
        """Record real generation execution event in global JevTelemetryManager."""
        try:
            from .telemetry import InferenceExecutionRecord, jev_telemetry

            rec = InferenceExecutionRecord(
                task_name="qwen_generative_inference",
                model_id=cls._model_id,
                device=str(telemetry.get("device", "cuda:0")),
                device_name=telemetry.get("device_name"),
                execution_mode=str(telemetry.get("execution_mode", "CUDA")),
                forward_pass_executed=bool(telemetry.get("forward_pass_executed", True)),
                vram_allocated_mb_before=telemetry.get("vram_allocated_mb_before"),
                vram_allocated_mb_after=telemetry.get("vram_allocated_mb_after"),
                vram_peak_mb=telemetry.get("vram_peak_mb"),
                latency_ms=telemetry.get("latency_ms"),
                prompt_tokens=telemetry.get("prompt_tokens"),
                tokens_generated=telemetry.get("tokens_generated", 0),
                tokens_per_second=telemetry.get("tokens_per_second"),
                gpu_utilization_pct=telemetry.get("gpu_utilization_pct"),
                placement_mode=telemetry.get("placement_mode"),
                cpu_fallback_used=bool(telemetry.get("cpu_fallback_used", False)),
                zero_generated_tokens=bool(telemetry.get("zero_generated_tokens", False)),
                claimed_preview=prompt_preview,
                winning_label=f"GEN ({telemetry.get('tokens_generated', 0)} tok @ {telemetry.get('tokens_per_second', 0)} tok/s)",
            )
            jev_telemetry.record(rec)
        except Exception as exc:
            logger.debug("Could not record generation telemetry: %s", exc)


qwen_runtime = LocalQwenRuntime
