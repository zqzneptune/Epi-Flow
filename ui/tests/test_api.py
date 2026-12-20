"""
Integration tests for the FastAPI backend — v2 API contracts.
"""

import os
from pathlib import Path

import pytest
tempfile_dir = None

# Redirect the DB to a tmp directory BEFORE importing the app modules
import tempfile as _tf
_tmp_dir = _tf.mkdtemp(prefix="epiflow_test_")
os.environ["EPI_FLOW_DATA"] = _tmp_dir

from fastapi.testclient import TestClient
from ui.backend.main import app
from ui.backend.database import (
    init_db, engine, Base, SessionLocal, Reference, get_reference_root,
)


@pytest.fixture(autouse=True)
def setup_db(tmp_path, monkeypatch):
    """Reset DB for each test (init_db does drop_all + create_all + seed).

    Reference files resolve under tmp_path, so no test in this module can read
    or delete a real /data/reference index, even inside a live container.
    """
    monkeypatch.setenv("EPI_FLOW_DATA", str(tmp_path))
    init_db()
    yield
    Base.metadata.drop_all(bind=engine)


client = TestClient(app)


# ---------------------------------------------------------------------------
# Parsing v1 (legacy)
# ---------------------------------------------------------------------------
class TestParseEndpoints:
    def test_parse_tsv_text(self):
        text = "sample_name\tassay_type\tr1_paths\nS1\tatac\t/data/s1.fq.gz"
        r = client.post("/api/parse", json={"text": text})
        assert r.status_code == 200
        data = r.json()
        assert data["delimiter"] == "\t"
        assert len(data["rows"]) == 1

    def test_parse_csv_text(self):
        text = "sample_name,assay_type,r1_paths\nS1,chip,/data/s1.fq.gz"
        r = client.post("/api/parse", json={"text": text})
        assert r.status_code == 200

    def test_parse_empty_text(self):
        r = client.post("/api/parse", json={"text": ""})
        assert r.status_code == 400


# ---------------------------------------------------------------------------
# Parse v2 (enrichment)
# ---------------------------------------------------------------------------
class TestParseV2Endpoint:
    def test_enrichment_minimal_table(self):
        text = (
            "sample_id\tspecies\tassay_type\treads_1\treads_2\ttarget\n"
            "S1\tHomo sapiens\tatac\tS1_R1.fastq.gz\tS1_R2.fastq.gz\t\n"
        )
        r = client.post("/api/parse/v2", json={
            "fastq_dir": "/nonexistent_dir",
            "table_text": text,
        })
        assert r.status_code == 200
        data = r.json()
        assert len(data["rows"]) == 1
        row = data["rows"][0]
        assert row["sample_id"] == "S1"
        assert row["assay_type"] == "atac"
        assert row["reads_layout"] == "pe"
        # hg38 should be found in seeded references
        assert row["genome_build"] == "hg38"
        assert row["index_status"] == "missing"  # newly seeded refs start as missing

    def test_enrichment_unknown_species(self):
        text = (
            "sample_id\tspecies\tassay_type\treads_1\ttarget\n"
            "S1\tXenopus laevis\tatac\tS1_R1.fastq.gz\t\n"
        )
        r = client.post("/api/parse/v2", json={
            "fastq_dir": "/nonexistent_dir",
            "table_text": text,
        })
        assert r.status_code == 200
        row = r.json()["rows"][0]
        assert len(row["errors"]) > 0

    def test_enrichment_assay_synonyms(self):
        text = (
            "sample_id\tspecies\tassay_type\treads_1\treads_2\ttarget\n"
            "S1\thg38\tCUT&Tag\tS1_R1.fastq.gz\tS1_R2.fastq.gz\tH3K27ac\n"
        )
        r = client.post("/api/parse/v2", json={
            "fastq_dir": "/tmp",
            "table_text": text,
        })
        assert r.status_code == 200
        row = r.json()["rows"][0]
        assert row["assay_type"] == "cuttag"

    def test_enrichment_se_layout(self):
        text = (
            "sample_id\tspecies\tassay_type\treads_1\ttarget\n"
            "S1\thg38\tatac\tS1_R1.fastq.gz\t\n"
        )
        r = client.post("/api/parse/v2", json={
            "fastq_dir": "/tmp",
            "table_text": text,
        })
        assert r.status_code == 200
        row = r.json()["rows"][0]
        assert row["reads_layout"] == "se"


