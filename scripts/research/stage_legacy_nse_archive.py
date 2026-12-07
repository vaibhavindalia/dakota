"""Validate a legacy NSE equity bhavcopy and stage it under data/raw/nse."""
from __future__ import annotations

import argparse
import csv
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
REQUIRED_FIELDS = {"SYMBOL", "SERIES", "OPEN", "HIGH", "LOW", "CLOSE", "TOTTRDQTY", "TIMESTAMP", "ISIN"}


def validate_archive(data: bytes, session: date) -> tuple[str, bytes, int]:
    month = MONTHS[session.month - 1]
    filename = f"cm{session.day:02d}{month}{session.year}bhav.csv"
    exchange_date = f"{session.day:02d}-{month}-{session.year}"
    with ZipFile(BytesIO(data)) as archive:
        matching = [info for info in archive.infolist() if info.filename.lower() == filename.lower()]
        if len(matching) != 1:
            raise ValueError(f"Expected exactly one {filename} member for the session")
        payload = archive.read(matching[0])

    reader = csv.DictReader(payload.decode("utf-8-sig").splitlines())
    if not REQUIRED_FIELDS.issubset(reader.fieldnames or ()):
        raise ValueError("Archive is missing required legacy NSE columns")

    count = 0
    for row in reader:
        if (row.get("TIMESTAMP") or "").strip().upper() != exchange_date:
            raise ValueError(f"Row timestamp does not match expected session {session}")
        count += 1
    if count == 0:
        raise ValueError("Archive contains no observations")
    return filename, payload, count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--session", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    data = args.archive.read_bytes()
    filename, payload, count = validate_archive(data, args.session)
    output = ROOT / "data" / "raw" / "nse" / filename
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with output.open("xb") as target:
            target.write(payload)
    except FileExistsError:
        if output.read_bytes() != payload:
            raise ValueError(f"Existing input differs from the archive: {output}") from None
    print(json.dumps({
        "session": args.session.isoformat(),
        "source": f"https://archives.nseindia.com/content/historical/EQUITIES/{args.session.year}/{MONTHS[args.session.month - 1]}/{filename}.zip",
        "path": output.relative_to(ROOT).as_posix(),
        "rows": count,
        "archive_sha256": sha256(data).hexdigest(),
        "csv_sha256": sha256(payload).hexdigest(),
    }, indent=2))


if __name__ == "__main__":
    main()
