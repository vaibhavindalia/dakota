# Dakota documented-event research dataset

This is Dakota's research dataset pipeline, not its live-risk or investigation feed. It stores only events that a researcher has reviewed and supported with documentary evidence. Dakota must never turn a news article, social post, price move, or model output into a ground-truth manipulation label.

## What belongs in the manifest

Each line of `data/research/event_manifest.jsonl` is one JSON object. A model-ready record has:

- a stable `event_id` and a `group_id` shared by related actions, instruments, and follow-up orders;
- an instrument identifier (`exchange`, `ticker`, and an ISIN when it is available);
- a timezone-aware event window and `prediction_cutoff_at`;
- market and news/social feature windows that end on or before the prediction cutoff;
- a reviewed label with an outcome, the time that label became available, and linked source IDs; and
- documented sources with authority, URL, publication time, source type, and whether each is primary.

For the Jev onset study, set `"task": "onset_forecast"`. Its prediction cutoff must precede the episode start. Records with an omitted task use the existing event-detection convention, which places the cutoff at or after the event starts. The onset study derives its five-session risk set from the exchange calendar and historical universe. Manifest validation checks timestamp ordering at the record level.

Use `confirmed_manipulation` only when its `label.source_ids` includes a primary regulatory order, exchange notice, or court filing. Use `non_manipulation_control` only for a reviewed control record with its rationale and source record. Keep pending or inconclusive matters as `candidate`; they are intentionally excluded from training and evaluation.

The source that establishes a final label may have been published after the market window. That is valid because it is a label, not a model feature. Any source with `used_as_feature: true` must have been public at or before `prediction_cutoff_at`.

## Starter record shape

Do not copy this as a real event. Replace every value with a verified record before placing it in the JSONL manifest.

```json
{
  "schema_version": "1.0",
  "event_id": "authority-order-unique-id",
  "group_id": "related-event-family-id",
  "status": "verified",
  "instrument": { "exchange": "NSE", "ticker": "SYMBOL", "isin": "optional" },
  "event_window": {
    "start_at": "2024-01-01T09:15:00+05:30",
    "end_at": "2024-01-01T15:30:00+05:30"
  },
  "prediction_cutoff_at": "2024-01-01T15:30:00+05:30",
  "feature_windows": {
    "market": { "start_at": "2023-12-01T09:15:00+05:30", "end_at": "2024-01-01T15:30:00+05:30" },
    "news_social": { "start_at": "2023-12-01T00:00:00+05:30", "end_at": "2024-01-01T15:30:00+05:30" }
  },
  "label": {
    "outcome": "confirmed_manipulation",
    "available_at": "2024-03-01T10:00:00+05:30",
    "source_ids": ["primary-order"]
  },
  "sources": [
    {
      "source_id": "primary-order",
      "authority": "Regulator or exchange name",
      "url": "https://primary-source.example/document",
      "published_at": "2024-03-01T10:00:00+05:30",
      "source_type": "regulatory_order",
      "is_primary": true,
      "used_as_feature": false
    }
  ]
}
```

## Inclusion and exclusion rules

Include an event only when the primary document, instrument mapping, date window, and feature availability are recorded. Preserve a document copy or legally permitted immutable reference outside the JSONL file, and record its access date in your research log.

Exclude allegations, rumours, articles that merely repeat allegations, model conclusions, and events without a reliable instrument mapping. News and social material can be a time-aligned feature or context; it cannot establish the `confirmed_manipulation` label by itself.

Maintain a control protocol before adding records: controls should be drawn from the same exchange/time regime where practical, documented with their selection rationale, and must not be silently treated as proof that no misconduct happened.

## Splits and comparisons

Run the validator and create the event-id split plan with:

```powershell
.venv\Scripts\python.exe scripts\research\build_event_dataset.py
```

The default split is 70% train, 15% validation, and 15% test. It is chronological and group-disjoint: related records cannot appear in different splits. Ratios are approximate because keeping related events together is more important than an exact row count. The generated plan contains only IDs and split assignments; it never copies raw evidence.

For the study, use the same labels, time windows, and splits for every system. Treat the conditions as a model × evidence matrix rather than duplicating the market-only arm:

| Evidence available by the cutoff | Classical ML / baseline | JEV/Qwen procedure |
| --- | --- | --- |
| Market data only | Required | Required if the procedure can use the same market-only representation |
| Market data plus news/social context | Required | Required |

Record prompt/model versions, feature definitions, source availability timestamps, compute, latency, and cost. Report precision, recall, F1, PR-AUC, calibration, false-alert burden, and coverage gaps; accuracy alone is inadequate for rare events.
