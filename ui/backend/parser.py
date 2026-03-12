"""
Two-mode parser for Epi-Flow UI.

Mode 1 (legacy, /api/parse):
    parse_table(text) / parse_uploaded_file(bytes, filename)
    — auto-detect CSV/TSV, map columns to epi_flow.sh flags.

Mode 2 (new, /api/parse/v2):
    enrich_samples(fastq_dir, table_text, db_session)
    — parse a minimal user table (sample_id, species, assay_type,
      reads_1, reads_2, target), resolve Reference records from the DB,
      detect FASTQ files on disk, and return fully enriched pipeline rows.
"""

from __future__ import annotations

import csv
import glob
import io
import os
import re
from typing import Any, Optional

import pandas as pd
from sqlalchemy.orm import Session


# ---------------------------------------------------------------------------
# Assay canonicalization
# ---------------------------------------------------------------------------
ASSAY_SYNONYMS: dict[str, str] = {
    "atac":      "atac",
    "atac-seq":  "atac",
    "atacseq":   "atac",
    "cuttag":    "cuttag",
    "cut&tag":   "cuttag",
    "cut-tag":   "cuttag",
    "cutntag":   "cuttag",
    "cut&run":   "cutrun",
    "cut-run":   "cutrun",
    "cutrun":    "cutrun",
    "cutnrun":   "cutrun",
    "chip":      "chip",
    "chipseq":   "chip",
    "chip-seq":  "chip",
    "chip_seq":  "chip",
}

ALLOWED_ASSAYS = set(ASSAY_SYNONYMS.values())

# Assays that REQUIRE paired-end reads
PE_REQUIRED_ASSAYS = {"cuttag", "cutrun"}

# Assays where target is optional (ATAC has no target)
TARGET_OPTIONAL_ASSAYS = {"atac"}


# ---------------------------------------------------------------------------
# FASTQ detection patterns (priority-ordered)
# ---------------------------------------------------------------------------
R1_PATTERNS_ORDERED = [
    "{sample}_1.fastq.gz",
    "{sample}_1.fq.gz",
    "{sample}_R1.fastq.gz",
    "{sample}_R1.fq.gz",
    "{sample}.R1.fastq.gz",
    "{sample}.R1.fq.gz",
    "{sample}.1.fastq.gz",
    "{sample}.1.fq.gz",
    # glob fallbacks
    "{sample}*_R1*.fastq.gz",
    "{sample}*_R1*.fq.gz",
    "{sample}*_1.fastq.gz",
    "{sample}*_1.fq.gz",
]

R2_PATTERNS_ORDERED = [
    "{sample}_2.fastq.gz",
    "{sample}_2.fq.gz",
    "{sample}_R2.fastq.gz",
    "{sample}_R2.fq.gz",
    "{sample}.R2.fastq.gz",
    "{sample}.R2.fq.gz",
    "{sample}.2.fastq.gz",
    "{sample}.2.fq.gz",
    # glob fallbacks
    "{sample}*_R2*.fastq.gz",
    "{sample}*_R2*.fq.gz",
    "{sample}*_2.fastq.gz",
    "{sample}*_2.fq.gz",
]


def _unique_sorted(paths: list[str]) -> list[str]:
    return sorted(list(dict.fromkeys(paths)))


def _resolve_host_path(host_path: str) -> str:
    """
    Translate a user-provided host path to the path accessible inside Docker.
    The docker-compose mounts ${HOME}:/host_home (read-only).
    So /home/user/... → /host_home/... inside the container.
    Falls back to the path as-is if it already exists.
    """
    if os.path.exists(host_path):
        return host_path
    # Try /host_home translation
    import re as _re
    translated = _re.sub(r"^/home/[^/]+", "/host_home", host_path)
    if os.path.exists(translated):
        return translated
    # Try direct /host_home prefix
    if not host_path.startswith("/host_home"):
        candidate = "/host_home" + ("/" if not host_path.startswith("/") else "") + host_path.lstrip("/home").lstrip("/")
        # Just return translated as best effort
        return translated
    return host_path


