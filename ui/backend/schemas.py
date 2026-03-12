"""
Pydantic models for API request/response contracts.
"""

from __future__ import annotations

from typing import Any, Optional
from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# References
# ---------------------------------------------------------------------------
class ReferenceOut(BaseModel):
    id: int
    genome_build: str
    display_name: Optional[str] = None
    scientific_name: Optional[str] = None
    index_path: str
    effective_genome_size: Optional[str] = None
    blacklist_path: Optional[str] = None
    index_status: str  # "ready" | "building" | "failed" | "missing"
    build_started_at: Optional[str] = None
    build_finished_at: Optional[str] = None
    build_log_path: Optional[str] = None
    created_at: Optional[str] = None
    aux_files: list[str] = []


class ReferenceCreate(BaseModel):
    genome_build: str = Field(..., description="Bowtie2 index basename (e.g. hg38)")
    display_name: Optional[str] = None
    scientific_name: Optional[str] = None
    fasta_source: str = Field(..., description="URL or local path to FASTA (.fa/.fa.gz)")


# ---------------------------------------------------------------------------
# Parsing — legacy (v1, kept for compatibility)
# ---------------------------------------------------------------------------
class ParseRequest(BaseModel):
    text: str = Field(..., description="Raw CSV or TSV text")


class ParseResponse(BaseModel):
    delimiter: str
    columns: list[str]
    rows: list[dict[str, Any]]
    column_mapping: dict[str, str]


# ---------------------------------------------------------------------------
# Parsing — v2 (smart enrichment)
# ---------------------------------------------------------------------------
class EnrichRequest(BaseModel):
    """Body for POST /api/parse/v2 — minimal table + host FASTQ directory."""
    fastq_dir: str = Field(
        ...,
        description=(
            "Host filesystem path to the folder containing raw FASTQ files. "
            "E.g. /home/user/run1/fastqs/"
        ),
    )
    table_text: str = Field(
        ...,
        description="CSV or TSV with columns: sample_id, species, assay_type, reads_1, reads_2, target",
    )
    project_name: Optional[str] = None


class EnrichedRow(BaseModel):
    """One enriched pipeline-ready row, derived from the user's minimal table row."""
    # User inputs (preserved)
    sample_id: str
    species_input: str
    assay_type: str          # canonical (atac/cutrun/cuttag/chip)
    reads_1_input: str       # as typed by user
    reads_2_input: Optional[str] = None
    target: Optional[str] = None

    # Resolved reference info
    reference_id: Optional[int] = None
    genome_build: Optional[str] = None
    display_name: Optional[str] = None
    index_path: Optional[str] = None
    effective_genome_size: Optional[str] = None
    blacklist_path: Optional[str] = None
    index_status: Optional[str] = None   # "ready" | "missing" | etc.
    use_blacklist: bool = False           # default: user toggleable

    # Detected FASTQ paths
    reads_layout: str = "pe"             # "se" or "pe"
    r1_paths: Optional[str] = None       # comma-separated full paths
    r2_paths: Optional[str] = None       # comma-separated full paths

    # Pipeline defaults (user-editable in preview)
    peak_mode: str = "narrow"
    threads: int = 8
    memory_gb: Optional[int] = None
    keep_tmp: bool = False

    # Validation
    warnings: list[str] = []
    errors: list[str] = []


class EnrichResponse(BaseModel):
    rows: list[EnrichedRow]
    global_warnings: list[str] = []


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
class PathCheck(BaseModel):
    field: str
    path: str
    exists: bool


class ValidateRequest(BaseModel):
    samples: list[dict[str, Any]]


class ValidateResponse(BaseModel):
    results: list[list[PathCheck]]


# ---------------------------------------------------------------------------
# Submit / Jobs
# ---------------------------------------------------------------------------
class SampleSubmit(BaseModel):
    """One sample to be submitted for processing."""
    # User-provided identity
    name: str           # user-given unique sample name

    # Core parameters
    assay_type: str
    reference_id: Optional[int] = None   # FK to Reference table
    species_input: Optional[str] = None  # raw string from user input

    # FASTQ info
    reads_layout: str = "pe"
    fastq_dir: Optional[str] = None
    r1_filenames: Optional[str] = None
    r2_filenames: Optional[str] = None
    r1_paths: str
    r2_paths: Optional[str] = None

    # Pipeline parameters
    target: Optional[str] = None
    peak_mode: str = "narrow"
    threads: int = 8
    memory_gb: Optional[int] = None
    keep_tmp: bool = False
    use_blacklist: bool = False

    # Project grouping
    project: Optional[str] = None


class SubmitRequest(BaseModel):
    project_name: Optional[str] = None
    samples: list[SampleSubmit]


class BatchOut(BaseModel):
    id: int
    name: Optional[str] = None
    project_name: Optional[str] = None
    created_at: Optional[str] = None


class JobOut(BaseModel):
    id: int
    batch_id: int
    sample_id: int
    sample_name: Optional[str] = None
    assay_type: Optional[str] = None
    target: Optional[str] = None
    species: Optional[str] = None
    genome_build: Optional[str] = None
    project: Optional[str] = None
    status: str
    pid: Optional[int] = None
    current_step: int = 0
    total_steps: int = 8
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    error_message: Optional[str] = None
    log_path: Optional[str] = None
    output_paths: Optional[Any] = None
    command_string: Optional[str] = None


class SubmitResponse(BaseModel):
    jobs: list[JobOut]
    batch: BatchOut
    message: str


class SampleOut(BaseModel):
    id: int
    uid: str
    name: str
    assay_type: str
    reference_id: Optional[int] = None
    genome_build: Optional[str] = None
    display_name: Optional[str] = None
    species_input: Optional[str] = None
    reads_layout: str
    fastq_dir: Optional[str] = None
    r1_filenames: Optional[str] = None
    r2_filenames: Optional[str] = None
    r1_paths: str
    r2_paths: Optional[str] = None
    target: Optional[str] = None
    peak_mode: str
    threads: int
    memory_gb: Optional[int] = None
    keep_tmp: bool
    output_dir: str
    project: Optional[str] = None
    sample_status: str
    created_at: Optional[str] = None
