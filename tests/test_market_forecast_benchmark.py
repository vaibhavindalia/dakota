import unittest

import numpy as np

from scripts.research.benchmark_market_forecasts import chronological_split, fuse_ridge, make_windows


class MarketForecastTest(unittest.TestCase):
    def test_history_and_targets_use_disjoint_sessions(self):
        close = np.exp(np.arange(67, dtype=float) * 0.01)[:, None]
        volume = np.full_like(close, 100)
        features, targets, origins = make_windows(close, volume)
        self.assertEqual(origins.tolist(), [59, 60, 61])
        np.testing.assert_allclose(targets[0], [0.05, np.sqrt(5) * 0.01, np.log1p(100)])
        close[60, 0] *= 2
        changed, _, _ = make_windows(close, volume)
        np.testing.assert_array_equal(changed[0], features[0])
        volume[63, 0] = np.nan
        _, _, missing = make_windows(close, volume)
        self.assertEqual(len(missing), 0)

    def test_purge_prevents_training_on_targets_from_next_split(self):
        origin = np.repeat(np.arange(59, 129), 2)
        train, validation, test = chronological_split(origin)
        self.assertLess(origin[train].max() + 5, origin[validation].min())
        self.assertLess(origin[validation].max() + 5, origin[test].min())

    def test_informer_input_uses_only_history_and_matches_baseline_rows(self):
        close = np.exp(np.arange(67, dtype=float) * 0.01)[:, None]
        volume = np.arange(67, dtype=float)[:, None] + 1
        features, targets, origins = make_windows(close, volume)
        daily, daily_targets, daily_origins = make_windows(close, volume, daily=True)
        self.assertEqual(daily.shape, (len(features), 59, 2))
        np.testing.assert_array_equal(daily_targets, targets)
        np.testing.assert_array_equal(daily_origins, origins)
        self.assertAlmostEqual(float(daily[0, -1, 1]), np.log1p(volume[59, 0]), places=6)
        volume[60, 0] = 999
        changed, _, _ = make_windows(close, volume, daily=True)
        np.testing.assert_array_equal(changed[0], daily[0])

    def test_fused_ridge_preserves_scaled_pipeline_predictions(self):
        from sklearn.compose import TransformedTargetRegressor
        from sklearn.linear_model import Ridge
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler

        x = np.array([[1, 20], [4, 40], [5, 15], [7, 10]], dtype=np.float32)
        y = np.column_stack((5 + x[:, 0], 50 - 2 * x[:, 1]))
        model = TransformedTargetRegressor(
            regressor=make_pipeline(StandardScaler(), Ridge(alpha=1)), transformer=StandardScaler(),
        ).fit(x, y)
        weights, offset = fuse_ridge(model)
        np.testing.assert_allclose(x @ weights + offset, model.predict(x), atol=1e-5)
