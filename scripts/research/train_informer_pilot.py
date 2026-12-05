"""Train an Informer encoder with a direct five-session regression head."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter

import numpy as np
import torch
from torch import nn
from transformers import InformerConfig, __version__ as transformers_version
from transformers.models.informer.modeling_informer import InformerEncoder

from scripts.research.benchmark_market_forecasts import (
    HORIZON, LOOKBACK, TARGETS, chronological_split, load_panel, make_windows,
)


def train(manifest, raw_dir, checkpoint, device, epochs):
    torch.manual_seed(42)
    torch.set_num_threads(2)
    rng = np.random.default_rng(42)
    _, close, volume = load_panel(manifest, raw_dir)
    history, targets, origins = make_windows(close, volume, daily=True)
    train_mask, validation_mask, test_mask = chronological_split(origins)
    train = rng.choice(np.flatnonzero(train_mask), min(16384, train_mask.sum()), replace=False)
    validation = rng.choice(np.flatnonzero(validation_mask), min(4096, validation_mask.sum()), replace=False)
    test = np.flatnonzero(test_mask)
    history_center = history[train].mean(axis=(0, 1))
    history_scale = history[train].std(axis=(0, 1)).clip(1e-6)
    target_center = targets[train].mean(axis=0)
    target_scale = targets[train].std(axis=0).clip(1e-6)
    x = torch.as_tensor((history - history_center) / history_scale, device=device)
    y = torch.as_tensor((targets - target_center) / target_scale, device=device)
    config = InformerConfig(
        prediction_length=HORIZON, context_length=LOOKBACK - 1, input_size=2,
        d_model=16, encoder_layers=1, encoder_attention_heads=2, encoder_ffn_dim=32,
        attention_type="prob", distil=False, dropout=0.05,
    )
    config.feature_size = 2
    encoder = InformerEncoder(config).to(device)
    head = nn.Linear(config.d_model, len(TARGETS)).to(device)
    optimizer = torch.optim.AdamW([*encoder.parameters(), *head.parameters()], lr=0.002)

    def predict(batch):
        hidden = encoder(inputs_embeds=batch, return_dict=True).last_hidden_state
        return head(hidden.mean(dim=1))

    @torch.inference_mode()
    def evaluate(indices):
        encoder.eval()
        head.eval()
        torch.manual_seed(42)
        values = [predict(x[batch]).cpu().numpy() for batch in np.array_split(indices, max(1, len(indices) // 256))]
        prediction = np.concatenate(values) * target_scale + target_center
        return np.abs(targets[indices] - prediction).mean(axis=0)

    start = perf_counter()
    best_error = float("inf")
    losses = []
    for epoch in range(epochs):
        encoder.train()
        head.train()
        for batch in np.array_split(rng.permutation(train), max(1, len(train) // 256)):
            optimizer.zero_grad(set_to_none=True)
            loss = nn.functional.smooth_l1_loss(predict(x[batch]), y[batch])
            loss.backward()
            optimizer.step()
        mae = evaluate(validation)
        score = float((mae / target_scale).mean())
        if not np.isfinite(score):
            raise ValueError("Informer validation error is non-finite")
        losses.append(mae.tolist())
        if score < best_error:
            best_error = score
            selected_epoch = epoch + 1
            torch.save({
                "config": config.to_dict(), "input_features": 2,
                "encoder": encoder.state_dict(), "head": head.state_dict(),
                "history_center": history_center.tolist(), "history_scale": history_scale.tolist(),
                "target_center": target_center.tolist(), "target_scale": target_scale.tolist(),
            }, checkpoint)
    fit_seconds = perf_counter() - start
    selected = torch.load(checkpoint, map_location=device, weights_only=True)
    encoder.load_state_dict(selected["encoder"])
    head.load_state_dict(selected["head"])
    test_mae = evaluate(test)
    synchronize = torch.cuda.synchronize if device == "cuda" else lambda: None
    latency = []
    with torch.inference_mode():
        sample = x[test[:1]]
        predict(sample)
        synchronize()
        for _ in range(100):
            start = perf_counter()
            predict(sample)
            synchronize()
            latency.append((perf_counter() - start) * 1000)
    return {
        "scope": "development pilot: Informer encoder and direct regression head",
        "device": device, "seed": 42, "torch_version": torch.__version__,
        "transformers_version": transformers_version, "targets": list(TARGETS),
        "epochs": epochs, "selected_epoch": selected_epoch,
        "training_rows": len(train), "validation_rows": len(validation), "test_rows": len(test),
        "validation_mae_by_epoch": losses, "test_mae": test_mae.tolist(),
        "fit_and_validation_seconds": fit_seconds,
        "single_row_warm_p95_ms": float(np.percentile(latency, 95)),
        "checkpoint": str(checkpoint),
        "checkpoint_sha256": sha256(checkpoint.read_bytes()).hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--raw-dir", type=Path, default=Path("data/raw/bse"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--epochs", type=int, default=4, choices=range(1, 101), metavar="1-100")
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    args = parser.parse_args()
    manifest = args.manifest.read_bytes()
    result = train(json.loads(manifest), args.raw_dir, args.checkpoint, args.device, args.epochs)
    result["input_manifest_normalized_sha256"] = sha256(manifest.replace(b"\r\n", b"\n")).hexdigest()
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
