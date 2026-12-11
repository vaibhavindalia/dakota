"""Train fast five-session market-forecast baselines on a frozen BSE panel."""
from __future__ import annotations

import argparse
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from time import perf_counter

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

LOOKBACK = 60
HORIZON = 5
TARGETS = ("log_return", "realized_log_volatility", "log1p_mean_shares")


def make_windows(close, volume, *, daily=False):
    width = LOOKBACK + HORIZON
    prices = sliding_window_view(close, width, axis=0)
    shares = sliding_window_view(volume, width, axis=0)
    valid = ((prices > 0) & np.isfinite(prices) & (shares >= 0) & np.isfinite(shares)).all(axis=-1)
    origins = np.nonzero(valid)[0] + LOOKBACK - 1
    log_price = np.log(prices[valid])
    shares = shares[valid]
    returns = np.diff(log_price, axis=1)
    future = returns[:, LOOKBACK - 1:]
    targets = np.column_stack((
        future.sum(axis=1),
        np.sqrt(np.square(future).sum(axis=1)),
        np.log1p(shares[:, LOOKBACK:].mean(axis=1)),
    )).astype(np.float32)
    if daily:
        sequence = np.stack((returns[:, :LOOKBACK - 1], np.log1p(shares[:, 1:LOOKBACK])), axis=-1)
        return sequence.astype(np.float32), targets, origins
    features = []
    for length in (5, 20, 59):
        recent = returns[:, LOOKBACK - 1 - length:LOOKBACK - 1]
        recent_volume = shares[:, LOOKBACK - length:LOOKBACK]
        features.extend((
            recent.sum(axis=1),
            np.sqrt(np.square(recent).sum(axis=1)),
            np.log1p(recent_volume.mean(axis=1)),
        ))
    return np.column_stack(features).astype(np.float32), targets, origins


def chronological_split(origins):
    unique = np.unique(origins)
    if len(unique) < 20:
        raise ValueError("At least 20 distinct forecast origins are required")
    validation_start = unique[int(len(unique) * 0.55)]
    test_start = unique[int(len(unique) * 0.80)]
    train = origins + HORIZON < validation_start
    validation = (origins >= validation_start) & (origins + HORIZON < test_start)
    test = origins >= test_start
    if not all(mask.any() for mask in (train, validation, test)):
        raise ValueError("Insufficient sessions after purging target overlap")
    return train, validation, test


def calendar_split(origins, sessions, validation_start, test_start):
    """Split at fixed calendar dates, purging training and validation targets that cross a boundary."""
    first_validation, first_test = np.searchsorted(sessions, (validation_start, test_start))
    train = origins + HORIZON < first_validation
    validation = (origins >= first_validation) & (origins + HORIZON < first_test)
    test = origins >= first_test
    if not all(mask.any() for mask in (train, validation, test)):
        raise ValueError("Each calendar split needs complete windows after purging")
    return train, validation, test


def combine_manifests(manifests):
    sessions = [row for manifest in manifests for row in manifest["sessions"]]
    return {"sessions": sessions}


def load_panel(manifest, raw_dir):
    import pandas as pd

    rows = sorted(manifest["sessions"], key=lambda row: row["session"])
    sessions = [row["session"] for row in rows]
    if len(set(sessions)) != len(sessions):
        raise ValueError("Duplicate sessions in manifest")
    frames = []
    groups = {"A", "B", "T", "X", "XT", "Z", "M", "MS", "MT"}
    for row in rows:
        path = raw_dir / f"EQ{date.fromisoformat(row['session']):%d%m%y}.CSV"
        payload = path.read_bytes()
        if sha256(payload).hexdigest() != row["csv_sha256"]:
            raise ValueError(f"CSV fingerprint mismatch: {path}")
        fields = ["SC_CODE", "SC_TYPE", "SC_GROUP", "CLOSE", "NO_OF_SHRS"]
        frame = pd.read_csv(BytesIO(payload), usecols=fields, dtype={"SC_CODE": str})
        equity = frame["SC_TYPE"].str.strip().eq("Q") & frame["SC_GROUP"].str.strip().isin(groups)
        frames.append(frame.loc[equity, ["SC_CODE", "CLOSE", "NO_OF_SHRS"]].assign(session=row["session"]))
    panel = pd.concat(frames).pivot(index="session", columns="SC_CODE", values=["CLOSE", "NO_OF_SHRS"])
    panel = panel.reindex(sessions)
    return sessions, panel["CLOSE"].to_numpy(), panel["NO_OF_SHRS"].to_numpy()


def fuse_ridge(model):
    scaler, ridge = (step for _, step in model.regressor_.steps)
    target = model.transformer_
    weights = ridge.coef_.T * target.scale_ / scaler.scale_[:, None]
    offset = ridge.intercept_ * target.scale_ + target.mean_ - scaler.mean_ @ weights
    return weights, offset


