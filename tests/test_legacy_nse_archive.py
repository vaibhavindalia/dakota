"""Regression checks for the historical NSE archive research intake."""
from datetime import date
from io import BytesIO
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
