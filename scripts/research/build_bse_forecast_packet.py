"""Reconstruct a dated market-only packet from fingerprinted legacy BSE files."""
from __future__ import annotations

import argparse
import csv
from datetime import date
from hashlib import sha256
import json
from pathlib import Path


def build_packet(
    root: Path,
    sessions: dict[date, str],
    code: str,
    cutoff: date,
    *,
    lookback: int = 60,
) -> dict:
    selected = sorted(session for session in sessions if session <= cutoff)[-lookback:]
    if lookback < 1 or len(selected) != lookback or selected[-1] != cutoff:
        raise ValueError("The exchange calendar must cover the full lookback through cutoff")
    observations = []
    for session in selected:
        path = root / f"EQ{session:%d%m%y}.CSV"
        payload = path.read_bytes()
        if sha256(payload).hexdigest() != sessions[session]:
            raise ValueError(f"CSV fingerprint mismatch for {session}")
        matches = [
            row for row in csv.DictReader(payload.decode("utf-8-sig").splitlines())
            if row["SC_CODE"].strip() == code
        ]
        if len(matches) > 1:
            raise ValueError(f"Multiple records for BSE code {code} on {session}")
        row = matches[0] if matches else {}
        # A dated archive establishes the session, but lacks a release timestamp.
        # Withhold cutoff-day prices until their availability can be established.
        state = "absent_from_bhavcopy" if not row else "observed_in_bhavcopy"
        if row and session == cutoff:
            state = "cutoff_day_release_time_unverified"
            row = {}
        observations.append({
            "session": session.isoformat(),
            "status": state,
            "open": float(row["OPEN"]) if row else None,
            "high": float(row["HIGH"]) if row else None,
            "low": float(row["LOW"]) if row else None,
            "close": float(row["CLOSE"]) if row else None,
            "previous_close": float(row["PREVCLOSE"]) if row else None,
            "volume": int(row["NO_OF_SHRS"]) if row else None,
        })
    return {
        "schema_version": "bse-market-only-pilot-v1",
        "exchange": "BSE",
        "security_code": code,
        "cutoff_at": f"{cutoff.isoformat()}T18:00:00+05:30",
        "price_basis": "raw_exchange_bhavcopy",
        "delivery_data": None,
        "benchmark_returns": None,
        "observations": observations,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--raw-dir", type=Path, default=Path("data/raw/bse"))
    parser.add_argument("--code", required=True)
    parser.add_argument("--cutoff", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    if manifest["exchange"] != "BSE" or manifest["instrument"]["security_code"] != args.code:
        raise ValueError("Manifest exchange and instrument must match the requested series")
    dates = [date.fromisoformat(record["session"]) for record in manifest["sessions"]]
    if len(set(dates)) != len(dates):
        raise ValueError("Duplicate exchange sessions in manifest")
    packet = build_packet(
        args.raw_dir,
        {session: record["csv_sha256"] for session, record in zip(dates, manifest["sessions"])},
        args.code,
        args.cutoff,
    )
    args.output.write_text(json.dumps(packet, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