def run(manifest, raw_dir, model_path, validation_start=None, test_start=None, candidate_names=None):
    from joblib import dump
    import sklearn
    from sklearn.compose import TransformedTargetRegressor
    from sklearn.ensemble import HistGradientBoostingRegressor
    from sklearn.linear_model import Ridge
    from sklearn.multioutput import MultiOutputRegressor
    from sklearn.neural_network import MLPRegressor
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from threadpoolctl import threadpool_limits

    start = perf_counter()
    dates, close, volume = load_panel(manifest, raw_dir)
    x, y, origins = make_windows(close, volume)
    if validation_start is None:
        train, validation, test = chronological_split(origins)
    else:
        train, validation, test = calendar_split(origins, dates, validation_start, test_start)
    preprocessing_seconds = perf_counter() - start
    candidates = {
        "ridge_1": Ridge(alpha=1),
        "ridge_100": Ridge(alpha=100),
        "boosted_trees": MultiOutputRegressor(HistGradientBoostingRegressor(
            max_iter=100, max_leaf_nodes=15, l2_regularization=1, early_stopping=False, random_state=42,
        )),
        "mlp_32": MLPRegressor(hidden_layer_sizes=(32,), batch_size=512, max_iter=80, random_state=42),
    }
    if candidate_names:
        candidates = {name: candidates[name] for name in candidate_names}

    def measure_mae(actual, prediction):
        return np.abs(actual - prediction).mean(axis=0)

    reference_val = measure_mae(y[validation], x[validation, :3])
    reference_test = measure_mae(y[test], x[test, :3])
    results = {}
    with threadpool_limits(limits=1):
        models = {}
        for name, candidate in candidates.items():
            model = TransformedTargetRegressor(
                regressor=make_pipeline(StandardScaler(), candidate), transformer=StandardScaler(),
            )
            started = perf_counter()
            model.fit(x[train], y[train])
            fit_seconds = perf_counter() - started
            mae = measure_mae(y[validation], model.predict(x[validation]))
            results[name] = {
                "validation_mae": mae.tolist(),
                "validation_relative_mae": float((mae / np.maximum(reference_val, 1e-12)).mean()),
                "fit_seconds": fit_seconds,
            }
            models[name] = model

        winner = min(results, key=lambda name: results[name]["validation_relative_mae"])
        if results[winner]["validation_relative_mae"] >= 1:
            winner = "persistence"
        sample = x[test][:1]
        for name, model in models.items():
            results[name]["test_mae"] = measure_mae(y[test], model.predict(x[test])).tolist()
            model.predict(sample)
            latency = []
            for _ in range(100):
                start = perf_counter()
                model.predict(sample)
                latency.append((perf_counter() - start) * 1000)
            results[name]["single_row_warm_p95_ms"] = float(np.percentile(latency, 95))
        if winner != "persistence":
            dump(models[winner], model_path)

        ridge_name = min(("ridge_1", "ridge_100"), key=lambda name: results[name]["validation_relative_mae"])
        weights, offset = fuse_ridge(models[ridge_name])
        difference = np.abs((x[test] @ weights + offset) - models[ridge_name].predict(x[test]))
        np.testing.assert_allclose(x[test] @ weights + offset, models[ridge_name].predict(x[test]), atol=1e-5)
        latency = []
        for _ in range(1000):
            started = perf_counter()
            sample @ weights + offset
            latency.append((perf_counter() - started) * 1000)
        fused_path = model_path.with_suffix(".ridge.npz")
        np.savez(fused_path, weights=weights, offset=offset)

    return {
        "scope": "development pilot: raw BSE market forecasts",
        "seed": 42,
        "numpy_version": np.__version__,
        "scikit_learn_version": sklearn.__version__,
        "targets": list(TARGETS),
        "lookback_sessions": LOOKBACK,
        "horizon_sessions": HORIZON,
        "archive_coverage": [dates[0], dates[-1]],
        "archive_session_count": len(dates),
        "complete_windows": len(x),
        "possible_windows_after_lookback": (len(dates) - LOOKBACK - HORIZON + 1) * close.shape[1],
        "preprocessing_seconds": preprocessing_seconds,
        "splits": {
            name: {
                "rows": int(mask.sum()), "dates": len(np.unique(origins[mask])),
                "first_origin": dates[origins[mask].min()], "last_origin": dates[origins[mask].max()],
            }
            for name, mask in (("train", train), ("validation", validation), ("test", test))
        },
        "persistence": {"validation_mae": reference_val.tolist(), "test_mae": reference_test.tolist()},
        "models": results,
        "validation_selected": winner,
        "model_saved": str(model_path) if winner != "persistence" else None,
        "fused_ridge": {
            "model": ridge_name,
            "artifact": str(fused_path),
            "max_absolute_prediction_difference": float(difference.max()),
            "single_row_warm_p95_ms": float(np.percentile(latency, 95)),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, nargs="+", required=True)
    parser.add_argument("--raw-dir", type=Path, default=Path("data/raw/bse"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model-out", type=Path, required=True)
    parser.add_argument("--validation-start", help="First validation session (ISO date); default uses fractional split")
    parser.add_argument("--test-start", help="First test session (ISO date); required with --validation-start")
    parser.add_argument(
        "--candidates", nargs="+", choices=("ridge_1", "ridge_100", "boosted_trees", "mlp_32"),
        help="Models to fit; both ridges are required for the fused-ridge artifact",
    )
    args = parser.parse_args()
    if (args.validation_start is None) != (args.test_start is None):
        parser.error("--validation-start and --test-start must be given together")
    if args.candidates and not {"ridge_1", "ridge_100"}.issubset(args.candidates):
        parser.error("--candidates must include ridge_1 and ridge_100")
    manifests = [path.read_bytes() for path in args.manifest]
    result = run(
        combine_manifests(json.loads(payload) for payload in manifests), args.raw_dir, args.model_out,
        args.validation_start, args.test_start, args.candidates,
    )
    hashes = [sha256(payload.replace(b"\r\n", b"\n")).hexdigest() for payload in manifests]
    result["input_manifest_normalized_sha256"] = hashes[0] if len(hashes) == 1 else hashes
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
