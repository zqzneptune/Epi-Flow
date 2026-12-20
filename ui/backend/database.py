"""
SQLAlchemy models and database setup for Epi-Flow UI.

Pillars:
  1. Reference  — Bowtie2 index registry (per genome build)
  2. Sample     — Sample-centric metadata (links to Reference via FK)
  3. Batch      — Submission batch (links a set of Jobs to a project)
  4. Job        — Pipeline execution record (links Sample + Batch)
"""

import os
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import (
    create_engine,
    Column,
    Integer,
    String,
    Text,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    event,
)
from sqlalchemy.orm import declarative_base, sessionmaker, relationship

# ---------------------------------------------------------------------------
# Database location – persisted in /data/db/ (inside container)
# or ~/.epi-flow_data/db/ for local dev
# ---------------------------------------------------------------------------
DATA_ROOT = Path(os.environ.get("EPI_FLOW_DATA", Path.home() / ".epi-flow_data"))
DB_DIR = DATA_ROOT / "db"
DB_DIR.mkdir(parents=True, exist_ok=True)
DATABASE_URL = f"sqlite:///{DB_DIR / 'epiflow.db'}"

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})


@event.listens_for(engine, "connect")
def _set_sqlite_pragma(dbapi_conn, _connection_record):
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA journal_mode=WAL;")
    cursor.execute("PRAGMA foreign_keys=ON;")
    cursor.close()


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_reference_root() -> Path:
    """Return the genome reference directory, <EPI_FLOW_DATA>/reference.

    Falls back to /data (the Docker mount) only when EPI_FLOW_DATA is unset.
    Read at call time, not import time, so that callers that delete files
    always honor the current environment.
    """
    return Path(os.environ.get("EPI_FLOW_DATA", "/data")) / "reference"


# ---------------------------------------------------------------------------
# Built-in reference tables (ported from user's Python script)
# ---------------------------------------------------------------------------
EFFECTIVE_SIZES: dict[str, str] = {
    "GRCh37": "2864785220",
    "GRCh38": "2913022398",
    "hg19":   "2864785220",
    "hg38":   "2913022398",
    "T2T":    "3117292070",
    "GRCm37": "2620345972",
    "GRCm38": "2652783500",
    "mm9":    "2620345972",
    "mm10":   "2652783500",
    "GRCm39": "2654621783",
    "mm39":   "2654621783",
    "dm3":    "162367812",
    "dm6":    "142573017",
    "GRCz10": "1369631918",
    "GRCz11": "1368780147",
    "danRer11": "1368780147",
    "WBcel235": "100286401",
    "ce11":   "100286401",
    "TAIR10": "119482012",
    "rn6":    "2787632078",
    "rn7":    "2647915728",
}

# Scientific name / common name → genome build
SPECIES_TO_BUILD: dict[str, str] = {
    "Homo sapiens":             "hg38",
    "homo sapiens":             "hg38",
    "human":                    "hg38",
    "Mus musculus":             "mm10",
    "mus musculus":             "mm10",
    "mouse":                    "mm10",
    "Drosophila melanogaster":  "dm6",
    "drosophila melanogaster":  "dm6",
    "fly":                      "dm6",
    "Danio rerio":              "danRer11",
    "danio rerio":              "danRer11",
    "zebrafish":                "danRer11",
    "Caenorhabditis elegans":   "ce11",
    "caenorhabditis elegans":   "ce11",
    "worm":                     "ce11",
    "Rattus norvegicus":        "rn7",
    "rattus norvegicus":        "rn7",
    "rat":                      "rn7",
}

