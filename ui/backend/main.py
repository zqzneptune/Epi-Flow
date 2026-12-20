"""
FastAPI application — REST API and WebSocket for Epi-Flow UI.

Endpoints:
  - /api/parse         (legacy CSV parse)
  - /api/parse/upload  (legacy file upload parse)
  - /api/parse/v2      (new: minimal table + fastq_dir → enriched preview)
  - /api/submit        (queue samples for pipeline execution)
  - /api/jobs          (list/get/cancel/resume jobs)
  - /api/samples       (list/get completed samples)
  - /api/references    (CRUD + build/rebuild for genome indices)
  - /api/files         (file browser for /data/output)
  - /api/download      (download output files)
  - /ws/logs/{job_id}  (live log streaming)
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import tempfile
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    HTTPException,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .database import (
    get_db, init_db, get_reference_root,
    Job, Sample, Reference, Batch,
    SPECIES_TO_BUILD, EFFECTIVE_SIZES,
    SessionLocal,
)
from .job_manager import job_manager
from .parser import parse_table, parse_uploaded_file, enrich_samples
from .schemas import (
    BatchOut,
    EnrichRequest,
    EnrichResponse,
    EnrichedRow,
    JobOut,
    ParseRequest,
    ParseResponse,
    ReferenceCreate,
    ReferenceOut,
    SampleOut,
    SubmitRequest,
    SubmitResponse,
    ValidateRequest,
    ValidateResponse,
)
from .validator import validate_samples

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("epiflow.api")


# ---------------------------------------------------------------------------
# App lifecycle
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    await job_manager.start()
    logger.info("Epi-Flow API ready")
    yield
    await job_manager.stop()


app = FastAPI(
    title="Epi-Flow UI API",
    version="0.2.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Parsing — legacy v1
# ---------------------------------------------------------------------------
@app.post("/api/parse", response_model=ParseResponse)
async def parse_text(req: ParseRequest):
    """Parse pasted CSV/TSV text (legacy column-mapping mode)."""
    try:
        result = parse_table(req.text)
        return ParseResponse(**result)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Parse error: {exc}")


@app.post("/api/parse/upload", response_model=ParseResponse)
async def parse_upload(file: UploadFile = File(...)):
    """Parse an uploaded CSV/TSV file (legacy mode)."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file provided")
    allowed_ext = (".csv", ".tsv", ".txt")
    if not any(file.filename.lower().endswith(ext) for ext in allowed_ext):
        raise HTTPException(status_code=400,
                            detail=f"Unsupported file type. Allowed: {allowed_ext}")
    content = await file.read()
    try:
        result = parse_uploaded_file(content, file.filename)
        return ParseResponse(**result)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Parse error: {exc}")


# ---------------------------------------------------------------------------
# Parsing — v2 (smart enrichment)
# ---------------------------------------------------------------------------
@app.post("/api/parse/v2", response_model=EnrichResponse)
async def parse_enrich(req: EnrichRequest, db: Session = Depends(get_db)):
    """
    Parse a minimal sample table + FASTQ directory path.
    Returns fully enriched rows with reference info, detected FASTQ paths,
    default pipeline parameters, and validation warnings.
    """
    try:
        result = enrich_samples(
            fastq_dir=req.fastq_dir,
            table_text=req.table_text,
            db=db,
        )
        rows = [EnrichedRow(**r) for r in result["rows"]]
        return EnrichResponse(
            rows=rows,
            global_warnings=result.get("global_warnings", []),
        )
    except Exception as exc:
        logger.exception("Error in /api/parse/v2")
        raise HTTPException(status_code=400, detail=f"Enrichment error: {exc}")