# ---------------------------------------------------------------------------
# References
# ---------------------------------------------------------------------------
class TestReferenceEndpoints:
    def test_list_references(self):
        r = client.get("/api/references")
        assert r.status_code == 200
        refs = r.json()
        assert len(refs) >= 1
        # Check new fields are present
        assert "genome_build" in refs[0]
        assert "index_status" in refs[0]
        assert "effective_genome_size" in refs[0]
        assert "scientific_name" in refs[0]

    def test_seeded_references_have_expected_fields(self):
        r = client.get("/api/references")
        refs = {r["genome_build"]: r for r in r.json()}
        assert "hg38" in refs
        assert refs["hg38"]["scientific_name"] == "Homo sapiens"
        assert refs["hg38"]["effective_genome_size"] == "2913022398"
        assert refs["hg38"]["display_name"] == "Human (hg38)"

    def test_reference_root_follows_env(self, tmp_path, monkeypatch):
        assert get_reference_root() == tmp_path / "reference"
        # Path check only: nothing may touch the disk while the variable is unset
        monkeypatch.delenv("EPI_FLOW_DATA")
        assert get_reference_root() == Path("/data/reference")

    def test_delete_reference_marks_missing(self, tmp_path, monkeypatch):
        monkeypatch.setenv("EPI_FLOW_DATA", str(tmp_path))
        hg38_dir = tmp_path / "reference" / "hg38"
        mm10_dir = tmp_path / "reference" / "mm10"
        for d in (hg38_dir, mm10_dir):
            d.mkdir(parents=True)
            (d / f"{d.name}.1.bt2").touch()

        r = client.get("/api/references")
        hg38 = next(ref for ref in r.json() if ref["genome_build"] == "hg38")
        r2 = client.delete(f"/api/references/{hg38['id']}")
        assert r2.status_code == 200
        # Check it's now missing in DB
        r3 = client.get("/api/references")
        hg38_after = next(ref for ref in r3.json() if ref["genome_build"] == "hg38")
        assert hg38_after["index_status"] == "missing"
        # Only the requested index is removed, and only under EPI_FLOW_DATA
        assert not hg38_dir.exists()
        assert (mm10_dir / "mm10.1.bt2").exists()


# ---------------------------------------------------------------------------
# Submit
# ---------------------------------------------------------------------------
class TestSubmitEndpoints:
    def _get_ref_id(self, genome_build: str) -> int:
        r = client.get("/api/references")
        for ref in r.json():
            if ref["genome_build"] == genome_build:
                return ref["id"]
        raise ValueError(f"No reference for {genome_build}")

    def test_submit_creates_job_and_sample(self):
        ref_id = self._get_ref_id("hg38")
        r = client.post("/api/submit", json={
            "project_name": "TestProject",
            "samples": [{
                "name":          "TestSample",
                "assay_type":    "atac",
                "reference_id":  ref_id,
                "species_input": "Homo sapiens",
                "reads_layout":  "pe",
                "r1_paths":      "/data/r1.fq.gz",
                "r2_paths":      "/data/r2.fq.gz",
                "peak_mode":     "narrow",
                "threads":       4,
                "keep_tmp":      False,
                "use_blacklist": False,
            }]
        })
        assert r.status_code == 200
        data = r.json()
        assert len(data["jobs"]) == 1
        assert data["jobs"][0]["status"] == "Queued"
        assert data["batch"]["project_name"] == "TestProject"

    def test_submit_upserts_existing_sample(self):
        ref_id = self._get_ref_id("mm10")
        payload = {
            "samples": [{
                "name":          "UpsertSample",
                "assay_type":    "chip",
                "reference_id":  ref_id,
                "r1_paths":      "/data/r1.fq.gz",
                "peak_mode":     "narrow",
                "threads":       8,
                "keep_tmp":      False,
                "use_blacklist": False,
            }]
        }
        r1 = client.post("/api/submit", json=payload)
        assert r1.status_code == 200
        r2 = client.post("/api/submit", json=payload)
        assert r2.status_code == 200
        # Should now have 2 jobs but 1 sample
        samples = client.get("/api/samples").json()
        upsert_samples = [s for s in samples if s["name"] == "UpsertSample"]
        assert len(upsert_samples) == 1

    def test_submit_missing_reference_raises(self):
        r = client.post("/api/submit", json={
            "samples": [{
                "name":          "BadSample",
                "assay_type":    "atac",
                "reference_id":  99999,
                "r1_paths":      "/data/r1.fq.gz",
                "peak_mode":     "narrow",
                "threads":       8,
                "keep_tmp":      False,
                "use_blacklist": False,
            }]
        })
        assert r.status_code == 400