def detect_fastqs_for_sample(
    fastq_dir: str,
    sample_id: str,
    layout: str,
    r1_hint: Optional[str] = None,
    r2_hint: Optional[str] = None,
) -> tuple[list[str], list[str], list[str]]:
    """
    Detect FASTQ files for a sample in fastq_dir.

    Priority:
    1. Use r1_hint / r2_hint filenames if provided and they exist.
    2. Fall back to pattern matching using sample_id.

    Returns: (r1_files, r2_files, messages)
    """
    msgs: list[str] = []
    r1_hits: list[str] = []
    r2_hits: list[str] = []

    # --- R1 ---
    if r1_hint and r1_hint.strip():
        candidate = os.path.join(fastq_dir, r1_hint.strip())
        if os.path.isfile(candidate):
            r1_hits = [candidate]
        else:
            msgs.append(f"WARNING: R1 file '{r1_hint}' not found in {fastq_dir}. Trying pattern detection.")

    if not r1_hits:
        for pat in R1_PATTERNS_ORDERED:
            pat_str = pat.format(sample=sample_id)
            full = os.path.join(fastq_dir, pat_str)
            if "*" in pat_str or "?" in pat_str:
                matches = glob.glob(full)
                if matches:
                    r1_hits.extend(matches)
            else:
                if os.path.isfile(full):
                    r1_hits.append(full)
        r1_hits = _unique_sorted(r1_hits)

    if not r1_hits:
        msgs.append(f"ERROR: No R1 FASTQ found for sample '{sample_id}' in {fastq_dir}.")
    else:
        msgs.append(f"INFO: Found {len(r1_hits)} R1 file(s) for sample '{sample_id}'.")

    # --- R2 (only for PE) ---
    if layout == "pe":
        if r2_hint and r2_hint.strip():
            candidate = os.path.join(fastq_dir, r2_hint.strip())
            if os.path.isfile(candidate):
                r2_hits = [candidate]
            else:
                msgs.append(f"WARNING: R2 file '{r2_hint}' not found in {fastq_dir}. Trying pattern detection.")

        if not r2_hits:
            for pat in R2_PATTERNS_ORDERED:
                pat_str = pat.format(sample=sample_id)
                full = os.path.join(fastq_dir, pat_str)
                if "*" in pat_str or "?" in pat_str:
                    matches = glob.glob(full)
                    if matches:
                        r2_hits.extend(matches)
                else:
                    if os.path.isfile(full):
                        r2_hits.append(full)
            r2_hits = _unique_sorted(r2_hits)

        if not r2_hits:
            msgs.append(f"ERROR: Layout=PE but no R2 FASTQ found for sample '{sample_id}'.")
        else:
            msgs.append(f"INFO: Found {len(r2_hits)} R2 file(s) for sample '{sample_id}'.")

    return r1_hits, r2_hits, msgs


# ---------------------------------------------------------------------------
# Mode 1 — Legacy parse (column mapping)
# ---------------------------------------------------------------------------
_COLUMN_ALIASES: dict[str, str] = {
    "assay": "-a", "assay_type": "-a", "assaytype": "-a", "type": "-a",
    "r1": "-1", "read1": "-1", "fastq_r1": "-1", "fastq1": "-1",
    "r1_path": "-1", "r1_paths": "-1", "read_1": "-1", "reads_1": "-1",
    "r2": "-2", "read2": "-2", "fastq_r2": "-2", "fastq2": "-2",
    "r2_path": "-2", "r2_paths": "-2", "read_2": "-2", "reads_2": "-2",
    "sample": "-n", "sample_name": "-n", "samplename": "-n", "name": "-n", "sample_id": "-n",
    "species": "-s", "genome": "-s", "assembly": "-s", "reference": "-s",
    "ref": "-s", "index": "-s", "bowtie2_index": "-s",
    "genome_size": "-g", "genomesize": "-g", "effective_genome_size": "-g", "gsize": "-g",
    "peak_mode": "-p", "peakmode": "-p", "peaks": "-p", "peak_type": "-p",
    "target": "-c", "tf": "-c", "factor": "-c", "histone": "-c", "antibody": "-c",
    "blacklist": "-b", "blacklist_bed": "-b",
    "threads": "-t", "cpus": "-t", "cores": "-t",
    "memory": "-m", "memory_gb": "-m", "mem": "-m", "ram": "-m",
}

FLAG_LABELS: dict[str, str] = {
    "-a": "Assay Type", "-1": "R1 FASTQ", "-2": "R2 FASTQ",
    "-n": "Sample Name", "-s": "Species", "-g": "Genome Size",
    "-p": "Peak Mode", "-c": "Target ID", "-b": "Blacklist",
    "-t": "Threads", "-m": "Memory (GB)",
}


def detect_delimiter(text: str) -> str:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters="\t,")
        return dialect.delimiter
    except csv.Error:
        pass
    lines = sample.strip().splitlines()[:5]
    tabs = sum(line.count("\t") for line in lines)
    commas = sum(line.count(",") for line in lines)
    return "\t" if tabs >= commas else ","


