import argparse
import tempfile
import unittest
from pathlib import Path

import numpy as np

from scripts.research.benchmark_market_forecasts import HORIZON, calendar_split, make_windows


def synthetic_windows(sessions=90, securities=12, seed=0):
    rng = np.random.default_rng(seed)
    close = np.exp(np.cumsum(rng.normal(0, 0.02, (sessions, securities)), axis=0)) * 100
    volume = rng.integers(1_000, 50_000, (sessions, securities)).astype(float)
    history, targets, origins = make_windows(close, volume, daily=True)
    features, _, _ = make_windows(close, volume)
    reference = features[:, :3].copy()
    reference[:, 0] = 0
    dates = [f"2020-{1 + day // 28:02d}-{1 + day % 28:02d}" for day in range(sessions)]
    return {"dates": dates, "history": history, "targets": targets, "origins": origins,
            "features": features, "reference": reference}


def settings(**overrides):
    values = {"epochs": 2, "patience": 5, "batch_size": 64, "weight_decay": 0.01,
              "precision": "fp32", "max_train_rows": None}
    return argparse.Namespace(**{**values, **overrides})


class InformerGpuTest(unittest.TestCase):
    def test_calendar_split_purges_targets_across_boundaries(self):
        sessions = [f"2022-01-{day:02d}" for day in range(1, 31)]
        origins = np.repeat(np.arange(30), 3)
        train, validation, test = calendar_split(origins, sessions, "2022-01-12", "2022-01-22")
        self.assertEqual(origins[train].max() + HORIZON, 10)
        self.assertEqual(origins[validation].min(), 11)
        self.assertEqual(origins[validation].max() + HORIZON, 20)
        self.assertEqual(origins[test].min(), 21)

    def test_every_preset_maps_history_to_three_targets(self):
        import torch
        from scripts.research.train_informer_gpu import PRESETS, build_model

        batch = torch.randn(3, 59, 2)
        for name, spec in PRESETS.items():
            with self.subTest(preset=name):
                self.assertEqual(tuple(build_model(spec).eval()(batch).shape), (3, 3))

    def test_checkpoint_reloads_and_matches_frozen_audit_loader(self):
        from scripts.research.audit_market_forecasts import informer_predictions
        from scripts.research.train_informer_gpu import PRESETS, fit, load_forecaster, predict

        data = synthetic_windows()
        rows = np.arange(len(data["origins"]))
        with tempfile.TemporaryDirectory() as folder:
            checkpoint = Path(folder) / "small.pt"
            run = fit(PRESETS["small"], data, rows[:200], rows[200:300], 0, "cpu", settings(), checkpoint)
            self.assertEqual(run["epochs_run"], 2)
            model, scales = load_forecaster(checkpoint)
            mine = predict(model, scales, data["history"][300:340], "cpu")
            frozen = informer_predictions(checkpoint, data["history"][300:340])
        self.assertTrue(np.isfinite(mine).all())
        np.testing.assert_allclose(mine, frozen, rtol=1e-5, atol=1e-5)

    def test_training_is_unchanged_by_test_period_rows(self):
        from scripts.research.train_informer_gpu import PRESETS, fit

        data = synthetic_windows()
        rows = np.arange(len(data["origins"]))
        # torch.save names the archive folder after the file stem, so both runs use one filename.
        with tempfile.TemporaryDirectory() as first_folder, tempfile.TemporaryDirectory() as second_folder:
            first = fit(PRESETS["gru"], data, rows[:200], rows[200:300], 1, "cpu", settings(), Path(first_folder) / "run.pt")
            for key in ("history", "targets", "reference"):
                data[key][300:] = np.nan
            second = fit(PRESETS["gru"], data, rows[:200], rows[200:300], 1, "cpu", settings(), Path(second_folder) / "run.pt")
        self.assertEqual(first["validation_relative_mae"], second["validation_relative_mae"])
        self.assertEqual(first["checkpoint_sha256"], second["checkpoint_sha256"])


if __name__ == "__main__":
    unittest.main()
