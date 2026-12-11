"""Freeze a BSE equity bhavcopy manifest, or restore its fingerprinted CSVs."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from time import sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

SOURCE = "https://www.bseindia.com/download/BhavCopy/Equity/EQ{:%d%m%y}_CSV.ZIP"
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.bseindia.com/"}
REQUIRED_FIELDS = ("SC_CODE", "SC_GROUP", "SC_TYPE", "CLOSE", "PREVCLOSE", "NO_OF_SHRS")


def extract(data: bytes, session: date) -> bytes:
    name = f"EQ{session:%d%m%y}.CSV"
    with ZipFile(BytesIO(data)) as archive:
        members = [info for info in archive.infolist() if info.filename.upper() == name]
        if len(members) != 1:
            raise ValueError(f"Expected exactly one {name} member")
        payload = archive.read(members[0])
    header = payload.decode("utf-8-sig").split("\n", 1)[0].strip().split(",")
    if not set(REQUIRED_FIELDS).issubset(header):
        raise ValueError(f"{name} is missing required BSE columns")
    return payload


def download(session: date, attempts: int = 4) -> bytes | None:
    """Return the archive bytes, or None when BSE publishes no archive for the weekday."""
    pages = 0
    for attempt in range(attempts):
        try:
            with urlopen(Request(SOURCE.format(session), headers=HEADERS), timeout=60) as response:
                data = response.read()
            if not data.startswith(b"PK"):
                # BSE answers a holiday with an HTML page; repeat once to rule out a transient error page.
                pages += 1
                if pages == 2:
                    return None
                failure = ValueError("non-ZIP response")
            else:
                extract(data, session)
                return data
        except HTTPError as error:
            if error.code == 404:
                return None
            failure = error
        except (OSError, BadZipFile) as error:
            failure = error
        sleep(2 ** attempt)
    raise RuntimeError(f"Could not download {session}: {failure}")


def build(start: date, end: date, raw_dir: Path, scope: str, pause: float) -> dict:
    sessions, missing = [], []
    raw_dir.mkdir(parents=True, exist_ok=True)
    day = start
    while day <= end:
        if day.weekday() < 5:
            data = download(day)
            if data is None:
                missing.append(day.isoformat())
            else:
                payload = extract(data, day)
                (raw_dir / f"EQ{day:%d%m%y}.CSV").write_bytes(payload)
                sessions.append({
                    "session": day.isoformat(),
                    "source": SOURCE.format(day),
                    "retrieved_at": datetime.now(timezone.utc).isoformat(),
                    "rows": payload.count(b"\n") - 1,
                    "archive_sha256": sha256(data).hexdigest(),
                    "csv_sha256": sha256(payload).hexdigest(),
                })
            sleep(pause)
        day += timedelta(days=1)
    return {
        "schema_version": "1.0", "scope": scope, "exchange": "BSE",
        "sessions": sessions, "weekdays_without_archive": missing,
    }


def sync(manifest: dict, raw_dir: Path, pause: float) -> dict:
    raw_dir.mkdir(parents=True, exist_ok=True)
    counts = {"present": 0, "downloaded": 0}
    for row in manifest["sessions"]:
        session = date.fromisoformat(row["session"])
        path = raw_dir / f"EQ{session:%d%m%y}.CSV"
        if path.exists() and sha256(path.read_bytes()).hexdigest() == row["csv_sha256"]:
            counts["present"] += 1
            continue
        data = download(session)
        if data is None:
            raise ValueError(f"BSE no longer serves the archive for {session}")
        payload = extract(data, session)
        # The archive bytes can be re-zipped by BSE; the extracted CSV is the frozen input.
        if sha256(payload).hexdigest() != row["csv_sha256"]:
            raise ValueError(f"CSV fingerprint mismatch for {session}")
        path.write_bytes(payload)
        counts["downloaded"] += 1
        sleep(pause)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=Path("data/raw/bse"))
    parser.add_argument("--pause", type=float, default=0.25, help="Seconds between BSE requests")
    commands = parser.add_subparsers(dest="command", required=True)
    frozen = commands.add_parser("build", help="Download a weekday range and write its manifest")
    frozen.add_argument("--start", type=date.fromisoformat, required=True)
    frozen.add_argument("--end", type=date.fromisoformat, required=True)
    frozen.add_argument("--scope", required=True)
    frozen.add_argument("--output", type=Path, required=True)
    restore = commands.add_parser("sync", help="Restore and verify every CSV listed in manifests")
    restore.add_argument("manifests", type=Path, nargs="+")
    args = parser.parse_args()
    if args.command == "build":
        manifest = build(args.start, args.end, args.raw_dir, args.scope, args.pause)
        args.output.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print(len(manifest["sessions"]), "sessions;", len(manifest["weekdays_without_archive"]), "weekdays without archive")
    else:
        for path in args.manifests:
            print(path, sync(json.loads(path.read_bytes()), args.raw_dir, args.pause))


if __name__ == "__main__":
    main()