def map_columns(columns: list[str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for col in columns:
        normalized = re.sub(r"[\s\-]+", "_", col.strip().lower())
        if normalized in _COLUMN_ALIASES:
            mapping[col] = _COLUMN_ALIASES[normalized]
    return mapping


def parse_table(text: str) -> dict[str, Any]:
    if not text.strip():
        raise ValueError("Empty input")
    delimiter = detect_delimiter(text)
    df = pd.read_csv(io.StringIO(text), sep=delimiter, dtype=str, keep_default_na=False)
    df.columns = [c.strip() for c in df.columns]
    df = df.apply(lambda s: s.str.strip() if s.dtype == "object" else s)
    columns = list(df.columns)
    mapping = map_columns(columns)
    return {
        "delimiter": delimiter,
        "columns": columns,
        "rows": df.to_dict(orient="records"),
        "column_mapping": mapping,
    }


def parse_uploaded_file(file_bytes: bytes, filename: str) -> dict[str, Any]:
    text = file_bytes.decode("utf-8", errors="replace")
    return parse_table(text)


# ---------------------------------------------------------------------------
# Mode 2 — Smart enrichment (/api/parse/v2)
# ---------------------------------------------------------------------------
_MINIMAL_COL_MAP: dict[str, str] = {
    # sample id
    "sample_id": "sample_id", "sampleid": "sample_id", "sample_name": "sample_id",
    "samplename": "sample_id", "sample": "sample_id", "name": "sample_id",
    # species
    "species": "species", "scientific_name": "species", "scientificname": "species",
    "organism": "species",
    # assay
    "assay": "assay_type", "assay_type": "assay_type", "assaytype": "assay_type",
    "type": "assay_type",
    # reads 1
    "reads_1": "reads_1", "read_1": "reads_1", "r1": "reads_1", "r1_file": "reads_1",
    "fastq_r1": "reads_1", "fastq1": "reads_1", "read1": "reads_1",
    # reads 2
    "reads_2": "reads_2", "read_2": "reads_2", "r2": "reads_2", "r2_file": "reads_2",
    "fastq_r2": "reads_2", "fastq2": "reads_2", "read2": "reads_2",
    # target
    "target": "target", "tf": "target", "factor": "target", "histone": "target",
    "antibody": "target", "mark": "target",
}


def _normalize_col(col: str) -> str:
    return re.sub(r"[\s\-]+", "_", col.strip().lower())


def canonicalize_assay(raw: str) -> Optional[str]:
    key = raw.strip().lower()
    return ASSAY_SYNONYMS.get(key)


def enrich_samples(
    fastq_dir: str,
    table_text: str,
    db: Session,
) -> dict[str, Any]:
    """
    Parse the user's minimal table, enrich each row with:
    - Resolved Reference (from DB via species/genome_build lookup)
    - FASTQ file detection (from fastq_dir on the server filesystem)
    - Pipeline defaults and validation warnings

    Returns an EnrichResponse-compatible dict.
    """
    from .database import Reference, SPECIES_TO_BUILD, EFFECTIVE_SIZES

    # Translate fastq_dir to container-accessible path
    resolved_dir = _resolve_host_path(fastq_dir)

    global_warnings: list[str] = []

    if not os.path.isdir(resolved_dir):
        global_warnings.append(
            f"FASTQ directory not found on server: '{fastq_dir}' "
            f"(tried '{resolved_dir}'). File detection may fail."
        )

    # --- Parse minimal table ---
    delimiter = detect_delimiter(table_text)
    df = pd.read_csv(io.StringIO(table_text), sep=delimiter, dtype=str, keep_default_na=False)
    df.columns = [c.strip() for c in df.columns]
    df = df.apply(lambda s: s.str.strip() if s.dtype == "object" else s)

    # Map columns to canonical names
    col_map: dict[str, str] = {}
    for col in df.columns:
        norm = _normalize_col(col)
        if norm in _MINIMAL_COL_MAP:
            col_map[col] = _MINIMAL_COL_MAP[norm]

    enriched_rows: list[dict] = []

    for _, row in df.iterrows():
        # Helper to get value by canonical field name
        def get(field: str, default: str = "") -> str:
            for orig, mapped in col_map.items():
                if mapped == field:
                    return str(row.get(orig, default)).strip()
            return default

        warnings: list[str] = []
        errors: list[str] = []

        sample_id    = get("sample_id")
        species_raw  = get("species")
        assay_raw    = get("assay_type")
        reads_1_raw  = get("reads_1")
        reads_2_raw  = get("reads_2")
        target_raw   = get("target")

        if not sample_id:
            global_warnings.append("Skipping row with empty sample_id.")
            continue

        # Canonicalize assay
        assay = canonicalize_assay(assay_raw)
        if assay is None:
            errors.append(
                f"Unknown assay '{assay_raw}'. Allowed: {sorted(ALLOWED_ASSAYS)}. "
                "Defaulting to 'atac'."
            )
            assay = "atac"

        # Determine layout from reads_2 column
        has_r2_hint = bool(reads_2_raw and reads_2_raw not in ("", "nan", "None"))
        if has_r2_hint:
            layout = "pe"
        elif assay in PE_REQUIRED_ASSAYS:
            layout = "pe"
            warnings.append(
                f"Assay '{assay}' typically requires paired-end reads. "
                "R2 column is empty; R2 pattern detection will be attempted."
            )
        else:
            layout = "se"

        # Validate target
        if assay not in TARGET_OPTIONAL_ASSAYS and not target_raw:
            warnings.append(f"'target' is empty for non-ATAC assay '{assay}'. "
                            "Provide a TF/histone mark name if applicable.")

        # Peak mode default
        peak_mode = "narrow" if assay in ("chip", "cutrun", "cuttag") else "narrow"
        if assay == "atac":
            peak_mode = "narrow"  # MACS3 for ATAC uses narrow mode

        # --- Resolve Reference from DB ---
        ref_record = None
        gb = None

        # Try: genome_build exact match (if species_raw looks like a build code)
        ref_record = db.query(Reference).filter(
            Reference.genome_build == species_raw
        ).first()

        if not ref_record:
            # Try: SPECIES_TO_BUILD lookup
            gb = SPECIES_TO_BUILD.get(species_raw) or SPECIES_TO_BUILD.get(species_raw.lower())
            if gb:
                ref_record = db.query(Reference).filter(
                    Reference.genome_build == gb
                ).first()

        if not ref_record:
            # Try: scientific_name match
            ref_record = db.query(Reference).filter(
                Reference.scientific_name == species_raw
            ).first()

        if ref_record:
            gb = ref_record.genome_build
            if ref_record.index_status != "ready":
                warnings.append(
                    f"Reference '{gb}' exists in DB but index is "
                    f"'{ref_record.index_status}'. Build the index in Reference Manager before submitting."
                )
            blacklist = ref_record.blacklist_path
            use_bl = bool(blacklist)
        else:
            errors.append(
                f"No Reference found for species '{species_raw}'. "
                "Add it in the Reference Manager."
            )
            blacklist = None
            use_bl = False

        # --- Detect FASTQ files ---
        r1_paths_list: list[str] = []
        r2_paths_list: list[str] = []

        if os.path.isdir(resolved_dir):
            r1_list, r2_list, fq_msgs = detect_fastqs_for_sample(
                resolved_dir,
                sample_id,
                layout,
                r1_hint=reads_1_raw if reads_1_raw else None,
                r2_hint=reads_2_raw if has_r2_hint else None,
            )
            r1_paths_list = r1_list
            r2_paths_list = r2_list
            for msg in fq_msgs:
                if msg.startswith("ERROR"):
                    errors.append(msg)
                elif msg.startswith("WARNING"):
                    warnings.append(msg)

        r1_paths_str = ",".join(r1_paths_list) if r1_paths_list else ""
        r2_paths_str = ",".join(r2_paths_list) if r2_paths_list else None
        r1_fnames = ",".join(os.path.basename(p) for p in r1_paths_list)
        r2_fnames = ",".join(os.path.basename(p) for p in r2_paths_list) if r2_paths_list else None

        enriched_rows.append({
            "sample_id":   sample_id,
            "species_input": species_raw,
            "assay_type":  assay,
            "reads_1_input": reads_1_raw,
            "reads_2_input": reads_2_raw if has_r2_hint else None,
            "target": target_raw if target_raw else None,

            "reference_id":  ref_record.id if ref_record else None,
            "genome_build":  gb or (ref_record.genome_build if ref_record else None),
            "display_name":  ref_record.display_name if ref_record else None,
            "index_path":    ref_record.index_path if ref_record else None,
            "effective_genome_size": (
                ref_record.effective_genome_size if ref_record
                else EFFECTIVE_SIZES.get(gb or "")
            ),
            "blacklist_path": blacklist,
            "index_status":  ref_record.index_status if ref_record else "missing",
            "use_blacklist": use_bl,

            "reads_layout": layout,
            "r1_paths":  r1_paths_str or None,
            "r2_paths":  r2_paths_str or None,
            "r1_filenames": r1_fnames or None,
            "r2_filenames": r2_fnames or None,
            "fastq_dir":  fastq_dir,  # store original host path

            "peak_mode": peak_mode,
            "threads": 8,
            "memory_gb": None,
            "keep_tmp": False,

            "warnings": warnings,
            "errors":   errors,
        })

    return {
        "rows": enriched_rows,
        "global_warnings": global_warnings,
    }
