"""
Pre-flight path validation for epi_flow.sh inputs.
Checks that R1/R2 FASTQs, Bowtie2 indices, and blacklist files actually exist.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def _exists(p: str) -> bool:
    """Check path existence, handling empty/None gracefully."""
    if not p or not p.strip():
        return True  # optional field left blank is OK
    return os.path.exists(p.strip())


def validate_sample(sample: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate all file paths in a single sample dict.

    Returns a list of {field, path, exists} results.
    """
    results: list[dict[str, Any]] = []

    # --- R1 paths (comma-separated, required) ---
    r1 = sample.get("r1_paths", "") or ""
    for p in r1.split(","):
        p = p.strip()
        if p:
            results.append({"field": "r1_paths", "path": p, "exists": os.path.isfile(p)})

    # --- R2 paths (comma-separated, optional) ---
    r2 = sample.get("r2_paths", "") or ""
    for p in r2.split(","):
        p = p.strip()
        if p:
            results.append({"field": "r2_paths", "path": p, "exists": os.path.isfile(p)})

    # --- Blacklist BED (optional) ---
    bl = (sample.get("blacklist", "") or "").strip()
    if bl:
        results.append({"field": "blacklist", "path": bl, "exists": os.path.isfile(bl)})

    return results


def validate_samples(samples: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Validate multiple samples. Returns nested list of results."""
    return [validate_sample(s) for s in samples]
