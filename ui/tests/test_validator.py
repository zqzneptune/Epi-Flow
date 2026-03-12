"""
Tests for the path validator module.
"""

import os
import tempfile

import pytest
from ui.backend.validator import validate_sample, validate_samples


class TestValidateSample:
    def test_existing_r1_file(self, tmp_path):
        f = tmp_path / "test_R1.fastq.gz"
        f.touch()
        result = validate_sample({"r1_paths": str(f)})
        r1_checks = [r for r in result if r["field"] == "r1_paths"]
        assert len(r1_checks) == 1
        assert r1_checks[0]["exists"] is True

    def test_missing_r1_file(self):
        result = validate_sample({"r1_paths": "/nonexistent/r1.fastq.gz"})
        r1_checks = [r for r in result if r["field"] == "r1_paths"]
        assert len(r1_checks) == 1
        assert r1_checks[0]["exists"] is False

    def test_comma_separated_r1(self, tmp_path):
        f1 = tmp_path / "lane1_R1.fastq.gz"
        f2 = tmp_path / "lane2_R1.fastq.gz"
        f1.touch()
        f2.touch()
        result = validate_sample({"r1_paths": f"{f1},{f2}"})
        r1_checks = [r for r in result if r["field"] == "r1_paths"]
        assert len(r1_checks) == 2
        assert all(r["exists"] for r in r1_checks)

    def test_missing_r2_file(self):
        result = validate_sample({
            "r1_paths": "/nonexistent/r1.fq.gz",
            "r2_paths": "/nonexistent/r2.fq.gz",
        })
        r2_checks = [r for r in result if r["field"] == "r2_paths"]
        assert len(r2_checks) == 1
        assert r2_checks[0]["exists"] is False

    def test_empty_optional_fields(self):
        result = validate_sample({"r1_paths": "", "r2_paths": "", "blacklist": ""})
        # Should have no checks for empty fields
        assert len(result) == 0

    def test_blacklist_missing(self):
        result = validate_sample({"blacklist": "/nonexistent/blacklist.bed"})
        bl_checks = [r for r in result if r["field"] == "blacklist"]
        assert len(bl_checks) == 1
        assert bl_checks[0]["exists"] is False


class TestValidateSamples:
    def test_multiple_samples(self, tmp_path):
        f1 = tmp_path / "s1_R1.fastq.gz"
        f1.touch()
        samples = [
            {"r1_paths": str(f1)},
            {"r1_paths": "/nonexistent/r1.fq.gz"},
        ]
        results = validate_samples(samples)
        assert len(results) == 2
        assert results[0][0]["exists"] is True
        assert results[1][0]["exists"] is False