# Default display info per genome build
BUILD_DISPLAY: dict[str, dict] = {
    "hg38":     {"display_name": "Human (hg38)",     "scientific_name": "Homo sapiens"},
    "hg19":     {"display_name": "Human (hg19)",     "scientific_name": "Homo sapiens"},
    "mm10":     {"display_name": "Mouse (mm10)",     "scientific_name": "Mus musculus"},
    "mm39":     {"display_name": "Mouse (mm39)",     "scientific_name": "Mus musculus"},
    "dm6":      {"display_name": "Fruit Fly (dm6)", "scientific_name": "Drosophila melanogaster"},
    "danRer11": {"display_name": "Zebrafish (danRer11)", "scientific_name": "Danio rerio"},
    "ce11":     {"display_name": "C. elegans (ce11)", "scientific_name": "Caenorhabditis elegans"},
    "rn7":      {"display_name": "Rat (rn7)",        "scientific_name": "Rattus norvegicus"},
}


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class Reference(Base):
    """
    Registry of Bowtie2 reference indices.
    One row per genome build (hg38, mm10, dm6, …).
    """
    __tablename__ = "references"

    id = Column(Integer, primary_key=True, autoincrement=True)

    # Build identifier — the bowtie2 index prefix basename (e.g. "hg38")
    genome_build = Column(String(64), unique=True, nullable=False, index=True)

    # Human-readable labels
    display_name    = Column(String(128), nullable=True)   # "Human (hg38)"
    scientific_name = Column(String(128), nullable=True)   # "Homo sapiens"

    # Bowtie2 index path prefix inside <EPI_FLOW_DATA>/reference/<genome_build>/
    index_path = Column(Text, nullable=False)

    # Effective genome size for MACS3
    effective_genome_size = Column(String(32), nullable=True)

    # Optional auxiliary files (comma-separated filenames, relative to index dir)
    blacklist_path = Column(Text, nullable=True)   # full path to blacklist .bed

    # Index build status
    index_status = Column(
        Enum("ready", "building", "failed", "missing", name="index_status_enum"),
        nullable=False,
        default="missing",
    )
    build_started_at  = Column(DateTime, nullable=True)
    build_finished_at = Column(DateTime, nullable=True)
    build_log_path    = Column(Text, nullable=True)

    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    # Relationships
    samples = relationship("Sample", back_populates="reference")

    def to_dict(self):
        return {
            "id": self.id,
            "genome_build": self.genome_build,
            "display_name": self.display_name,
            "scientific_name": self.scientific_name,
            "index_path": self.index_path,
            "effective_genome_size": self.effective_genome_size,
            "blacklist_path": self.blacklist_path,
            "index_status": self.index_status,
            "build_started_at": self.build_started_at.isoformat() if self.build_started_at else None,
            "build_finished_at": self.build_finished_at.isoformat() if self.build_finished_at else None,
            "build_log_path": self.build_log_path,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Sample(Base):
    """
    Sample-centric record. One row per unique sample in the system.
    Links to a Reference via FK; can be associated with multiple Jobs.
    """
    __tablename__ = "samples"

    id = Column(Integer, primary_key=True, autoincrement=True)

    # System-generated stable identifier (UUID)
    uid = Column(String(36), unique=True, nullable=False, default=lambda: str(uuid.uuid4()))

    # User-provided sample name (unique, human-memorable)
    name = Column(String(255), nullable=False, index=True, unique=True)

    # Assay type (canonical)
    assay_type = Column(
        Enum("atac", "cutrun", "cuttag", "chip", name="assay_enum"),
        nullable=False,
    )

    # Reference genome (FK to Reference table)
    reference_id = Column(Integer, ForeignKey("references.id"), nullable=True)

    # Species as entered by user (preserved for display even if Reference not found)
    species_input = Column(String(128), nullable=True)

    # Read layout
    reads_layout = Column(
        Enum("se", "pe", name="layout_enum"),
        nullable=False,
        default="pe",
    )

    # FASTQ inputs — host paths (directory) and filename lists
    fastq_dir   = Column(Text, nullable=True)        # host folder path
    r1_filenames = Column(Text, nullable=True)       # comma-separated basenames
    r2_filenames = Column(Text, nullable=True)       # comma-separated basenames (PE only)

    # Full resolved paths (used by job_manager at execution time)
    r1_paths = Column(Text, nullable=False)          # comma-separated full paths
    r2_paths = Column(Text, nullable=True)           # comma-separated full paths (PE only)

    # Pipeline parameters
    target     = Column(String(128), nullable=True)  # TF or Histone Mark
    peak_mode  = Column(
        Enum("narrow", "broad", name="peak_enum"), nullable=False, default="narrow"
    )
    threads    = Column(Integer, nullable=False, default=8)
    memory_gb  = Column(Integer, nullable=True)
    keep_tmp   = Column(Boolean, nullable=False, default=False)

    # Output directory (auto-generated from sample name)
    output_dir = Column(Text, nullable=False)

    # Project / batch grouping (user-provided label)
    project = Column(String(255), nullable=True, index=True)

    # Sample lifecycle status
    sample_status = Column(
        Enum("registered", "queued", "running", "completed", "failed",
             name="sample_status_enum"),
        nullable=False,
        default="registered",
    )

    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    # Relationships
    reference = relationship("Reference", back_populates="samples")
    jobs = relationship("Job", back_populates="sample")

    def to_dict(self):
        return {
            "id": self.id,
            "uid": self.uid,
            "name": self.name,
            "assay_type": self.assay_type,
            "reference_id": self.reference_id,
            "genome_build": self.reference.genome_build if self.reference else None,
            "display_name": self.reference.display_name if self.reference else None,
            "species_input": self.species_input,
            "reads_layout": self.reads_layout,
            "fastq_dir": self.fastq_dir,
            "r1_filenames": self.r1_filenames,
            "r2_filenames": self.r2_filenames,
            "r1_paths": self.r1_paths,
            "r2_paths": self.r2_paths,
            "target": self.target,
            "peak_mode": self.peak_mode,
            "threads": self.threads,
            "memory_gb": self.memory_gb,
            "keep_tmp": self.keep_tmp,
            "output_dir": self.output_dir,
            "project": self.project,
            "sample_status": self.sample_status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Batch(Base):
    """Tracks a submission batch of multiple Jobs (one per sample)."""
    __tablename__ = "batches"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name         = Column(String(255), nullable=True)
    project_name = Column(String(255), nullable=True, index=True)
    created_at   = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    jobs = relationship("Job", back_populates="batch", cascade="all, delete-orphan")

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "project_name": self.project_name,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Job(Base):
    """Tracks execution state for a single pipeline run of one sample."""
    __tablename__ = "jobs"

    id        = Column(Integer, primary_key=True, autoincrement=True)
    batch_id  = Column(Integer, ForeignKey("batches.id"), nullable=False, index=True)
    sample_id = Column(Integer, ForeignKey("samples.id"), nullable=False)

    status = Column(
        Enum("Queued", "Running", "Completed", "Failed", "Paused",
             name="status_enum"),
        nullable=False,
        default="Queued",
        index=True,
    )

    pid           = Column(Integer,  nullable=True)
    current_step  = Column(Integer,  nullable=False, default=0)
    total_steps   = Column(Integer,  nullable=False, default=8)
    started_at    = Column(DateTime, nullable=True)
    finished_at   = Column(DateTime, nullable=True)
    error_message = Column(Text,     nullable=True)
    log_path      = Column(Text,     nullable=True)
    output_paths  = Column(Text,     nullable=True)   # JSON-encoded dict
    command_string = Column(Text,    nullable=True)   # Exact CLI used

    batch  = relationship("Batch",  back_populates="jobs")
    sample = relationship("Sample", back_populates="jobs")

    def to_dict(self):
        output = None
        if self.output_paths:
            try:
                output = json.loads(self.output_paths)
            except json.JSONDecodeError:
                output = self.output_paths

        ref = self.sample.reference if self.sample else None
        return {
            "id": self.id,
            "batch_id": self.batch_id,
            "sample_id": self.sample_id,
            "sample_name": self.sample.name if self.sample else None,
            "assay_type":  self.sample.assay_type if self.sample else None,
            "target":      self.sample.target if self.sample else None,
            "species":     self.sample.species_input if self.sample else None,
            "genome_build": ref.genome_build if ref else None,
            "project":     self.sample.project if self.sample else None,
            "status": self.status,
            "pid":    self.pid,
            "current_step": self.current_step,
            "total_steps":  self.total_steps,
            "started_at":   self.started_at.isoformat()  if self.started_at  else None,
            "finished_at":  self.finished_at.isoformat() if self.finished_at else None,
            "error_message": self.error_message,
            "log_path":      self.log_path,
            "output_paths":  output,
            "command_string": self.command_string,
        }


# ---------------------------------------------------------------------------
# Init
# ---------------------------------------------------------------------------
def init_db():
    """Drop all tables then recreate, and seed default References."""
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

    db = SessionLocal()
    try:
        _seed_references(db)
    finally:
        db.close()


def _seed_references(db):
    """Pre-populate default genome builds with metadata."""
    defaults = [
        dict(genome_build="hg38",     index_status="missing"),
        dict(genome_build="hg19",     index_status="missing"),
        dict(genome_build="mm10",     index_status="missing"),
        dict(genome_build="mm39",     index_status="missing"),
        dict(genome_build="dm6",      index_status="missing"),
        dict(genome_build="danRer11", index_status="missing"),
        dict(genome_build="ce11",     index_status="missing"),
        dict(genome_build="rn7",      index_status="missing"),
    ]
    for d in defaults:
        gb = d["genome_build"]
        info = BUILD_DISPLAY.get(gb, {})
        ref = Reference(
            genome_build=gb,
            display_name=info.get("display_name", gb),
            scientific_name=info.get("scientific_name"),
            index_path=str(get_reference_root() / gb / gb),
            effective_genome_size=EFFECTIVE_SIZES.get(gb),
            index_status=d["index_status"],
        )
        db.add(ref)
    db.commit()


def get_db():
    """FastAPI dependency – yields a DB session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