@app.post("/api/parse/v2/upload", response_model=EnrichResponse)
async def parse_enrich_upload(
    fastq_dir: str,
    project_name: str = "",
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """Parse an uploaded minimal CSV/TSV file with FASTQ enrichment."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file provided")
    content = await file.read()
    table_text = content.decode("utf-8", errors="replace")
    try:
        result = enrich_samples(fastq_dir=fastq_dir, table_text=table_text, db=db)
        rows = [EnrichedRow(**r) for r in result["rows"]]
        return EnrichResponse(rows=rows, global_warnings=result.get("global_warnings", []))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Enrichment error: {exc}")


# ---------------------------------------------------------------------------
# Validation (path existence check)
# ---------------------------------------------------------------------------
@app.post("/api/validate", response_model=ValidateResponse)
async def validate_paths(req: ValidateRequest):
    """Pre-flight check: verify all file paths exist on the server."""
    results = validate_samples(req.samples)
    return ValidateResponse(results=results)


# ---------------------------------------------------------------------------
# Submit / Jobs
# ---------------------------------------------------------------------------
@app.post("/api/submit", response_model=SubmitResponse)
async def submit_jobs(req: SubmitRequest, db: Session = Depends(get_db)):
    """Queue samples for pipeline execution."""
    created_jobs: list[dict] = []
    project = req.project_name or ""

    batch_label = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if project:
        batch_label = f"{project} — {batch_label}"

    batch = Batch(name=batch_label, project_name=project or None)
    db.add(batch)
    db.flush()

    for s in req.samples:
        # Resolve Reference via FK
        ref = None
        if s.reference_id:
            ref = db.query(Reference).filter(Reference.id == s.reference_id).first()
        if not ref and s.species_input:
            # Fallback: try to find by scientific name or genome_build
            ref = db.query(Reference).filter(
                (Reference.genome_build == s.species_input) |
                (Reference.scientific_name == s.species_input)
            ).first()
        if not ref:
            raise HTTPException(
                status_code=400,
                detail=f"Reference not found for sample '{s.name}'. "
                       "Please add it in the Reference Manager.",
            )

        # Determine blacklist to use
        blacklist_to_use = ref.blacklist_path if s.use_blacklist else None

        # Auto-generate output dir
        output_dir = f"/data/output/samples/{s.name}"

        # Upsert sample
        sample = db.query(Sample).filter(Sample.name == s.name).first()
        if sample:
            # Update existing record
            sample.assay_type   = s.assay_type
            sample.reference_id = ref.id
            sample.species_input = s.species_input
            sample.reads_layout = s.reads_layout
            sample.fastq_dir    = s.fastq_dir
            sample.r1_filenames = s.r1_filenames
            sample.r2_filenames = s.r2_filenames
            sample.r1_paths     = s.r1_paths
            sample.r2_paths     = s.r2_paths
            sample.target       = s.target
            sample.peak_mode    = s.peak_mode
            sample.threads      = s.threads
            sample.memory_gb    = s.memory_gb
            sample.keep_tmp     = s.keep_tmp
            sample.project      = s.project or project or None
            sample.sample_status = "queued"
        else:
            sample = Sample(
                name=s.name,
                assay_type=s.assay_type,
                reference_id=ref.id,
                species_input=s.species_input,
                reads_layout=s.reads_layout,
                fastq_dir=s.fastq_dir,
                r1_filenames=s.r1_filenames,
                r2_filenames=s.r2_filenames,
                r1_paths=s.r1_paths,
                r2_paths=s.r2_paths,
                target=s.target,
                peak_mode=s.peak_mode,
                threads=s.threads,
                memory_gb=s.memory_gb,
                keep_tmp=s.keep_tmp,
                output_dir=output_dir,
                project=s.project or project or None,
                sample_status="queued",
            )

        db.add(sample)
        db.flush()

        job = Job(batch_id=batch.id, sample_id=sample.id, status="Queued")
        db.add(job)
        db.flush()

        created_jobs.append(job.to_dict())
        job_manager.enqueue(job.id)

    db.commit()

    return SubmitResponse(
        jobs=[JobOut(**j) for j in created_jobs],
        batch=BatchOut(**batch.to_dict()),
        message=f"Queued {len(created_jobs)} job(s) in batch '{batch.name}'",
    )


# ---------------------------------------------------------------------------
# Job endpoints
# ---------------------------------------------------------------------------
@app.get("/api/jobs", response_model=list[JobOut])
async def list_jobs(
    status: str | None = None,
    active_only: bool = False,
    limit: int = 100,
    db: Session = Depends(get_db),
):
    """List jobs. Use active_only=true to get only Queued/Running."""
    query = db.query(Job).order_by(Job.id.desc())
    if active_only:
        query = query.filter(Job.status.in_(["Queued", "Running"]))
    elif status:
        query = query.filter(Job.status == status)
    jobs = query.limit(limit).all()
    return [JobOut(**j.to_dict()) for j in jobs]


@app.get("/api/jobs/{job_id}", response_model=JobOut)
async def get_job(job_id: int, db: Session = Depends(get_db)):
    job = db.query(Job).filter(Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return JobOut(**job.to_dict())


@app.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: int):
    success = await job_manager.cancel(job_id)
    if not success:
        raise HTTPException(status_code=400, detail="Job cannot be cancelled")
    return {"message": f"Job {job_id} cancelled"}


@app.post("/api/jobs/{job_id}/resume")
async def resume_job(job_id: int, db: Session = Depends(get_db)):
    job = db.query(Job).filter(Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.status not in ("Failed", "Paused"):
        raise HTTPException(status_code=400,
                            detail=f"Cannot resume job with status '{job.status}'")
    job.status = "Queued"
    job.error_message = None
    job.finished_at = None
    if job.sample:
        job.sample.sample_status = "queued"
    db.commit()
    job_manager.enqueue(job.id)
    return {"message": f"Job {job_id} re-queued"}


@app.get("/api/jobs/{job_id}/logs")
async def get_job_logs(job_id: int, tail: int = 200, db: Session = Depends(get_db)):
    job = db.query(Job).filter(Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if not job.log_path:
        return {"lines": []}
    try:
        with open(job.log_path, "r") as f:
            lines = f.readlines()
        return {"lines": lines[-tail:]}
    except FileNotFoundError:
        return {"lines": []}


# ---------------------------------------------------------------------------
# Sample endpoints
# ---------------------------------------------------------------------------
@app.get("/api/samples", response_model=list[SampleOut])
async def list_samples(
    assay_type: str | None = None,
    project: str | None = None,
    sample_status: str | None = None,
    limit: int = 200,
    db: Session = Depends(get_db),
):
    """List samples, optionally filtered by assay_type, project, or sample_status."""
    query = db.query(Sample).order_by(Sample.created_at.desc())
    if assay_type:
        query = query.filter(Sample.assay_type == assay_type)
    if project:
        query = query.filter(Sample.project == project)
    if sample_status:
        query = query.filter(Sample.sample_status == sample_status)
    samples = query.limit(limit).all()
    return [SampleOut(**s.to_dict()) for s in samples]


@app.get("/api/samples/{sample_id}", response_model=SampleOut)
async def get_sample(sample_id: int, db: Session = Depends(get_db)):
    s = db.query(Sample).filter(Sample.id == sample_id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Sample not found")
    return SampleOut(**s.to_dict())


@app.get("/api/samples/{sample_id}/jobs", response_model=list[JobOut])
async def get_sample_jobs(sample_id: int, db: Session = Depends(get_db)):
    s = db.query(Sample).filter(Sample.id == sample_id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Sample not found")
    jobs = db.query(Job).filter(Job.sample_id == sample_id).order_by(Job.id.desc()).all()
    return [JobOut(**j.to_dict()) for j in jobs]


# ---------------------------------------------------------------------------
# Reference Manager endpoints
# ---------------------------------------------------------------------------
@app.get("/api/references", response_model=list[ReferenceOut])
async def list_references(db: Session = Depends(get_db)):
    refs = db.query(Reference).order_by(Reference.genome_build).all()
    results = []
    base_ref_dir = get_reference_root()
    for r in refs:
        r_dict = r.to_dict()
        aux_files = []
        species_dir = base_ref_dir / r.genome_build
        if species_dir.exists() and species_dir.is_dir():
            for item in species_dir.iterdir():
                if (item.is_file()
                        and not item.name.endswith(".bt2")
                        and not item.name.endswith(".bt2l")
                        and item.name != "build.log"):
                    aux_files.append(item.name)
        r_dict["aux_files"] = sorted(aux_files)
        results.append(ReferenceOut(**r_dict))
    return results


@app.get("/api/references/{ref_id}", response_model=ReferenceOut)
async def get_reference(ref_id: int, db: Session = Depends(get_db)):
    ref = db.query(Reference).filter(Reference.id == ref_id).first()
    if not ref:
        raise HTTPException(status_code=404, detail="Reference not found")
    r_dict = ref.to_dict()
    r_dict["aux_files"] = []
    return ReferenceOut(**r_dict)


def _run_build_reference(ref_id: int, fasta_source: str):
    """Background task: build bowtie2 index, then update DB status."""
    db = SessionLocal()
    try:
        ref = db.query(Reference).filter(Reference.id == ref_id).first()
        if not ref:
            return
        gb = ref.genome_build
        base_dir = get_reference_root() / gb
        base_dir.mkdir(parents=True, exist_ok=True)
        log_path = base_dir / "build.log"

        ref.index_status = "building"
        ref.build_started_at = datetime.now(timezone.utc)
        ref.build_log_path = str(log_path)
        db.commit()

        # Build command
        if fasta_source.startswith("http://") or fasta_source.startswith("https://"):
            cmd = (
                f"wget -c -O {gb}.fa.gz '{fasta_source}' && "
                f"gunzip -f {gb}.fa.gz && "
                f"bowtie2-build {gb}.fa {gb} && "
                f"rm -f {gb}.fa"
            )
        elif fasta_source.endswith(".gz"):
            cmd = (
                f"zcat '{fasta_source}' > {gb}.fa && "
                f"bowtie2-build {gb}.fa {gb} && "
                f"rm -f {gb}.fa"
            )
        else:
            cmd = f"bowtie2-build '{fasta_source}' {gb}"

        with open(log_path, "w") as f_out:
            f_out.write(f"Building index for {gb}...\nCommand: {cmd}\n\n")
            f_out.flush()
            proc = subprocess.Popen(
                cmd, shell=True, cwd=str(base_dir),
                stdout=f_out, stderr=subprocess.STDOUT,
            )
            proc.wait()

        # Refresh status
        db.refresh(ref)
        if proc.returncode == 0:
            ref.index_status = "ready"
            ref.build_finished_at = datetime.now(timezone.utc)
        else:
            ref.index_status = "failed"
            ref.build_finished_at = datetime.now(timezone.utc)
        db.commit()

    except Exception as e:
        logger.error(f"Build task error for ref_id={ref_id}: {e}")
        try:
            ref = db.query(Reference).filter(Reference.id == ref_id).first()
            if ref:
                ref.index_status = "failed"
                db.commit()
        except Exception:
            pass
    finally:
        db.close()


@app.post("/api/references/build")
async def build_reference(
    req: ReferenceCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """Build a new Bowtie2 index (or register an existing directory as 'ready')."""
    gb = req.genome_build.strip()
    if not gb:
        raise HTTPException(status_code=400, detail="genome_build cannot be empty")

    from .database import BUILD_DISPLAY
    info = BUILD_DISPLAY.get(gb, {})

    ref = db.query(Reference).filter(Reference.genome_build == gb).first()
    if ref:
        if ref.index_status == "building":
            raise HTTPException(status_code=400, detail=f"Reference '{gb}' is already building.")
        # Rebuild: reset status
        ref.index_status = "building"
        ref.build_started_at = None
        ref.build_finished_at = None
    else:
        ref = Reference(
            genome_build=gb,
            display_name=req.display_name or info.get("display_name", gb),
            scientific_name=req.scientific_name or info.get("scientific_name"),
            index_path=str(get_reference_root() / gb / gb),
            effective_genome_size=EFFECTIVE_SIZES.get(gb),
            index_status="building",
        )
        db.add(ref)

    db.flush()
    ref_id = ref.id
    db.commit()

    background_tasks.add_task(_run_build_reference, ref_id, req.fasta_source)
    return {"message": f"Started building index for '{gb}'.", "ref_id": ref_id}


@app.post("/api/references/{ref_id}/rebuild")
async def rebuild_reference(
    ref_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """Re-trigger a build for an existing reference."""
    ref = db.query(Reference).filter(Reference.id == ref_id).first()
    if not ref:
        raise HTTPException(status_code=404, detail="Reference not found")
    if ref.index_status == "building":
        raise HTTPException(status_code=400, detail="Already building.")

    # Need a fasta source stored; for rebuild, the FASTA should already have been used.
    # We'll look for it in the log or require user to re-submit via /build.
    raise HTTPException(
        status_code=400,
        detail="To rebuild, use POST /api/references/build with the same genome_build and a new fasta_source.",
    )


@app.post("/api/references/{genome_build}/upload")
async def upload_aux_file(
    genome_build: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """Upload an auxiliary file (e.g., blacklist .bed) to a reference directory."""
    ref = db.query(Reference).filter(Reference.genome_build == genome_build).first()
    if not ref:
        raise HTTPException(status_code=404, detail=f"Reference '{genome_build}' not found")
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file provided")

    target_dir = get_reference_root() / genome_build
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / file.filename

    try:
        with open(target_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save file: {e}")

    # If it's a blacklist BED file, auto-link it to the reference record
    fn_lower = file.filename.lower()
    if "blacklist" in fn_lower and fn_lower.endswith(".bed"):
        ref.blacklist_path = str(target_path)
        db.commit()
        return {"message": f"Uploaded '{file.filename}' and linked as blacklist for '{genome_build}'."}

    return {"message": f"Uploaded '{file.filename}' to '{genome_build}' reference directory."}


@app.patch("/api/references/{ref_id}")
async def update_reference(
    ref_id: int,
    blacklist_path: str | None = None,
    db: Session = Depends(get_db),
):
    """Update reference metadata (e.g., set blacklist_path manually)."""
    ref = db.query(Reference).filter(Reference.id == ref_id).first()
    if not ref:
        raise HTTPException(status_code=404, detail="Reference not found")
    if blacklist_path is not None:
        ref.blacklist_path = blacklist_path if blacklist_path.strip() else None
    db.commit()
    return {"message": "Reference updated."}


@app.delete("/api/references/{ref_id}")
async def delete_reference(ref_id: int, db: Session = Depends(get_db)):
    """Mark a reference as 'missing' and remove its index files from disk."""
    ref = db.query(Reference).filter(Reference.id == ref_id).first()
    if not ref:
        raise HTTPException(status_code=404, detail="Reference not found")

    gb = ref.genome_build
    # Don't delete the DB record (samples may link to it); just reset status
    ref.index_status = "missing"
    ref.blacklist_path = None
    ref.build_started_at = None
    ref.build_finished_at = None
    db.commit()

    # Remove from disk
    target_dir = get_reference_root() / gb
    if target_dir.exists() and target_dir.is_dir():
        try:
            shutil.rmtree(target_dir)
        except Exception as e:
            raise HTTPException(
                status_code=500,
                detail=f"DB updated but failed to delete directory: {e}",
            )
    return {"message": f"Reference '{gb}' index deleted. Record kept (status=missing)."}


@app.get("/api/references/logs/{genome_build}")
async def get_reference_build_logs(genome_build: str, tail: int = 100):
    log_path = get_reference_root() / genome_build / "build.log"
    if not log_path.exists():
        return {"lines": ["No build log found."]}
    try:
        with open(log_path, "r") as f:
            lines = f.readlines()
        return {"lines": lines[-tail:]}
    except Exception as e:
        return {"lines": [f"Error reading log: {e}"]}


# ---------------------------------------------------------------------------
# File Browser
# ---------------------------------------------------------------------------
@app.get("/api/files")
async def list_files(path: str = ""):
    base_dir = Path("/data/output")
    target_dir = (base_dir / path).resolve()
    if not str(target_dir).startswith(str(base_dir)):
        raise HTTPException(status_code=400, detail="Invalid path")
    if not target_dir.exists() or not target_dir.is_dir():
        return []
    items = []
    for item in target_dir.iterdir():
        stat = item.stat()
        items.append({
            "name": item.name,
            "path": str(item.relative_to(base_dir)),
            "is_dir": item.is_dir(),
            "size": stat.st_size,
            "modified": stat.st_mtime,
        })
    return sorted(items, key=lambda x: (not x["is_dir"], x["name"]))


class DownloadRequest(BaseModel):
    paths: list[str]


@app.post("/api/download")
async def download_files(req: DownloadRequest):
    base_dir = Path("/data/output")
    if not req.paths:
        raise HTTPException(status_code=400, detail="No paths provided")
    valid_paths = []
    for p in req.paths:
        target = (base_dir / p).resolve()
        if str(target).startswith(str(base_dir)) and target.exists():
            valid_paths.append(target)
    if not valid_paths:
        raise HTTPException(status_code=404, detail="Files not found")
    if len(valid_paths) == 1 and valid_paths[0].is_file():
        return FileResponse(path=valid_paths[0], filename=valid_paths[0].name)
    zip_fd, zip_path = tempfile.mkstemp(suffix=".zip", prefix="epiflow_download_")
    os.close(zip_fd)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in valid_paths:
            if p.is_file():
                zf.write(p, p.name)
            else:
                for root, _, files in os.walk(p):
                    for f in files:
                        fp = Path(root) / f
                        zf.write(fp, fp.relative_to(p.parent))
    return FileResponse(path=zip_path, filename="epiflow_results.zip",
                        media_type="application/zip")


# ---------------------------------------------------------------------------
# WebSocket (live log streaming)
# ---------------------------------------------------------------------------
@app.websocket("/ws/logs/{job_id}")
async def websocket_logs(websocket: WebSocket, job_id: int):
    await websocket.accept()
    q = job_manager.subscribe_logs(job_id)
    try:
        while True:
            line = await asyncio.wait_for(q.get(), timeout=30.0)
            await websocket.send_text(line)
    except (asyncio.TimeoutError, WebSocketDisconnect):
        pass
    finally:
        job_manager.unsubscribe_logs(job_id, q)
