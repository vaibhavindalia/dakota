"""Regression checks for the historical NSE archive research intake."""
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from scripts.research.stage_legacy_nse_archive import validate_archive


def archive_with(payload):
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("cm26APR2022bhav.csv", payload)
    return output.getvalue()


class LegacyArchiveTest(unittest.TestCase):
    header = "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,TOTTRDQTY,TIMESTAMP,ISIN,\n"

    def test_stage_only_the_expected_exchange_session(self):
        data = archive_with(self.header + "TEST,EQ,5,6,4,5,1,26-APR-2022,TESTISIN,\n")
        filename, payload, count = validate_archive(data, date(2022, 4, 26))
        self.assertEqual(filename, "cm26APR2022bhav.csv")
        self.assertIn(b"26-APR-2022", payload)
        self.assertEqual(count, 1)

    def test_reject_wrong_date_inside_archive(self):
        data = archive_with(self.header + "TEST,EQ,5,6,4,5,1,25-APR-2022,TESTISIN,\n")
        with self.assertRaisesRegex(ValueError, "session"):
            validate_archive(data, date(2022, 4, 26))

    def test_market_store_reads_legacy_columns(self):
        from src.market.history_store import build_market_history

        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "nse").mkdir()
            (root / "nse" / "cm26APR2022bhav.csv").write_text(
                "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,PREVCLOSE,TOTTRDQTY,TIMESTAMP,ISIN\n"
                "TEST,EQ,5,6,4,5,4.5,100,26-APR-2022,TESTISIN\n",
                encoding="utf-8",
            )
            market = build_market_history(root, root / "history.csv")
            self.assertEqual(len(market), 1)
            self.assertEqual(market.iloc[0]["trade_date"].date(), date(2022, 4, 26))
            self.assertEqual(market.iloc[0]["volume"], 100)
            self.assertEqual(market.iloc[0]["previous_close"], 4.5)

    def test_market_store_retains_distinct_legacy_bse_codes(self):
        from src.market.history_store import build_market_history

        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bse").mkdir()
            (root / "bse" / "EQ080322.CSV").write_text(
                "SC_CODE,SC_NAME,SC_GROUP,OPEN,HIGH,LOW,CLOSE,PREVCLOSE,NO_OF_SHRS\n"
                "540821,ONE,X ,5,6,4,5,4.5,100\n"
                "543341,TWO,B,5,6,4,5,4.5,200\n",
                encoding="utf-8",
            )
            market = build_market_history(root, root / "history.csv")
            self.assertEqual(market["bse_code"].tolist(), ["540821", "543341"])
            self.assertEqual(market["ticker"].tolist(), ["540821", "543341"])
            self.assertEqual(market["volume"].tolist(), [100, 200])
            self.assertEqual(market.iloc[0]["trade_date"].date(), date(2022, 3, 8))
