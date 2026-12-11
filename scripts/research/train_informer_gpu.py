"""Train full-budget Informer and GRU five-session forecasters, then score validation-selected models.

`train` fits one preset for several seeds without reading test rows. `evaluate` fixes the
preset with the best mean validation score, then scores every run, seed ensembles and the
classical artifacts on the evaluation origins against zero return with persistence.
"""
from __future__ import annotations

import argparse
import copy
from hashlib import sha256
import json
from pathlib import Path
import platform
from time import perf_counter

import numpy as np

from scripts.research.audit_market_forecasts import score
from scripts.research.benchmark_market_forecasts import (
    HORIZON, LOOKBACK, TARGETS, calendar_split, chronological_split, combine_manifests, load_panel, make_windows,
)

PRESETS = {
    # The frozen pilot's architecture, now trained on every training window.
    "compact": {"arch": "informer", "d_model": 16, "layers": 1, "heads": 2, "ffn": 32, "dropout": 0.05, "lr": 2e-3},
    "small": {"arch": "informer", "d_model": 64, "layers": 2, "heads": 4, "ffn": 128, "dropout": 0.1, "lr": 1e-3},
    "medium": {"arch": "informer", "d_model": 128, "layers": 3, "heads": 8, "ffn": 256, "dropout": 0.1, "lr": 1e-3},
    # Full Informer: ProbSparse attention with self-attention distilling between layers.
    "large": {
        "arch": "informer", "d_model": 256, "layers": 4, "heads": 8, "ffn": 1024, "dropout": 0.1, "lr": 5e-4,
        "distil": True,
    },
    "gru": {"arch": "gru", "d_model": 128, "layers": 2, "dropout": 0.1, "lr": 1e-3},
}


