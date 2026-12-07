"""Validated, event-centred research manifests for Dakota.

The module deliberately does *not* collect a list of alleged manipulation
cases from news or social media.  A record becomes model-ready only after a
researcher supplies its label provenance and point-in-time feature windows.
This keeps the product's live investigation signals separate from the
research dataset used to evaluate model performance.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


SCHEMA_VERSION = "1.0"
DEFAULT_SPLIT_RATIOS = (0.70, 0.15, 0.15)
VALID_RECORD_STATUSES = {"candidate", "verified", "excluded"}
MODEL_READY_OUTCOMES = {"confirmed_manipulation", "non_manipulation_control"}
VALID_SOURCE_TYPES = {
    "regulatory_order",
    "exchange_notice",
    "court_filing",
    "company_filing",
    "news",
    "social_post",
    "market_data",
    "other",
}


class DatasetManifestError(ValueError):
    """Raised when a JSONL manifest cannot be read."""


@dataclass(frozen=True)
class DatasetIssue:
    """One non-silent validation result for a manifest record."""

    event_id: str
    field: str
    message: str
    severity: str = "error"


def _issue(event: Mapping[str, Any], field: str, message: str) -> DatasetIssue:
    return DatasetIssue(str(event.get("event_id") or "<missing event_id>"), field, message)


def _as_mapping(value: Any) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _parse_timestamp(value: Any) -> datetime | None:
    """Return an aware UTC timestamp, or None for an invalid value."""
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = value.strip()
    if candidate.endswith("Z"):
        candidate = f"{candidate[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _timestamp(
    event: Mapping[str, Any],
    value: Any,
    field: str,
    issues: list[DatasetIssue],
    *,
    required: bool = True,
) -> datetime | None:
    parsed = _parse_timestamp(value)
    if parsed is None and required:
        issues.append(_issue(event, field, "must be an ISO-8601 timestamp with a timezone offset"))
    return parsed


def _non_empty_string(
    event: Mapping[str, Any], value: Any, field: str, issues: list[DatasetIssue]
) -> str | None:
    if not isinstance(value, str) or not value.strip():
        issues.append(_issue(event, field, "is required"))
        return None
    return value.strip()


def load_manifest(path: str | Path) -> list[dict[str, Any]]:
    """Load a JSONL event manifest without fabricating or enriching records."""
    manifest = Path(path)
    if not manifest.exists():
        raise DatasetManifestError(f"Event manifest does not exist: {manifest}")

    records: list[dict[str, Any]] = []
    try:
        lines = manifest.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise DatasetManifestError(f"Could not read event manifest: {exc}") from exc

    for line_number, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise DatasetManifestError(f"Invalid JSON on line {line_number}: {exc.msg}") from exc
        if not isinstance(item, dict):
            raise DatasetManifestError(f"Line {line_number} must contain one JSON object")
        records.append(item)
    return records


def validate_event(event: Mapping[str, Any]) -> list[DatasetIssue]:
    """Validate label provenance and point-in-time feature availability."""
    issues: list[DatasetIssue] = []

    _non_empty_string(event, event.get("event_id"), "event_id", issues)
    _non_empty_string(event, event.get("group_id"), "group_id", issues)
    if event.get("schema_version") != SCHEMA_VERSION:
        issues.append(_issue(event, "schema_version", f"must equal {SCHEMA_VERSION!r}"))

    status = event.get("status")
    if status not in VALID_RECORD_STATUSES:
        issues.append(_issue(event, "status", f"must be one of {sorted(VALID_RECORD_STATUSES)}"))

    instrument = _as_mapping(event.get("instrument"))
    if instrument is None:
        issues.append(_issue(event, "instrument", "must be an object containing exchange and ticker"))
    else:
        _non_empty_string(event, instrument.get("exchange"), "instrument.exchange", issues)
        _non_empty_string(event, instrument.get("ticker"), "instrument.ticker", issues)

    event_window = _as_mapping(event.get("event_window"))
    if event_window is None:
        issues.append(_issue(event, "event_window", "must contain start_at and end_at"))
        event_start = event_end = None
    else:
        event_start = _timestamp(event, event_window.get("start_at"), "event_window.start_at", issues)
        event_end = _timestamp(event, event_window.get("end_at"), "event_window.end_at", issues)
    if event_start and event_end and event_end < event_start:
        issues.append(_issue(event, "event_window", "end_at cannot be earlier than start_at"))

    cutoff = _timestamp(event, event.get("prediction_cutoff_at"), "prediction_cutoff_at", issues)
    task = event.get("task", "event_detection")
    if task not in ("event_detection", "onset_forecast"):
        issues.append(_issue(event, "task", "must be event_detection or onset_forecast"))
    if event_start and cutoff:
        if task == "onset_forecast" and cutoff >= event_start:
            issues.append(_issue(event, "prediction_cutoff_at", "onset forecast cutoff must precede event_window.start_at"))
        if task == "event_detection" and cutoff < event_start:
            issues.append(_issue(event, "prediction_cutoff_at", "cannot be before event_window.start_at"))

    feature_windows = _as_mapping(event.get("feature_windows"))
    if feature_windows is None:
        issues.append(_issue(event, "feature_windows", "must contain market and news_social windows"))
    else:
        for window_name in ("market", "news_social"):
            window = _as_mapping(feature_windows.get(window_name))
            prefix = f"feature_windows.{window_name}"
            if window is None:
                issues.append(_issue(event, prefix, "must contain start_at and end_at"))
                continue
            start = _timestamp(event, window.get("start_at"), f"{prefix}.start_at", issues)
            end = _timestamp(event, window.get("end_at"), f"{prefix}.end_at", issues)
            if start and end and end < start:
                issues.append(_issue(event, prefix, "end_at cannot be earlier than start_at"))
            if cutoff and end and end > cutoff:
                issues.append(
                    _issue(event, f"{prefix}.end_at", "cannot be after prediction_cutoff_at (look-ahead leakage)")
                )

    label = _as_mapping(event.get("label"))
    outcome: str | None = None
    label_source_ids: list[str] = []
    if label is None:
        issues.append(_issue(event, "label", "must contain outcome, available_at, and source_ids"))
    else:
        outcome = _non_empty_string(event, label.get("outcome"), "label.outcome", issues)
        _timestamp(event, label.get("available_at"), "label.available_at", issues)
        source_ids = label.get("source_ids")
        if not isinstance(source_ids, list) or not source_ids or not all(
            isinstance(source_id, str) and source_id.strip() for source_id in source_ids
        ):
            issues.append(_issue(event, "label.source_ids", "must be a non-empty list of source ids"))
        else:
            label_source_ids = [source_id.strip() for source_id in source_ids]

    sources = event.get("sources")
    source_by_id: dict[str, Mapping[str, Any]] = {}
    if not isinstance(sources, list) or not sources:
        issues.append(_issue(event, "sources", "must be a non-empty list of documented sources"))
    else:
        for index, raw_source in enumerate(sources):
            prefix = f"sources[{index}]"
            source = _as_mapping(raw_source)
            if source is None:
                issues.append(_issue(event, prefix, "must be an object"))
                continue
            source_id = _non_empty_string(event, source.get("source_id"), f"{prefix}.source_id", issues)
            if source_id and source_id in source_by_id:
                issues.append(_issue(event, f"{prefix}.source_id", "must be unique within an event"))
            elif source_id:
                source_by_id[source_id] = source
            _non_empty_string(event, source.get("authority"), f"{prefix}.authority", issues)
            _non_empty_string(event, source.get("url"), f"{prefix}.url", issues)
            published_at = _timestamp(event, source.get("published_at"), f"{prefix}.published_at", issues)
            source_type = source.get("source_type")
            if source_type not in VALID_SOURCE_TYPES:
                issues.append(_issue(event, f"{prefix}.source_type", f"must be one of {sorted(VALID_SOURCE_TYPES)}"))
            if source.get("used_as_feature") is True and cutoff and published_at and published_at > cutoff:
                issues.append(
                    _issue(event, f"{prefix}.published_at", "feature source is newer than prediction_cutoff_at (look-ahead leakage)")
                )

    missing_label_sources = [source_id for source_id in label_source_ids if source_id not in source_by_id]
    if missing_label_sources:
        issues.append(_issue(event, "label.source_ids", f"unknown source ids: {', '.join(missing_label_sources)}"))

    if status == "verified" and outcome not in MODEL_READY_OUTCOMES:
        issues.append(
            _issue(event, "label.outcome", f"verified records must use one of {sorted(MODEL_READY_OUTCOMES)}")
        )

    if outcome == "confirmed_manipulation":
        primary_label_sources = [
            source_by_id[source_id]
            for source_id in label_source_ids
            if source_id in source_by_id
            and source_by_id[source_id].get("is_primary") is True
            and source_by_id[source_id].get("source_type")
            in {"regulatory_order", "exchange_notice", "court_filing"}
        ]
        if not primary_label_sources:
            issues.append(
                _issue(
                    event,
                    "label.source_ids",
                    "confirmed_manipulation requires a linked primary regulatory, exchange, or court source",
                )
            )

    return issues


def validate_manifest(events: Iterable[Mapping[str, Any]]) -> list[DatasetIssue]:
    """Validate all records and ensure event identifiers never collide."""
    issues: list[DatasetIssue] = []
    seen_ids: set[str] = set()
    for event in events:
        if not isinstance(event, Mapping):
            issues.append(DatasetIssue("<invalid record>", "record", "must be an object"))
            continue
        issues.extend(validate_event(event))
        event_id = event.get("event_id")
        if isinstance(event_id, str) and event_id.strip():
            if event_id in seen_ids:
                issues.append(_issue(event, "event_id", "must be unique within the manifest"))
            seen_ids.add(event_id)
    return issues


def is_model_ready(event: Mapping[str, Any]) -> bool:
    """Return true only for validated labels that can enter an evaluation split."""
    label = _as_mapping(event.get("label")) or {}
    return event.get("status") == "verified" and label.get("outcome") in MODEL_READY_OUTCOMES


def _validated_events(events: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    issues = validate_manifest(events)
    if issues:
        summary = "; ".join(f"{issue.event_id}:{issue.field} {issue.message}" for issue in issues[:5])
        remaining = "" if len(issues) <= 5 else f" (+{len(issues) - 5} more)"
        raise DatasetManifestError(f"Cannot make a split plan until the manifest is valid: {summary}{remaining}")
    return [event for event in events if is_model_ready(event)]


def build_time_safe_split_plan(
    events: Sequence[Mapping[str, Any]], ratios: tuple[float, float, float] = DEFAULT_SPLIT_RATIOS
) -> dict[str, Any]:
    """Create a chronological, group-disjoint train/validation/test plan.

    Split boundaries are calculated over related-event groups, never individual
    records.  The result therefore reports the actual event counts rather than
    pretending that a group-disjoint split can always meet an exact ratio.
    """
    if len(ratios) != 3 or any(ratio <= 0 for ratio in ratios) or abs(sum(ratios) - 1.0) > 1e-9:
        raise ValueError("ratios must be three positive values that sum to 1.0")

    ready_events = _validated_events(events)
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for event in ready_events:
        groups[str(event["group_id"])].append(event)

    if len(groups) < 3:
        raise DatasetManifestError("At least three distinct group_id values are required for train/validation/test")

    def group_cutoff(item: tuple[str, list[Mapping[str, Any]]]) -> tuple[datetime, str]:
        group_id, group_events = item
        latest = max(_parse_timestamp(event["prediction_cutoff_at"]) for event in group_events)
        assert latest is not None
        return latest, group_id

    ordered_groups = sorted(groups.items(), key=group_cutoff)
    group_count = len(ordered_groups)
    train_end = min(group_count - 2, max(1, round(group_count * ratios[0])))
    validation_end = min(
        group_count - 1,
        max(train_end + 1, round(group_count * (ratios[0] + ratios[1]))),
    )

    assignments_by_group: dict[str, str] = {}
    for index, (group_id, _) in enumerate(ordered_groups):
        assignments_by_group[group_id] = "train" if index < train_end else "validation" if index < validation_end else "test"

    assignments: list[dict[str, str]] = []
    for group_id, group_events in ordered_groups:
        split = assignments_by_group[group_id]
        for event in sorted(group_events, key=lambda item: str(item["event_id"])):
            assignments.append(
                {
                    "event_id": str(event["event_id"]),
                    "group_id": group_id,
                    "split": split,
                    "prediction_cutoff_at": str(event["prediction_cutoff_at"]),
                    "outcome": str((_as_mapping(event.get("label")) or {}).get("outcome")),
                }
            )

    counts = Counter(assignment["split"] for assignment in assignments)
    group_counts = Counter(assignments_by_group.values())
    latest_by_split: dict[str, str | None] = {}
    for split in ("train", "validation", "test"):
        timestamps = [
            assignment["prediction_cutoff_at"] for assignment in assignments if assignment["split"] == split
        ]
        latest_by_split[split] = max(timestamps) if timestamps else None

    return {
        "schema_version": SCHEMA_VERSION,
        "method": "chronological_group_disjoint",
        "requested_ratios": {"train": ratios[0], "validation": ratios[1], "test": ratios[2]},
        "actual_event_counts": {split: counts[split] for split in ("train", "validation", "test")},
        "actual_group_counts": {split: group_counts[split] for split in ("train", "validation", "test")},
        "latest_prediction_cutoff_at": latest_by_split,
        "assignments": assignments,
    }


def write_split_plan(path: str | Path, plan: Mapping[str, Any]) -> None:
    """Persist only a plan of event ids; input sources and raw evidence remain untouched."""
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def dataset_status(path: str | Path) -> dict[str, Any]:
    """Return safe, machine-readable progress for the research manifest."""
    manifest = Path(path)
    response: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "manifest_path": str(manifest),
        "manifest_exists": manifest.exists(),
        "event_count": 0,
        "model_ready_event_count": 0,
        "validation_issues": [],
        "split_plan_available": False,
    }
    if not manifest.exists():
        response.update(
            {
                "status": "not_initialized",
                "message": "Create data/research/event_manifest.jsonl from verified primary-source records; no sample cases are fabricated by Dakota.",
            }
        )
        return response

    try:
        events = load_manifest(manifest)
    except DatasetManifestError as exc:
        response.update({"status": "invalid_manifest", "validation_issues": [{"message": str(exc)}]})
        return response

    issues = validate_manifest(events)
    response["event_count"] = len(events)
    response["model_ready_event_count"] = sum(is_model_ready(event) for event in events if isinstance(event, Mapping))
    response["validation_issues"] = [asdict(issue) for issue in issues]
    if issues:
        response["status"] = "needs_attention"
        return response

    try:
        plan = build_time_safe_split_plan(events)
    except DatasetManifestError as exc:
        response.update({"status": "collecting", "message": str(exc)})
        return response

    response.update(
        {
            "status": "ready_for_experiments",
            "split_plan_available": True,
            "split_summary": {
                "actual_event_counts": plan["actual_event_counts"],
                "actual_group_counts": plan["actual_group_counts"],
            },
        }
    )
    return response
