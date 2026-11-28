"""Research-only utilities for constructing Dakota evaluation datasets.

Nothing in this package labels a company, person, or market event by itself.
It validates records that a researcher has already supported with documented
source material.
"""

from .event_dataset import (
    DEFAULT_SPLIT_RATIOS,
    build_time_safe_split_plan,
    dataset_status,
    load_manifest,
    validate_manifest,
)

__all__ = [
    "DEFAULT_SPLIT_RATIOS",
    "build_time_safe_split_plan",
    "dataset_status",
    "load_manifest",
    "validate_manifest",
]
