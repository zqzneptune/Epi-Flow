"""
Job Manager — asyncio-based subprocess queue for epi_flow.sh execution.

Handles:
  - Building the CLI command from Sample + Reference (via FK join)
  - Queue-based sequential execution
  - PID tracking, log streaming, and progress parsing
  - Crash recovery on startup
  - Updating Sample.sample_status on completion/failure
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .database import SessionLocal, Job, Sample, Reference

logger = logging.getLogger("epiflow.job_manager")

# ---------------------------------------------------------------------------
# Pipeline step markers (parsed from epi_flow.sh stdout)
# ---------------------------------------------------------------------------
STEP_PATTERNS: list[re.Pattern] = [
    re.compile(r"STEP 1:"),   # Pre-QC & Merging
    re.compile(r"STEP 2:"),   # Adapter Trimming
    re.compile(r"STEP 3:"),   # Alignment
    re.compile(r"STEP 4:"),   # Duplicate Marking
    re.compile(r"STEP 5:"),   # Library Complexity
    re.compile(r"STEP 6:"),   # Filtering
    re.compile(r"STEP 7:"),   # Peak Calling (MACS3)
    re.compile(r"STEP 8:"),   # Signal Tracks & deepTools
]
TOTAL_STEPS = 8

EPI_FLOW_SCRIPT = os.environ.get(
    "EPI_FLOW_SCRIPT",
    str(Path(__file__).resolve().parents[2] / "epi_flow.sh"),
)


class JobManager:
    """Manages a FIFO queue of epi_flow.sh jobs."""

    def __init__(self):
        self._queue: asyncio.Queue[int] = asyncio.Queue()
        self._current_process: Optional[asyncio.subprocess.Process] = None
        self._current_job_id: Optional[int] = None
        self._log_subscribers: dict[int, list[asyncio.Queue]] = {}
        self._worker_task: Optional[asyncio.Task] = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self):
        self._recover_interrupted_jobs()
        self._worker_task = asyncio.create_task(self._worker())
        logger.info("JobManager started")

    async def stop(self):
        if self._worker_task:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
        logger.info("JobManager stopped")

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def enqueue(self, job_id: int):
        self._queue.put_nowait(job_id)
        logger.info("Job %d enqueued (queue size: %d)", job_id, self._queue.qsize())

    async def cancel(self, job_id: int) -> bool:
        if self._current_job_id == job_id and self._current_process:
            try:
                self._current_process.terminate()
            except ProcessLookupError:
                pass
            self._update_job_status(job_id, "Paused")
            return True
        db = SessionLocal()
        try:
            job = db.query(Job).filter(Job.id == job_id).first()
            if job and job.status == "Queued":
                job.status = "Paused"
                if job.sample:
                    job.sample.sample_status = "registered"
                db.commit()
                return True
        finally:
            db.close()
        return False

    def subscribe_logs(self, job_id: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._log_subscribers.setdefault(job_id, []).append(q)
        return q

    def unsubscribe_logs(self, job_id: int, q: asyncio.Queue):
        subs = self._log_subscribers.get(job_id, [])
        if q in subs:
            subs.remove(q)

    # ------------------------------------------------------------------
    # Worker loop
    # ------------------------------------------------------------------
    async def _worker(self):
        while True:
            job_id = await self._queue.get()
            logger.info("Worker picked up job %d", job_id)
            try:
                await self._execute_job(job_id)
            except asyncio.CancelledError:
                self._update_job_status(job_id, "Paused")
                raise
            except Exception:
                logger.exception("Unexpected error in job %d", job_id)
                self._update_job_status(job_id, "Failed")
            finally:
                self._current_job_id = None
                self._current_process = None
                self._queue.task_done()

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------
    async def _execute_job(self, job_id: int):
        db = SessionLocal()
        try:
            job = db.query(Job).filter(Job.id == job_id).first()
            if not job:
                logger.error("Job %d not found", job_id)
                return
            if job.status == "Paused":
                logger.info("Job %d is paused, skipping", job_id)
                return

            sample = job.sample
            # Load reference via FK
            ref = db.query(Reference).filter(
                Reference.id == sample.reference_id
            ).first() if sample.reference_id else None

            cmd = self._build_command(sample, ref)
            cmd_str = " ".join(cmd)

            log_dir = Path(sample.output_dir) / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path = str(log_dir / f"{sample.name}_ui.log")

            job.status = "Running"
            job.started_at = datetime.now(timezone.utc)
            job.command_string = cmd_str
            job.log_path = log_path
            job.current_step = 0
            if sample:
                sample.sample_status = "running"
            db.commit()
            self._current_job_id = job_id
            logger.info("Executing: %s", cmd_str)
        finally:
            db.close()

        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env={**os.environ, "TERM": "dumb"},
        )
        self._current_process = process
        self._update_job_field(job_id, "pid", process.pid)

        current_step = 0
        try:
            with open(log_path, "w") as log_file:
                async for line_bytes in process.stdout:
                    line = line_bytes.decode("utf-8", errors="replace")
                    log_file.write(line)
                    log_file.flush()
                    for i, pat in enumerate(STEP_PATTERNS):
                        if pat.search(line):
                            current_step = i + 1
                            self._update_job_field(job_id, "current_step", current_step)
                            break
                    await self._broadcast_log(job_id, line)
        except asyncio.CancelledError:
            process.terminate()
            raise

        returncode = await process.wait()

        if returncode == 0:
            self._finalize_job(job_id, "Completed", current_step)
        elif returncode in (-signal.SIGTERM, -signal.SIGKILL):
            self._update_job_status(job_id, "Paused")
        else:
            self._finalize_job(job_id, "Failed", current_step,
                               error=f"Exit code {returncode}")

    # ------------------------------------------------------------------
    # Command builder (uses Reference FK, not redundant Sample columns)
    # ------------------------------------------------------------------
    @staticmethod
    def _build_command(sample: Sample, ref: Optional[Reference]) -> list[str]:
        cmd = [
            "bash", EPI_FLOW_SCRIPT,
            "-a", sample.assay_type,
            "-1", sample.r1_paths,
            "-n", sample.name,
            "-o", sample.output_dir,
            "-t", str(sample.threads),
            "-p", sample.peak_mode,
        ]
        if ref:
            cmd.extend(["-x", ref.index_path])
            cmd.extend(["-g", ref.effective_genome_size or "2913022398"])
            if ref.blacklist_path:
                cmd.extend(["-b", ref.blacklist_path])
        if sample.r2_paths:
            cmd.extend(["-2", sample.r2_paths])
        if sample.memory_gb:
            cmd.extend(["-m", str(sample.memory_gb)])
        if sample.keep_tmp:
            cmd.append("--keep-tmp")
        return cmd

    # ------------------------------------------------------------------
    # DB helpers
    # ------------------------------------------------------------------
    def _update_job_status(self, job_id: int, status: str):
        db = SessionLocal()
        try:
            job = db.query(Job).filter(Job.id == job_id).first()
            if job:
                job.status = status
                if status in ("Completed", "Failed", "Paused"):
                    job.finished_at = datetime.now(timezone.utc)
                db.commit()
        finally:
            db.close()

    def _update_job_field(self, job_id: int, field: str, value):
        db = SessionLocal()
        try:
            job = db.query(Job).filter(Job.id == job_id).first()
            if job:
                setattr(job, field, value)
                db.commit()
        finally:
            db.close()

    def _finalize_job(self, job_id: int, status: str, step: int,
                      error: str | None = None):
        db = SessionLocal()
        try:
            job = db.query(Job).filter(Job.id == job_id).first()
            if job:
                job.status = status
                job.current_step = step
                job.finished_at = datetime.now(timezone.utc)
                if error:
                    job.error_message = error
                # Update sample status
                if job.sample:
                    if status == "Completed":
                        job.sample.sample_status = "completed"
                        # Index output paths
                        outdir = job.sample.output_dir
                        outputs = {}
                        for subdir in ("alignments", "peaks", "tracks", "qc", "multiqc"):
                            d = Path(outdir) / subdir
                            if d.exists():
                                outputs[subdir] = [
                                    str(f) for f in d.iterdir() if f.is_file()
                                ]
                        job.output_paths = json.dumps(outputs)
                    elif status == "Failed":
                        job.sample.sample_status = "failed"
                    elif status == "Paused":
                        job.sample.sample_status = "registered"
                db.commit()
        finally:
            db.close()

    def _recover_interrupted_jobs(self):
        db = SessionLocal()
        try:
            running = db.query(Job).filter(Job.status == "Running").all()
            for job in running:
                job.status = "Failed"
                job.error_message = "Interrupted (app restarted)"
                job.finished_at = datetime.now(timezone.utc)
                if job.sample:
                    job.sample.sample_status = "failed"
                logger.warning("Recovered interrupted job %d → Failed", job.id)
            db.commit()
        finally:
            db.close()

    # ------------------------------------------------------------------
    # Log broadcasting
    # ------------------------------------------------------------------
    async def _broadcast_log(self, job_id: int, line: str):
        subs = self._log_subscribers.get(job_id, [])
        for q in subs:
            try:
                q.put_nowait(line)
            except asyncio.QueueFull:
                pass


# Singleton
job_manager = JobManager()
