# Research-data folder

Place the reviewed JSONL manifest at `event_manifest.jsonl`. It is intentionally absent until real, primary-source-supported records are available.

Run `scripts/research/build_event_dataset.py --check-only` to validate a manifest. Run it without `--check-only` only after validation succeeds to write the derived `split_plan.json`.

See `docs/RESEARCH_EVENT_DATASET.md` for the data contract, inclusion rules, and experiment design.
