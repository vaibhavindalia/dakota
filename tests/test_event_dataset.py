"""Tests for Dakota's documented-event research manifest rules."""
from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from src.research.event_dataset import DatasetManifestError, build_time_safe_split_plan, validate_manifest


def event_record(index: int, *, group_id: str | None = None, outcome: str = "confirmed_manipulation") -> dict:
    day = index + 1
    timestamp = f"2024-01-{day:02d}T10:00:00+05:30"
    source_type = "regulatory_order" if outcome == "confirmed_manipulation" else "exchange_notice"
    return {
        "schema_version": "1.0",
        "event_id": f"event-{index}",
        "group_id": group_id or f"group-{index}",
        "status": "verified",
        "instrument": {"exchange": "NSE", "ticker": f"TICK{index}"},
        "event_window": {"start_at": timestamp, "end_at": timestamp},
        "prediction_cutoff_at": timestamp,
        "feature_windows": {
            "market": {"start_at": timestamp, "end_at": timestamp},
            "news_social": {"start_at": timestamp, "end_at": timestamp},
        },
        "label": {
            "outcome": outcome,
            "available_at": f"2024-02-{day:02d}T10:00:00+05:30",
            "source_ids": ["label-source"],
        },
        "sources": [
            {
                "source_id": "label-source",
                "authority": "Example regulator",
                "url": f"https://regulator.example/orders/{index}",
                "published_at": f"2024-02-{day:02d}T10:00:00+05:30",
                "source_type": source_type,
                "is_primary": True,
                "used_as_feature": False,
            }
        ],
    }


def test_verified_record_requires_primary_label_source():
    record = event_record(1)
    record["sources"][0]["is_primary"] = False

    issues = validate_manifest([record])

    assert any("primary regulatory" in issue.message for issue in issues)


def test_feature_data_after_cutoff_is_rejected():
    record = event_record(1)
    record["feature_windows"]["news_social"]["end_at"] = "2024-01-02T10:00:01+05:30"

    issues = validate_manifest([record])

    assert any("look-ahead leakage" in issue.message for issue in issues)


def test_onset_forecast_requires_cutoff_before_event():
    record = event_record(1)
    record["task"] = "onset_forecast"
    assert any(issue.field == "prediction_cutoff_at" for issue in validate_manifest([record]))

    cutoff = "2024-01-01T18:00:00+05:30"
    record["prediction_cutoff_at"] = cutoff
    for name in ("market", "news_social"):
        record["feature_windows"][name] = {"start_at": cutoff, "end_at": cutoff}
    assert validate_manifest([record]) == []


def test_related_events_stay_in_one_chronological_split():
    records = [event_record(index) for index in range(1, 9)]
    related = deepcopy(records[1])
    related["event_id"] = "event-2-follow-up"
    related["group_id"] = records[1]["group_id"]
    records.append(related)

    plan = build_time_safe_split_plan(records)
    assignments = {row["event_id"]: row["split"] for row in plan["assignments"]}

    assert assignments["event-2"] == assignments["event-2-follow-up"]
    assert {row["split"] for row in plan["assignments"]} == {"train", "validation", "test"}
    assert plan["latest_prediction_cutoff_at"]["train"] <= plan["latest_prediction_cutoff_at"]["validation"]
    assert plan["latest_prediction_cutoff_at"]["validation"] <= plan["latest_prediction_cutoff_at"]["test"]


def test_fewer_than_three_groups_cannot_make_experiment_split():
    records = [event_record(1, group_id="related"), event_record(2, group_id="related")]

    with pytest.raises(DatasetManifestError, match="three distinct group_id"):
        build_time_safe_split_plan(records)


def test_dataset_status_api_reports_uninitialized_manifest_without_claiming_cases():
    from src.security.config_guard import get_api_token
    response = TestClient(
        app,
        headers={"Authorization": f"Bearer {get_api_token()}"},
    ).get("/api/research/event-dataset/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "not_initialized"
    assert payload["event_count"] == 0
    assert payload["manifest_path"] == "data/research/event_manifest.jsonl"
