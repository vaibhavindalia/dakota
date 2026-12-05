"""Evaluate frozen development checkpoints on original and later BSE sessions."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter

import numpy as np

from scripts.research.benchmark_market_forecasts import TARGETS, chronological_split, load_panel, make_windows


def score(actual, predicted, origins):
    if actual.shape != predicted.shape or not np.isfinite(predicted).all():
        raise ValueError("Forecasts must be finite and match the target shape")
    errors = np.abs(actual - predicted)
    dates = np.unique(origins)
    by_date = np.stack([errors[origins == origin].mean(axis=0) for origin in dates])
    directions = np.sign(actual[:, 0])
    votes = np.sign(predicted[:, 0])
    nonflat = directions != 0
    correct = directions == votes
    recalls = [correct[directions == side].mean() for side in (-1, 1) if (directions == side).any()]
    return {
        "mae": errors.mean(axis=0).tolist(),
        "equal_date_mae": by_date.mean(axis=0).tolist(),
        "nonoverlapping_origin_mae_by_offset": [
            by_date[offset::5].mean(axis=0).tolist() for offset in range(min(5, len(dates)))
        ],
        "nonflat_return_rows": int(nonflat.sum()),
        "direction_accuracy_nonflat": float(correct[nonflat].mean()) if nonflat.any() else None,
        "balanced_direction_accuracy_nonflat": float(np.mean(recalls)) if len(recalls) == 2 else None,
        "direction_coverage_nonflat": float((votes[nonflat] != 0).mean()) if nonflat.any() else None,
        "date_mae": by_date.tolist(),
    }


def informer_predictions(path, history):
    import torch
    from torch import nn
    from transformers import InformerConfig
    from transformers.models.informer.modeling_informer import InformerEncoder

    torch.set_num_threads(2)
    checkpoint = torch.load(path, map_location="cpu", weights_only=True)
    config = InformerConfig.from_dict(checkpoint["config"])
    config.feature_size = checkpoint["input_features"]
    encoder = InformerEncoder(config).eval()
    head = nn.Linear(config.d_model, len(TARGETS)).eval()
    encoder.load_state_dict(checkpoint["encoder"])
    head.load_state_dict(checkpoint["head"])
    center = torch.tensor(checkpoint["history_center"])
    scale = torch.tensor(checkpoint["history_scale"])
    x = (torch.from_numpy(history) - center) / scale
    with torch.inference_mode():
        torch.manual_seed(42)
        batches = x.tensor_split(max(1, len(x) // 256))
        values = [head(encoder(inputs_embeds=batch, return_dict=True).last_hidden_state.mean(dim=1)) for batch in batches]
        return (torch.cat(values) * torch.tensor(checkpoint["target_scale"]) + torch.tensor(checkpoint["target_center"])).numpy()


def run(dev, forward, artifacts, raw_dir):
    from joblib import load
    from threadpoolctl import threadpool_limits

    paths = {
        "ridge": artifacts / "bse_forecast_dev.ridge.npz",
        "trees": artifacts / "bse_forecast_dev.joblib",
        "informer": artifacts / "bse_informer_dev.pt",
    }
    with np.load(paths["ridge"], allow_pickle=False) as ridge:
        weights, offset = ridge["weights"], ridge["offset"]
    trees = load(paths["trees"])  # This audit uses only our local training artifact.
    report = {
        "scope": "raw market forecasting audit; no model refitting",
        "targets": list(TARGETS),
        "checkpoint_sha256": {name: sha256(path.read_bytes()).hexdigest() for name, path in paths.items()},
    }
    periods = (
        ("original", dev["sessions"], None),
        ("forward", [*dev["sessions"], *forward["sessions"]], forward["sessions"][0]["session"]),
    )
    with threadpool_limits(limits=1):
        for name, sessions, first in periods:
            dates, close, volume = load_panel({"sessions": sessions}, raw_dir)
            features, targets, origins = make_windows(close, volume)
            history, _, _ = make_windows(close, volume, daily=True)
            if first is None:
                train, _, selected = chronological_split(origins)
                up = np.count_nonzero(targets[train, 0] > 0)
                down = np.count_nonzero(targets[train, 0] < 0)
                majority_sign = 1 if up >= down else -1
            else:
                selected = origins >= dates.index(first)
            x, y, t = features[selected], targets[selected], origins[selected]
            flat = x[:, :3].copy()
            flat[:, 0] = 0
            predictions = {
                "persistence": x[:, :3],
                "zero_return_and_persistence": flat,
                "ridge": x @ weights + offset,
                "trees": trees.predict(x),
                "informer": informer_predictions(paths["informer"], history[selected]),
            }
            scores = {model: score(y, predicted, t) for model, predicted in predictions.items()}
            reference = np.asarray(scores["zero_return_and_persistence"]["date_mae"])
            for metrics in scores.values():
                date_mae = np.asarray(metrics.pop("date_mae"))
                metrics["dates_beating_zero_return_and_persistence"] = (date_mae < reference).sum(axis=0).tolist()
            selected_dates = np.unique(t)
            report[name] = {
                "rows": len(t), "dates": len(selected_dates),
                "first_origin": dates[selected_dates[0]], "last_origin": dates[selected_dates[-1]],
                "flat_return_rows": int(np.count_nonzero(y[:, 0] == 0)),
                "large_absolute_log_return_rows": int(np.count_nonzero(np.abs(y[:, 0]) > np.log(1.25))),
                "train_majority_direction_accuracy_nonflat": float((np.sign(y[y[:, 0] != 0, 0]) == majority_sign).mean()),
                "metrics": scores,
            }
        latency = []
        for row in x[:1000]:
            start = perf_counter()
            row @ weights + offset
            latency.append((perf_counter() - start) * 1e6)
        report["ridge_prepared_row_latency_us"] = dict(zip(
            ("p50", "p95", "p99"), np.percentile(latency, (50, 95, 99)).tolist(),
        ))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--development", type=Path, required=True)
    parser.add_argument("--forward", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--artifacts", type=Path, default=Path("data/raw"))
    parser.add_argument("--raw-dir", type=Path, default=Path("data/raw/bse"))
    args = parser.parse_args()
    inputs = [path.read_bytes() for path in (args.development, args.forward)]
    report = run(*(json.loads(payload) for payload in inputs), args.artifacts, args.raw_dir)
    report["manifest_normalized_sha256"] = [sha256(payload.replace(b"\r\n", b"\n")).hexdigest() for payload in inputs]
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for name in ("original", "forward"):
        print(name, report[name]["rows"], report[name]["dates"])
        for model, metrics in report[name]["metrics"].items():
            print(model, metrics["mae"], metrics["direction_accuracy_nonflat"])


if __name__ == "__main__":
    main()
