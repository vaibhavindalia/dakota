"""Validate Dakota's documented-event manifest and generate a split plan.

Usage (from the Dakota repository):
    .venv\Scripts\python.exe scripts\research\build_event_dataset.py

The command never downloads cases or converts news/social posts into labels.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.research.event_dataset import (  # noqa: E402
    DatasetManifestError,
    build_time_safe_split_plan,
    load_manifest,
    validate_manifest,
    write_split_plan,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate Dakota's documented-event research dataset.")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=ROOT / "data" / "research" / "event_manifest.jsonl",
        help="JSONL manifest of researcher-verified event records.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "data" / "research" / "split_plan.json",
        help="Destination for the event-id split plan.",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Validate the manifest without writing a split plan.",
    )
    args = parser.parse_args()

    try:
        events = load_manifest(args.manifest)
    except DatasetManifestError as exc:
        print(f"Dataset manifest error: {exc}", file=sys.stderr)
        return 2

    issues = validate_manifest(events)
    if issues:
        print(f"Manifest has {len(issues)} validation issue(s):", file=sys.stderr)
        for issue in issues:
            print(f"- {issue.event_id} / {issue.field}: {issue.message}", file=sys.stderr)
        return 2

    try:
        plan = build_time_safe_split_plan(events)
    except (DatasetManifestError, ValueError) as exc:
        print(f"Dataset is valid but not ready for a split plan: {exc}", file=sys.stderr)
        return 3

    if args.check_only:
        print("Manifest is valid and ready for a chronological, group-disjoint split plan.")
        return 0

    write_split_plan(args.output, plan)
    counts = plan["actual_event_counts"]
    print(
        f"Wrote {args.output} "
        f"(train={counts['train']}, validation={counts['validation']}, test={counts['test']})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