def load_windows(manifest_paths, raw_dir):
    manifests = [path.read_bytes() for path in manifest_paths]
    dates, close, volume = load_panel(combine_manifests(json.loads(payload) for payload in manifests), raw_dir)
    # Windows are per security, so column blocks yield the same rows with a bounded float64 peak.
    blocks = [
        (make_windows(close[:, block], volume[:, block], daily=True), make_windows(close[:, block], volume[:, block])[0])
        for block in np.array_split(np.arange(close.shape[1]), max(1, close.shape[1] // 500))
    ]
    history, targets, origins = (np.concatenate([daily[part] for daily, _ in blocks]) for part in range(3))
    features = np.concatenate([features for _, features in blocks])
    del blocks
    # Zero return with five-session volatility and volume persistence is the retained reference.
    reference = features[:, :3].copy()
    reference[:, 0] = 0
    hashes = [sha256(payload.replace(b"\r\n", b"\n")).hexdigest() for payload in manifests]
    return {
        "dates": dates, "history": history, "features": features, "targets": targets,
        "origins": origins, "reference": reference, "manifest_sha256": hashes,
    }


def split(data, args):
    if args.validation_start is None:
        return chronological_split(data["origins"])
    return calendar_split(data["origins"], data["dates"], args.validation_start, args.test_start)


def informer_config(spec):
    from transformers import InformerConfig

    config = InformerConfig(
        prediction_length=HORIZON, context_length=LOOKBACK - 1, input_size=2,
        d_model=spec["d_model"], encoder_layers=spec["layers"], encoder_attention_heads=spec["heads"],
        encoder_ffn_dim=spec["ffn"], attention_type="prob", distil=spec.get("distil", False),
        dropout=spec["dropout"],
    )
    config.feature_size = 2
    return config


def build_model(spec):
    import torch
    from torch import nn
    from transformers.models.informer.modeling_informer import InformerEncoder

    class Forecaster(nn.Module):
        def __init__(self):
            super().__init__()
            if spec["arch"] == "informer":
                self.encoder = InformerEncoder(informer_config(spec))
            else:
                self.encoder = nn.GRU(2, spec["d_model"], spec["layers"], batch_first=True, dropout=spec["dropout"])
            self.head = nn.Linear(spec["d_model"], len(TARGETS))

        def forward(self, batch):
            if spec["arch"] == "informer":
                hidden = self.encoder(inputs_embeds=batch, return_dict=True).last_hidden_state.mean(dim=1)
            else:
                hidden = self.encoder(batch)[0][:, -1]
            return self.head(hidden)

    torch.backends.cuda.matmul.allow_tf32 = True
    torch.backends.cudnn.allow_tf32 = True
    return Forecaster()


def load_forecaster(path, device="cpu"):
    import torch

    checkpoint = torch.load(path, map_location=device, weights_only=True)
    # Pilot checkpoints predate the spec field and hold the compact Informer.
    model = build_model(checkpoint.get("spec", PRESETS["compact"])).to(device).eval()
    model.encoder.load_state_dict(checkpoint["encoder"])
    model.head.load_state_dict(checkpoint["head"])
    scales = {key: torch.tensor(checkpoint[key], device=device) for key in (
        "history_center", "history_scale", "target_center", "target_scale",
    )}
    return model, scales


def predict(model, scales, history, device, batch_size=8192):
    import torch

    model.eval()
    values = []
    with torch.inference_mode():
        # ProbSparse attention samples keys; a fixed seed makes repeated scoring identical.
        torch.manual_seed(42)
        for start in range(0, len(history), batch_size):
            batch = torch.as_tensor(history[start:start + batch_size], device=device)
            output = model((batch - scales["history_center"]) / scales["history_scale"]).float()
            values.append(output * scales["target_scale"] + scales["target_center"])
    return torch.cat(values).cpu().numpy()


def relative_score(targets, predicted, reference):
    """Mean of per-target MAE divided by the reference MAE; below 1 beats the reference."""
    mae = np.abs(targets - predicted).mean(axis=0)
    return float((mae / np.abs(targets - reference).mean(axis=0)).mean()), mae


def fit(spec, data, train, validation, seed, device, args, checkpoint):
    import torch
    from torch import nn

    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    if args.max_train_rows and len(train) > args.max_train_rows:
        train = np.sort(rng.choice(train, args.max_train_rows, replace=False))
    history_center = data["history"][train].mean(axis=(0, 1))
    history_scale = data["history"][train].std(axis=(0, 1)).clip(1e-6)
    target_center = data["targets"][train].mean(axis=0)
    target_scale = data["targets"][train].std(axis=0).clip(1e-6)
    x = torch.as_tensor((data["history"][train] - history_center) / history_scale, device=device)
    y = torch.as_tensor((data["targets"][train] - target_center) / target_scale, device=device)
    scales = {name: torch.tensor(value, device=device) for name, value in (
        ("history_center", history_center), ("history_scale", history_scale),
        ("target_center", target_center), ("target_scale", target_scale),
    )}
    model = build_model(spec).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=spec["lr"], weight_decay=args.weight_decay)
    scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(optimizer, factor=0.5, patience=2)
    autocast = device == "cuda" and args.precision == "bf16"
    if device == "cuda":
        torch.cuda.reset_peak_memory_stats()
    best, best_state, stale, history = float("inf"), None, 0, []
    started = perf_counter()
    for epoch in range(args.epochs):
        model.train()
        epoch_started, losses = perf_counter(), []
        order = torch.as_tensor(rng.permutation(len(train)), device=device)
        for batch in order.split(args.batch_size):
            optimizer.zero_grad(set_to_none=True)
            with torch.autocast("cuda", torch.bfloat16, enabled=autocast):
                loss = nn.functional.smooth_l1_loss(model(x[batch]).float(), y[batch])
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            losses.append(loss.detach())
        # Validation runs in full precision, as test scoring does, so selection ignores bf16 noise.
        predicted = predict(model, scales, data["history"][validation], device)
        value, mae = relative_score(data["targets"][validation], predicted, data["reference"][validation])
        if not np.isfinite(value):
            raise ValueError(f"Non-finite validation score at epoch {epoch + 1}")
        scheduler.step(value)
        history.append({
            "epoch": epoch + 1, "train_loss": float(torch.stack(losses).mean()), "validation_mae": mae.tolist(),
            "validation_relative_mae": value, "learning_rate": optimizer.param_groups[0]["lr"],
            "seconds": perf_counter() - epoch_started,
        })
        print(f"seed {seed} epoch {epoch + 1}: loss {history[-1]['train_loss']:.4f} validation {value:.4f}", flush=True)
        if value < best - 1e-5:
            best, stale = value, 0
            best_state = {"encoder": copy.deepcopy(model.encoder.state_dict()), "head": copy.deepcopy(model.head.state_dict())}
        else:
            stale += 1
            if stale >= args.patience:
                break
    torch.save({
        "spec": spec, "config": informer_config(spec).to_dict() if spec["arch"] == "informer" else None,
        "input_features": 2, **best_state,
        **{name: value.cpu().tolist() for name, value in scales.items()},
    }, checkpoint)
    return {
        "seed": seed, "training_rows": len(train), "validation_rows": len(validation),
        "parameters": sum(parameter.numel() for parameter in model.parameters()),
        "epochs_run": len(history), "selected_epoch": min(history, key=lambda row: row["validation_relative_mae"])["epoch"],
        "validation_relative_mae": best, "epochs": history, "fit_seconds": perf_counter() - started,
        "peak_gpu_memory_gib": torch.cuda.max_memory_allocated() / 2 ** 30 if device == "cuda" else None,
        "checkpoint": str(checkpoint), "checkpoint_sha256": sha256(checkpoint.read_bytes()).hexdigest(),
    }


def environment(device):
    import torch
    import transformers

    return {
        "device": device, "gpu": torch.cuda.get_device_name() if device == "cuda" else None,
        "torch_version": torch.__version__, "transformers_version": transformers.__version__,
        "numpy_version": np.__version__, "python_version": platform.python_version(),
    }


def train_command(args):
    started = perf_counter()
    data = load_windows(args.manifest, args.raw_dir)
    train, validation, _ = split(data, args)
    spec = PRESETS[args.preset]
    args.output_dir.mkdir(parents=True, exist_ok=True)
    runs = [
        fit(spec, data, np.flatnonzero(train), np.flatnonzero(validation), seed, args.device, args,
            args.output_dir / f"{args.preset}_seed{seed}.pt")
        for seed in args.seeds
    ]
    up = np.count_nonzero(data["targets"][train, 0] > 0)
    report = {
        "scope": "market forecast training; test origins unread", "preset": args.preset, "spec": spec,
        "targets": list(TARGETS), "lookback_sessions": LOOKBACK, "horizon_sessions": HORIZON,
        "selection_metric": "mean per-target validation MAE relative to zero return with persistence",
        "train_majority_sign": 1 if up >= np.count_nonzero(data["targets"][train, 0] < 0) else -1,
        "splits": {
            name: {
                "rows": int(mask.sum()), "dates": len(np.unique(data["origins"][mask])),
                "first_origin": data["dates"][data["origins"][mask].min()],
                "last_origin": data["dates"][data["origins"][mask].max()],
            }
            for name, mask in (("train", train), ("validation", validation))
        },
        "settings": {key: getattr(args, key) for key in (
            "epochs", "patience", "batch_size", "weight_decay", "precision", "max_train_rows",
        )},
        "mean_validation_relative_mae": float(np.mean([run["validation_relative_mae"] for run in runs])),
        "runs": runs, "environment": environment(args.device),
        "wall_seconds": perf_counter() - started, "manifest_sha256": data["manifest_sha256"],
    }
    path = args.output_dir / f"{args.preset}.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(path, report["mean_validation_relative_mae"])


def latency(model, scales, history, device):
    import torch

    synchronize = torch.cuda.synchronize if device == "cuda" else lambda: None
    timings = []
    with torch.inference_mode():
        for row in history[:1000]:
            started = perf_counter()
            batch = torch.as_tensor(row[None], device=device)
            model((batch - scales["history_center"]) / scales["history_scale"])
            synchronize()
            timings.append((perf_counter() - started) * 1000)
    started = perf_counter()
    predict(model, scales, history, device)
    synchronize()
    return {
        **dict(zip(("single_row_p50_ms", "single_row_p95_ms", "single_row_p99_ms"),
                   np.percentile(timings[10:], (50, 95, 99)).tolist())),
        "batched_rows_per_second": len(history) / (perf_counter() - started),
    }


def evaluate_command(args):
    import torch

    reports = [json.loads(path.read_text(encoding="utf-8")) for path in args.runs]
    # Selection is fixed from validation alone and recorded before any evaluation row is scored.
    selected = min(reports, key=lambda report: report["mean_validation_relative_mae"])["preset"]
    data = load_windows(args.manifest, args.raw_dir)
    first = np.searchsorted(data["dates"], args.eval_start)
    rows = data["origins"] >= first
    if args.eval_end:
        rows &= data["origins"] <= np.searchsorted(data["dates"], args.eval_end, side="right") - 1
    y, t, history = data["targets"][rows], data["origins"][rows], data["history"][rows]
    predictions = {"zero_return_and_persistence": data["reference"][rows]}
    if args.benchmark:
        from joblib import load

        classical = json.loads(args.benchmark.read_text(encoding="utf-8"))
        with np.load(classical["fused_ridge"]["artifact"], allow_pickle=False) as ridge:
            predictions["fused_ridge"] = data["features"][rows] @ ridge["weights"] + ridge["offset"]
        if classical["model_saved"]:
            # This loads only the joblib artifact our own benchmark run wrote.
            model = load(classical["model_saved"])
            predictions[f"classical_{classical['validation_selected']}"] = model.predict(data["features"][rows])
    seeds, timings = {}, {}
    for report in reports:
        members = []
        for run in report["runs"]:
            model, scales = load_forecaster(run["checkpoint"], args.device)
            members.append(predict(model, scales, history, args.device))
            predictions[f"{report['preset']}_seed{run['seed']}"] = members[-1]
        predictions[f"{report['preset']}_ensemble"] = np.mean(members, axis=0)
        seeds[report["preset"]] = [f"{report['preset']}_seed{run['seed']}" for run in report["runs"]]
        if report["preset"] == selected:
            model, scales = load_forecaster(report["runs"][0]["checkpoint"], args.device)
            timings[args.device] = latency(model, scales, history, args.device)
            if args.device != "cpu":
                torch.set_num_threads(2)
                model, scales = load_forecaster(report["runs"][0]["checkpoint"], "cpu")
                timings["cpu_2_threads"] = latency(model, scales, history[:20000], "cpu")
    scores = {name: score(y, predicted, t) for name, predicted in predictions.items()}
    reference = np.asarray(scores["zero_return_and_persistence"]["date_mae"])
    for metrics in scores.values():
        date_mae = np.asarray(metrics.pop("date_mae"))
        metrics["dates_beating_zero_return_and_persistence"] = (date_mae < reference).sum(axis=0).tolist()
        metrics["mae_relative_to_reference"] = (
            np.asarray(metrics["mae"]) / np.asarray(scores["zero_return_and_persistence"]["mae"])
        ).tolist()
    majority = reports[0]["train_majority_sign"]
    nonflat = y[:, 0] != 0
    dates = np.unique(t)
    result = {
        "scope": args.scope, "targets": list(TARGETS), "validation_selected": selected,
        "validation_relative_mae": {report["preset"]: report["mean_validation_relative_mae"] for report in reports},
        "rows": len(t), "dates": len(dates),
        "first_origin": data["dates"][dates[0]], "last_origin": data["dates"][dates[-1]],
        "flat_return_rows": int(np.count_nonzero(~nonflat)),
        "large_absolute_log_return_rows": int(np.count_nonzero(np.abs(y[:, 0]) > np.log(1.25))),
        "train_majority_direction_accuracy_nonflat": float((np.sign(y[nonflat, 0]) == majority).mean()),
        "seed_members": seeds,
        "seed_spread_mae": {
            preset: np.std([scores[name]["mae"] for name in names], axis=0).tolist() for preset, names in seeds.items()
        },
        "metrics": scores, "selected_latency": timings, "environment": environment(args.device),
        "manifest_sha256": data["manifest_sha256"],
        "checkpoint_sha256": {
            f"{report['preset']}_seed{run['seed']}": run["checkpoint_sha256"]
            for report in reports for run in report["runs"]
        },
    }
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print("validation selected", selected)
    for name, metrics in scores.items():
        print(f"{name:32s}", np.round(metrics["mae_relative_to_reference"], 4), metrics["balanced_direction_accuracy_nonflat"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("train", "evaluate"):
        command = commands.add_parser(name)
        command.add_argument("--manifest", type=Path, nargs="+", required=True)
        command.add_argument("--raw-dir", type=Path, default=Path("data/raw/bse"))
        command.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    training = commands.choices["train"]
    training.add_argument("--preset", choices=PRESETS, required=True)
    training.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2])
    training.add_argument("--output-dir", type=Path, required=True)
    training.add_argument("--validation-start", help="First validation session; default uses the fractional split")
    training.add_argument("--test-start", help="First test session, purged from validation targets")
    training.add_argument("--epochs", type=int, default=60)
    training.add_argument("--patience", type=int, default=6)
    training.add_argument("--batch-size", type=int, default=1024)
    training.add_argument("--weight-decay", type=float, default=0.01)
    training.add_argument("--precision", choices=("bf16", "fp32"), default="bf16")
    training.add_argument("--max-train-rows", type=int, help="Subsample training windows to this budget")
    scoring = commands.choices["evaluate"]
    scoring.add_argument("--runs", type=Path, nargs="+", required=True, help="Preset reports written by train")
    scoring.add_argument("--eval-start", required=True, help="First evaluation origin session (ISO date)")
    scoring.add_argument("--eval-end", help="Last evaluation origin session (ISO date)")
    scoring.add_argument("--benchmark", type=Path, help="Report from benchmark_market_forecasts on the same split")
    scoring.add_argument("--scope", default="frozen market-forecast evaluation")
    scoring.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "train":
        if (args.validation_start is None) != (args.test_start is None):
            parser.error("--validation-start and --test-start must be given together")
        train_command(args)
    else:
        evaluate_command(args)


if __name__ == "__main__":
    main()
