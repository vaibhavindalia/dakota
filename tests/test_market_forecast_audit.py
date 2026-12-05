import unittest

import numpy as np

from scripts.research.audit_market_forecasts import score


class ForecastAuditTest(unittest.TestCase):
    def test_direction_counts_flat_labels_and_abstentions(self):
        actual = np.array([[1, 2, 3], [-1, 2, 3], [-1, 2, 3], [0, 2, 3]])
        predicted = np.array([[1, 2, 3], [0, 2, 3], [1, 2, 3], [1, 2, 3]])
        result = score(actual, predicted, np.array([1, 1, 2, 2]))
        self.assertEqual(result["nonflat_return_rows"], 3)
        self.assertAlmostEqual(result["direction_accuracy_nonflat"], 1 / 3)
        self.assertAlmostEqual(result["balanced_direction_accuracy_nonflat"], 0.5)
        self.assertAlmostEqual(result["direction_coverage_nonflat"], 2 / 3)
        self.assertAlmostEqual(result["equal_date_mae"][0], 1)
