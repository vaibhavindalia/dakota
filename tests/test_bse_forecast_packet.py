"""Verify that a historical market packet uses only selected BSE sessions."""
from datetime import date
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.research.build_bse_forecast_packet import build_packet


class BseForecastPacketTest(unittest.TestCase):
    def test_lookback_keeps_missing_days_and_excludes_later_data(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            sessions = {}
            for day, code in ((7, "123456"), (8, "654321")):
                data = (
                    "SC_CODE,OPEN,HIGH,LOW,CLOSE,PREVCLOSE,NO_OF_SHRS\n"
                    f"{code},1,2,1,2,1,100\n"
                ).encode()
                (root / f"EQ{day:02d}0322.CSV").write_bytes(data)
                sessions[date(2022, 3, day)] = sha256(data).hexdigest()

            cutoff = date(2022, 3, 8)
            expected = build_packet(root, sessions, "123456", cutoff, lookback=2)
            later = b"SC_CODE,OPEN,HIGH,LOW,CLOSE,PREVCLOSE,NO_OF_SHRS\n123456,5,5,5,5,5,999\n"
            (root / "EQ090322.CSV").write_bytes(later)
            (root / "later-enforcement-order.json").write_text('{"finding":"outcome"}', encoding="utf-8")
            sessions[date(2022, 3, 9)] = sha256(later).hexdigest()
            self.assertEqual(expected, build_packet(root, sessions, "123456", cutoff, lookback=2))
            self.assertEqual(expected["observations"][0]["volume"], 100)
            self.assertIsNone(expected["observations"][1]["volume"])
            self.assertIsNone(expected["observations"][1]["close"])
            (root / "EQ080322.CSV").write_bytes(later)
            sessions[cutoff] = sha256(later).hexdigest()
            latest = build_packet(root, sessions, "123456", cutoff, lookback=2)["observations"][-1]
            self.assertEqual(latest["status"], "cutoff_day_release_time_unverified")
            self.assertIsNone(latest["close"])
            (root / "EQ070322.CSV").write_bytes(later)
            with self.assertRaisesRegex(ValueError, "fingerprint"):
                build_packet(root, sessions, "123456", cutoff, lookback=2)