# ---------------------------------------------------------------------------
# Samples endpoint
# ---------------------------------------------------------------------------
class TestSamplesEndpoints:
    def _submit_sample(self, name: str, assay: str, project: str = "") -> dict:
        r = client.get("/api/references")
        ref_id = next(ref["id"] for ref in r.json() if ref["genome_build"] == "hg38")
        client.post("/api/submit", json={
            "project_name": project,
            "samples": [{
                "name": name, "assay_type": assay,
                "reference_id": ref_id, "r1_paths": "/data/r1.fq.gz",
                "peak_mode": "narrow", "threads": 4,
                "keep_tmp": False, "use_blacklist": False,
            }]
        })

    def test_list_samples(self):
        self._submit_sample("S1", "atac", "ProjA")
        r = client.get("/api/samples")
        assert r.status_code == 200
        assert len(r.json()) >= 1

    def test_filter_by_assay(self):
        self._submit_sample("A1", "atac")
        self._submit_sample("C1", "chip")
        r = client.get("/api/samples", params={"assay_type": "atac"})
        names = [s["name"] for s in r.json()]
        assert "A1" in names
        assert "C1" not in names

    def test_filter_by_project(self):
        self._submit_sample("P1", "atac", "ProjectX")
        self._submit_sample("P2", "chip", "ProjectY")
        r = client.get("/api/samples", params={"project": "ProjectX"})
        names = [s["name"] for s in r.json()]
        assert "P1" in names
        assert "P2" not in names

    def test_get_sample_detail(self):
        self._submit_sample("Detail1", "atac")
        samples = client.get("/api/samples").json()
        sid = samples[0]["id"]
        r = client.get(f"/api/samples/{sid}")
        assert r.status_code == 200
        assert "uid" in r.json()     # system UUID present
        assert "genome_build" in r.json()

    def test_get_sample_jobs(self):
        self._submit_sample("JobSample", "chip")
        sid = client.get("/api/samples").json()[0]["id"]
        r = client.get(f"/api/samples/{sid}/jobs")
        assert r.status_code == 200
        assert len(r.json()) >= 1


# ---------------------------------------------------------------------------
# Job endpoints
# ---------------------------------------------------------------------------
class TestJobEndpoints:
    def test_list_active_only(self):
        r_refs = client.get("/api/references")
        ref_id = r_refs.json()[0]["id"]
        client.post("/api/submit", json={"samples": [{
            "name": "ActiveJob", "assay_type": "atac",
            "reference_id": ref_id, "r1_paths": "/d/r1.fq.gz",
            "peak_mode": "narrow", "threads": 4,
            "keep_tmp": False, "use_blacklist": False,
        }]})
        r = client.get("/api/jobs", params={"active_only": True})
        assert r.status_code == 200
        statuses = {j["status"] for j in r.json()}
        assert statuses <= {"Queued", "Running"}

    def test_get_nonexistent_job(self):
        r = client.get("/api/jobs/99999")
        assert r.status_code == 404

    def test_job_includes_project_and_genome(self):
        r_refs = client.get("/api/references")
        ref_id = next(ref["id"] for ref in r_refs.json() if ref["genome_build"] == "hg38")
        client.post("/api/submit", json={
            "project_name": "MyProject",
            "samples": [{
                "name": "GPJob", "assay_type": "atac",
                "reference_id": ref_id, "r1_paths": "/d/r1.fq.gz",
                "species_input": "Homo sapiens",
                "peak_mode": "narrow", "threads": 4,
                "keep_tmp": False, "use_blacklist": False,
            }]
        })
        jobs = client.get("/api/jobs").json()
        j = next(j for j in jobs if j.get("sample_name") == "GPJob")
        assert j["genome_build"] == "hg38"
        assert j["project"] == "MyProject"
