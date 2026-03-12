"""
Streamlit frontend for Epi-Flow UI — v2 (modular redesign).

Pages:
  🏠 Dashboard        — system metrics
  🚀 Run New Pipeline — 3-step wizard (FASTQ dir → minimal table → parse → submit)
  ⚙️ Job Queue        — active jobs only (Queued / Running)
  🧬 Sample Manager   — completed samples, grouped by assay & project
  📁 File Browser     — /data/output explorer
  📚 Reference Manager— genome index management
"""

from __future__ import annotations

import json
import time
from datetime import datetime

import pandas as pd
import requests
import streamlit as st

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
API_BASE = "http://localhost:8000"

STEP_LABELS = [
    "Pre-QC & Merging",
    "Adapter Trimming",
    "Alignment",
    "Duplicate Marking",
    "Library Complexity",
    "Filtering & QC",
    "Peak Calling",
    "Signal Tracks",
]

STATUS_COLORS = {
    "Queued":    "#f59e0b",
    "Running":   "#3b82f6",
    "Completed": "#10b981",
    "Failed":    "#ef4444",
    "Paused":    "#6b7280",
}
STATUS_ICONS = {
    "Queued": "⏳", "Running": "▶️", "Completed": "✅",
    "Failed": "❌", "Paused": "⏸️",
}
INDEX_STATUS_BADGE = {
    "ready":    ("🟢", "#10b981", "Ready"),
    "building": ("🔨", "#f59e0b", "Building"),
    "failed":   ("🔴", "#ef4444", "Failed"),
    "missing":  ("⬜", "#6b7280", "Missing"),
}
ASSAY_ICONS = {
    "atac": "🧬", "cutrun": "✂️", "cuttag": "🏷️", "chip": "🔬",
}
SAMPLE_STATUS_COLORS = {
    "registered": "#6b7280",
    "queued":     "#f59e0b",
    "running":    "#3b82f6",
    "completed":  "#10b981",
    "failed":     "#ef4444",
}

# ---------------------------------------------------------------------------
# Page config & global CSS
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="Epi-Flow UI",
    page_icon="🧬",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&display=swap');

html, body, [class*="css"] { font-family: 'Inter', sans-serif; }

.page-header {
    background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
    padding: 1.4rem 2rem; border-radius: 12px;
    margin-bottom: 1.5rem; color: white;
}
.page-header h1 { margin: 0; font-weight: 700; font-size: 1.7rem; letter-spacing: -0.02em; }
.page-header p  { margin: 0.2rem 0 0; opacity: 0.85; font-size: 0.92rem; }

.card {
    background: rgba(255,255,255,0.04);
    border: 1px solid rgba(255,255,255,0.09);
    border-radius: 10px; padding: 1.1rem;
    margin-bottom: 0.7rem;
    transition: transform 0.13s, box-shadow 0.13s;
}
.card:hover { transform: translateY(-2px); box-shadow: 0 4px 18px rgba(0,0,0,0.28); }

.badge {
    display: inline-block; padding: 0.2rem 0.6rem;
    border-radius: 20px; font-size: 0.78rem; font-weight: 600;
    letter-spacing: 0.03em;
}

.metric-card {
    background: linear-gradient(135deg,rgba(102,126,234,.13),rgba(118,75,162,.13));
    border: 1px solid rgba(102,126,234,.28);
    border-radius: 10px; padding: 1rem; text-align: center;
}
.metric-card .v { font-size: 2rem; font-weight: 700;
    background: linear-gradient(135deg,#667eea,#764ba2);
    -webkit-background-clip: text; -webkit-text-fill-color: transparent; }
.metric-card .l { font-size: 0.82rem; opacity: 0.68; margin-top: 0.2rem; }

.log-viewer {
    background: #0d1117; color: #c9d1d9;
    font-family: 'JetBrains Mono','Fira Code',monospace;
    font-size: 0.81rem; line-height: 1.5;
    padding: 1rem; border-radius: 8px;
    max-height: 460px; overflow-y: auto;
    border: 1px solid #30363d;
}
.step-done   { color: #10b981; }
.step-active { color: #3b82f6; font-weight: 600; }
.step-pending{ color: #4b5563; }

.warn-box {
    background: rgba(245,158,11,.12); border-left: 3px solid #f59e0b;
    padding: 0.5rem 0.8rem; border-radius: 4px; font-size: 0.85rem;
    margin-bottom: 0.4rem;
}
.err-box {
    background: rgba(239,68,68,.12); border-left: 3px solid #ef4444;
    padding: 0.5rem 0.8rem; border-radius: 4px; font-size: 0.85rem;
    margin-bottom: 0.4rem;
}
section[data-testid="stSidebar"] {
    background: linear-gradient(180deg,#1a1a2e 0%,#16213e 100%);
}
</style>
""", unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# API helpers
# ---------------------------------------------------------------------------
def api_get(path: str, params: dict | None = None):
    try:
        r = requests.get(f"{API_BASE}{path}", params=params, timeout=10)
        r.raise_for_status()
        return r.json()
    except requests.RequestException as e:
        st.error(f"API error ({path}): {e}")
        return None


def api_post(path: str, data: dict | None = None, files=None):
    try:
        if files:
            r = requests.post(f"{API_BASE}{path}", files=files, timeout=60)
        else:
            r = requests.post(f"{API_BASE}{path}", json=data, timeout=60)
        r.raise_for_status()
        return r.json()
    except requests.RequestException as e:
        st.error(f"API error ({path}): {e}")
        return None


def api_delete(path: str):
    try:
        r = requests.delete(f"{API_BASE}{path}", timeout=10)
        r.raise_for_status()
        return r.json()
    except requests.RequestException as e:
        st.error(f"API error ({path}): {e}")
        return None


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------
def status_badge(status: str) -> str:
    c = STATUS_COLORS.get(status, "#888")
    i = STATUS_ICONS.get(status, "")
    return (f'<span class="badge" style="background:{c}22;color:{c};'
            f'border:1px solid {c}55">{i} {status}</span>')


def index_badge(idx_status: str) -> str:
    icon, color, label = INDEX_STATUS_BADGE.get(idx_status, ("❓", "#888", idx_status))
    return (f'<span class="badge" style="background:{color}22;color:{color};'
            f'border:1px solid {color}55">{icon} {label}</span>')


def render_steps(current: int, total: int = 8) -> str:
    html = ""
    for i in range(total):
        lbl = STEP_LABELS[i] if i < len(STEP_LABELS) else f"Step {i+1}"
        if i + 1 < current:
            html += f'<div class="step-done">✅ {lbl}</div>'
        elif i + 1 == current:
            html += f'<div class="step-active">▶️ {lbl}</div>'
        else:
            html += f'<div class="step-pending">○ {lbl}</div>'
    return html


# ---------------------------------------------------------------------------
# Sidebar navigation
# ---------------------------------------------------------------------------
with st.sidebar:
    st.markdown("## 🧬 Epi-Flow")
    st.caption("Chromatin Analysis Controller")
    st.divider()
    page = st.radio(
        "Navigation",
        ["🏠 Dashboard",
         "🚀 Run New Pipeline",
         "⚙️ Job Queue",
         "🧬 Sample Manager",
         "📁 File Browser",
         "📚 Reference Manager"],
        label_visibility="collapsed",
    )
    st.divider()
    st.caption("v0.2.0 · FastAPI + Streamlit")


# ═══════════════════════════════════════════════════════════════════════════
# PAGE: Dashboard
# ═══════════════════════════════════════════════════════════════════════════
if page == "🏠 Dashboard":
    st.markdown("""
    <div class="page-header">
        <h1>🏠 Epi-Flow Dashboard</h1>
        <p>System overview — chromatin analysis pipeline controller</p>
    </div>
    """, unsafe_allow_html=True)

    jobs = api_get("/api/jobs", {"limit": 500}) or []
    samples = api_get("/api/samples", {"limit": 500}) or []
    refs  = api_get("/api/references") or []

    running   = sum(1 for j in jobs if j["status"] == "Running")
    queued    = sum(1 for j in jobs if j["status"] == "Queued")
    completed = sum(1 for s in samples if s["sample_status"] == "completed")
    failed    = sum(1 for j in jobs if j["status"] == "Failed")
    ready_refs = sum(1 for r in refs if r["index_status"] == "ready")

    c1, c2, c3, c4, c5 = st.columns(5)
    for col, val, label, emoji in [
        (c1, running,   "Running Jobs",      "▶️"),
        (c2, queued,    "Queued Jobs",        "⏳"),
        (c3, completed, "Completed Samples",  "✅"),
        (c4, failed,    "Failed Jobs",        "❌"),
        (c5, ready_refs,"Ready References",   "📚"),
    ]:
        with col:
            st.markdown(f"""
            <div class="metric-card">
                <div class="v">{emoji} {val}</div>
                <div class="l">{label}</div>
            </div>
            """, unsafe_allow_html=True)

    st.markdown("<br>", unsafe_allow_html=True)

    col_left, col_right = st.columns(2)

    with col_left:
        st.subheader("🔄 Active Jobs")
        active = [j for j in jobs if j["status"] in ("Running", "Queued")]
        if not active:
            st.info("No active jobs. Use **Run New Pipeline** to get started!")
        else:
            for job in active[:10]:
                step = job.get("current_step", 0)
                total = job.get("total_steps", 8)
                st.markdown(f"""
                <div class="card">
                    <div style="display:flex;justify-content:space-between;align-items:center">
                        <div>
                            <strong>Job #{job['id']}</strong>
                            <span style="opacity:.6;margin-left:.5rem">
                                {(job.get('assay_type') or '').upper()} ·
                                {job.get('sample_name','?')}
                            </span>
                        </div>
                        {status_badge(job['status'])}
                    </div>
                </div>
                """, unsafe_allow_html=True)
                if job["status"] in ("Running","Queued"):
                    lbl = f"Step {step}/{total}: {STEP_LABELS[min(step,7)] if step > 0 else 'Waiting...'}"
                    st.progress(step / total if total > 0 else 0, text=lbl)

            if running > 0 or queued > 0:
                if st.toggle("Auto-refresh (5s)", value=True, key="dash_auto"):
                    time.sleep(5)
                    st.rerun()

    with col_right:
        st.subheader("📊 Reference Status")
        if refs:
            for r in refs:
                icon, color, label = INDEX_STATUS_BADGE.get(
                    r["index_status"], ("❓","#888", r["index_status"])
                )
                st.markdown(f"""
                <div class="card" style="padding:.7rem 1rem">
                    <div style="display:flex;justify-content:space-between;align-items:center">
                        <div>
                            <strong>{r.get('display_name') or r['genome_build']}</strong>
                            <span style="opacity:.5;font-size:.8rem;margin-left:.4rem">
                                {r.get('scientific_name','') or ''}
                            </span>
                        </div>
                        {index_badge(r['index_status'])}
                    </div>
                </div>
                """, unsafe_allow_html=True)
        else:
            st.info("No references found.")


# ═══════════════════════════════════════════════════════════════════════════
# PAGE: Run New Pipeline — 3-step wizard
# ═══════════════════════════════════════════════════════════════════════════
elif page == "🚀 Run New Pipeline":
    st.markdown("""
    <div class="page-header">
        <h1>🚀 Run New Pipeline</h1>
        <p>Submit samples for chromatin profiling — minimal input, smart enrichment</p>
    </div>
    """, unsafe_allow_html=True)

    # ── Step 1: Basic info ──────────────────────────────────────────────
    with st.expander("**Step 1 — Provide FASTQ folder & project info**",
                     expanded=st.session_state.get("step1_open", True)):
        st.markdown("""
        Enter the **path on the server** where your raw FASTQ files are stored.
        If using Docker, this is the host path that maps through the `/host_home` mount.

        > **Example:** `/home/zhang40q/Scratch/run2024/fastqs/`
        """)
        col_fq, col_proj = st.columns([3, 2])
        with col_fq:
            fastq_dir = st.text_input(
                "FASTQ Directory (host path)",
                value=st.session_state.get("fastq_dir", ""),
                placeholder="/home/zhang40q/Scratch/run2024/fastqs/",
                key="fastq_dir_input",
            )
        with col_proj:
            project_name = st.text_input(
                "Project Name (optional)",
                value=st.session_state.get("project_name", ""),
                placeholder="My ATAC-seq Project",
                key="project_name_input",
            )

    st.divider()

    # ── Step 2: Sample table ────────────────────────────────────────────
    with st.expander("**Step 2 — Paste or upload a minimal sample table**",
                     expanded=True):
        with st.expander("📋 Required columns & format guide", expanded=False):
            st.markdown("""
| Column | Required | Description |
|--------|----------|-------------|
| `sample_id` | ✅ | Unique sample name (system-wide) |
| `species` | ✅ | Scientific name (e.g. *Homo sapiens*) or genome build (e.g. `hg38`) |
| `assay_type` | ✅ | `atac`, `chip`, `cutrun`, `cuttag` (synonyms accepted) |
| `reads_1` | ✅ | R1 filename (e.g. `Sample1_R1.fastq.gz`) |
| `reads_2` | ⚠️ | R2 filename (PE only; leave blank for SE or when auto-detecting) |
| `target` | ⚠️ | TF/histone mark (required for ChIP/CUT&RUN/CUT&TAG; skip for ATAC) |

**Tip:** Delimiter is auto-detected (CSV or TSV). Copy from Excel is fine.
            """)

        tab_paste, tab_upload = st.tabs(["📝 Paste Data", "📁 Upload File"])

        TEMPLATE = (
            "sample_id\tspecies\tassay_type\treads_1\treads_2\ttarget\n"
            "MySampleA\tHomo sapiens\tatac\tMySampleA_R1.fastq.gz\tMySampleA_R2.fastq.gz\t\n"
            "MySampleB\tMus musculus\tchip\tMySampleB_R1.fastq.gz\tMySampleB_R2.fastq.gz\tH3K27ac"
        )

        with tab_paste:
            table_text = st.text_area(
                "Paste sample table (CSV or TSV)",
                value="",
                height=180,
                placeholder=TEMPLATE,
                key="paste_table",
            )

        with tab_upload:
            uploaded = st.file_uploader(
                "Upload .csv / .tsv file",
                type=["csv", "tsv", "txt"],
                key="sample_file_upload",
            )
            if uploaded:
                table_text = uploaded.getvalue().decode("utf-8", errors="replace")
                st.success(f"Loaded: {uploaded.name} ({len(table_text.splitlines())-1} data rows)")

    # ── Parse button ───────────────────────────────────────────────────
    st.markdown("<br>", unsafe_allow_html=True)
    col_parse, col_clear = st.columns([1, 4])
    with col_parse:
        parse_clicked = st.button("🔍 Parse & Enrich", type="primary",
                                   key="parse_v2_btn",
                                   use_container_width=True)
    with col_clear:
        if st.button("🗑️ Clear", key="clear_btn"):
            for k in ("enriched", "validated"):
                st.session_state.pop(k, None)
            st.rerun()

    if parse_clicked:
        fq = st.session_state.get("fastq_dir_input", "").strip()
        txt = table_text.strip() if "table_text" in dir() else ""
        if not txt:
            st.warning("Please paste or upload a sample table first.")
        else:
            with st.spinner("Parsing & enriching sample table…"):
                result = api_post(
                    "/api/parse/v2",
                    {"fastq_dir": fq or "/", "table_text": txt,
                     "project_name": st.session_state.get("project_name_input", "")},
                )
            if result:
                st.session_state["enriched"] = result
                st.success(
                    f"✅ Parsed {len(result['rows'])} sample(s). "
                    "Review and adjust parameters below, then click **Submit**."
                )
            else:
                st.error("Parse failed. Check the table format and try again.")

    # ── Step 3: Enriched preview ────────────────────────────────────────
    enriched = st.session_state.get("enriched")
    if enriched:
        st.divider()
        st.subheader("📊 Step 3 — Review Enriched Parameters")

        gw = enriched.get("global_warnings", [])
        if gw:
            for w in gw:
                st.markdown(f'<div class="warn-box">⚠️ {w}</div>', unsafe_allow_html=True)

        rows = enriched.get("rows", [])
        # Build the editable preview table
        preview_data = []
        for r in rows:
            errs   = r.get("errors", [])
            warns  = r.get("warnings", [])
            flag   = "❌" if errs else ("⚠️" if warns else "✅")
            preview_data.append({
                "_Status":       flag,
                "Sample ID":     r["sample_id"],
                "Species":       r.get("display_name") or r.get("genome_build") or r["species_input"],
                "Assay":         r["assay_type"].upper(),
                "Layout":        (r.get("reads_layout") or "?").upper(),
                "Target":        r.get("target") or "—",
                "Ref Status":    r.get("index_status") or "missing",
                "Genome Build":  r.get("genome_build") or "⚠️ not found",
                "Index Path":    r.get("index_path") or "—",
                "Genome Size":   r.get("effective_genome_size") or "—",
                "Blacklist":     "Yes" if r.get("blacklist_path") else "None",
                "Use Blacklist": r.get("use_blacklist", False),
                "R1 detected":  len(r["r1_paths"].split(",")) if r.get("r1_paths") else 0,
                "R2 detected":  len(r["r2_paths"].split(",")) if r.get("r2_paths") else 0,
                "Peak Mode":     r.get("peak_mode", "narrow"),
                "Threads":       r.get("threads", 8),
                "Keep Tmp":      r.get("keep_tmp", False),
            })

        # Editable data editor
        if preview_data:
            edited = st.data_editor(
                pd.DataFrame(preview_data),
                column_config={
                    "_Status":      st.column_config.TextColumn("✔", width="small"),
                    "Use Blacklist": st.column_config.CheckboxColumn("Blacklist?", width="small"),
                    "Peak Mode":    st.column_config.SelectboxColumn(
                        "Peak Mode", options=["narrow","broad"], width="small"
                    ),
                    "Threads":     st.column_config.NumberColumn("Threads", min_value=1, max_value=128, width="small"),
                    "Keep Tmp":    st.column_config.CheckboxColumn("Keep Tmp", width="small"),
                    "Ref Status":  st.column_config.TextColumn("Index", width="small"),
                    "Index Path":  st.column_config.TextColumn("Index Path", width="large"),
                },
                disabled=["_Status","Sample ID","Species","Assay","Layout","Target",
                           "Ref Status","Genome Build","Index Path","Genome Size",
                           "Blacklist","R1 detected","R2 detected"],
                hide_index=True,
                use_container_width=True,
                key="enriched_editor",
            )
        else:
            st.warning("No valid rows found after parsing.")
            edited = None

        # Per-sample warnings/errors
        any_errors = False
        for i, r in enumerate(rows):
            errs  = r.get("errors", [])
            warns = r.get("warnings", [])
            if errs or warns:
                with st.expander(
                    f"{'❌' if errs else '⚠️'} {r['sample_id']} — messages",
                    expanded=bool(errs),
                ):
                    for e in errs:
                        st.markdown(f'<div class="err-box">❌ {e}</div>',
                                    unsafe_allow_html=True)
                        any_errors = True
                    for w in warns:
                        st.markdown(f'<div class="warn-box">⚠️ {w}</div>',
                                    unsafe_allow_html=True)

        st.divider()
        col_sub, col_info = st.columns([1, 3])
        with col_sub:
            submit_disabled = any_errors
            if st.button(
                "🚀 Submit to Queue",
                type="primary",
                disabled=submit_disabled,
                key="submit_final_btn",
                use_container_width=True,
            ):
                # Build submit payload from enriched rows + editor overrides
                samples_payload = []
                for i, r in enumerate(rows):
                    if r.get("errors"):  # skip samples with fatal errors
                        continue
                    row_edit = edited.iloc[i] if edited is not None else {}
                    use_bl   = bool(row_edit.get("Use Blacklist", r.get("use_blacklist", False)))
                    peak_m   = str(row_edit.get("Peak Mode",  r.get("peak_mode", "narrow")))
                    threads  = int(row_edit.get("Threads",    r.get("threads", 8)))
                    keep_tmp = bool(row_edit.get("Keep Tmp",  r.get("keep_tmp", False)))

                    samples_payload.append({
                        "name":         r["sample_id"],
                        "assay_type":   r["assay_type"],
                        "reference_id": r.get("reference_id"),
                        "species_input": r["species_input"],
                        "reads_layout": r.get("reads_layout", "pe"),
                        "fastq_dir":    r.get("fastq_dir"),
                        "r1_filenames": r.get("r1_filenames"),
                        "r2_filenames": r.get("r2_filenames"),
                        "r1_paths":     r.get("r1_paths") or "",
                        "r2_paths":     r.get("r2_paths"),
                        "target":       r.get("target"),
                        "peak_mode":    peak_m,
                        "threads":      threads,
                        "keep_tmp":     keep_tmp,
                        "use_blacklist": use_bl,
                        "project":      st.session_state.get("project_name_input", ""),
                    })

                if not samples_payload:
                    st.error("No valid samples to submit (all had errors).")
                else:
                    payload = {
                        "project_name": st.session_state.get("project_name_input") or "",
                        "samples": samples_payload,
                    }
                    with st.spinner("Submitting jobs…"):
                        result = api_post("/api/submit", payload)
                    if result:
                        st.success(result.get("message", "Jobs submitted!"))
                        st.session_state.pop("enriched", None)
                        time.sleep(1.5)
                        st.rerun()

        with col_info:
            if any_errors:
                st.warning("⚠️ Fix the errors above before submitting. "
                           "Samples with ❌ errors will be skipped.")


# ═══════════════════════════════════════════════════════════════════════════
# PAGE: Job Queue (active only)
# ═══════════════════════════════════════════════════════════════════════════
elif page == "⚙️ Job Queue":
    st.markdown("""
    <div class="page-header">
        <h1>⚙️ Job Queue</h1>
        <p>Active pipeline runs — queued and running jobs only</p>
    </div>
    """, unsafe_allow_html=True)

    jobs = api_get("/api/jobs", {"active_only": True, "limit": 100}) or []

    col_stat, col_auto = st.columns([3, 1])
    with col_stat:
        running = sum(1 for j in jobs if j["status"] == "Running")
        queued  = sum(1 for j in jobs if j["status"] == "Queued")
        st.markdown(
            f"**{len(jobs)} active** — {running} running · {queued} queued",
            unsafe_allow_html=True,
        )
    with col_auto:
        auto = st.toggle("Auto-refresh (5s)", value=bool(jobs), key="queue_auto")

    st.divider()

    if not jobs:
        st.info("No active jobs. Submit new jobs via **Run New Pipeline**.")
    else:
        for job in jobs:
            step    = job.get("current_step", 0)
            total   = job.get("total_steps", 8)
            status  = job["status"]
            sample  = job.get("sample_name", "—")
            assay   = (job.get("assay_type") or "").upper()
            target  = job.get("target") or ""
            project = job.get("project") or ""
            genome  = job.get("genome_build") or ""

            target_str  = f" | {target}"  if target  else ""
            project_str = f" | {project}" if project else ""

            col_main, col_act = st.columns([5, 1])
            with col_main:
                st.markdown(f"""
                <div class="card">
                    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:.4rem">
                        <div>
                            <strong style="font-size:1.05rem">
                                Job #{job['id']} — {sample}
                            </strong>
                            <span style="opacity:.55;font-size:.82rem;margin-left:.5rem">
                                {assay} · {genome}{target_str}{project_str}
                            </span>
                        </div>
                        {status_badge(status)}
                    </div>
                    <div style="font-size:.8rem;opacity:.55">
                        Batch #{job.get('batch_id','?')} ·
                        Started: {job.get('started_at','—') or '—'}
                    </div>
                </div>
                """, unsafe_allow_html=True)
                if status in ("Running", "Queued"):
                    progress_lbl = (
                        f"Step {step}/{total}: "
                        f"{STEP_LABELS[min(step,7)] if step > 0 else 'Waiting...'}"
                    )
                    st.progress(step / total if total > 0 else 0, text=progress_lbl)

            with col_act:
                st.markdown("<br>", unsafe_allow_html=True)
                if status == "Running":
                    if st.button("⏸️ Pause", key=f"pause_{job['id']}",
                                 use_container_width=True):
                        api_post(f"/api/jobs/{job['id']}/cancel")
                        st.rerun()
                if status in ("Failed", "Paused"):
                    if st.button("🔄 Resume", key=f"resume_{job['id']}",
                                 use_container_width=True):
                        api_post(f"/api/jobs/{job['id']}/resume")
                        st.rerun()

                if st.button("📋 Logs", key=f"log_{job['id']}",
                             use_container_width=True):
                    st.session_state["log_job_id"] = job["id"]

        # Inline log viewer
        log_jid = st.session_state.get("log_job_id")
        if log_jid:
            st.divider()
            st.subheader(f"📄 Logs — Job #{log_jid}")
            logs = api_get(f"/api/jobs/{log_jid}/logs", {"tail": 150})
            if logs and logs.get("lines"):
                text = "".join(logs["lines"])
                st.markdown(
                    f'<div class="log-viewer"><pre>{text}</pre></div>',
                    unsafe_allow_html=True,
                )
            else:
                st.info("No log output yet.")

    if auto and jobs:
        time.sleep(5)
        st.rerun()


# ═══════════════════════════════════════════════════════════════════════════
# PAGE: Sample Manager (completed samples)
# ═══════════════════════════════════════════════════════════════════════════
elif page == "🧬 Sample Manager":
    st.markdown("""
    <div class="page-header">
        <h1>🧬 Sample Manager</h1>
        <p>Browse and explore completed samples by assay type or project</p>
    </div>
    """, unsafe_allow_html=True)

    # Filters
    col_f1, col_f2, col_f3 = st.columns([2, 2, 2])
    with col_f1:
        status_filter = st.selectbox(
            "Status",
            ["All", "completed", "failed", "registered", "queued", "running"],
            key="sample_status_filter",
        )
    with col_f2:
        assay_filter = st.selectbox(
            "Assay Type",
            ["All", "atac", "chip", "cutrun", "cuttag"],
            key="sample_assay_filter",
        )
    with col_f3:
        search = st.text_input("Search sample name", key="sample_search")

    params: dict = {"limit": 300}
    if status_filter != "All":
        params["sample_status"] = status_filter
    if assay_filter != "All":
        params["assay_type"] = assay_filter

    samples = api_get("/api/samples", params) or []
    if search:
        samples = [s for s in samples if search.lower() in s["name"].lower()]

    tab_assay, tab_project, tab_table = st.tabs([
        "By Assay Type", "By Project", "📋 Table View"
    ])

    # ── By Assay ──────────────────────────────────────────────────────
    with tab_assay:
        assay_groups: dict[str, list] = {}
        for s in samples:
            a = s.get("assay_type", "unknown")
            assay_groups.setdefault(a, []).append(s)

        if not assay_groups:
            st.info("No samples found.")
        else:
            for assay, slist in sorted(assay_groups.items()):
                icon = ASSAY_ICONS.get(assay, "🔬")
                with st.expander(
                    f"{icon} **{assay.upper()}** — {len(slist)} sample(s)",
                    expanded=True,
                ):
                    for s in slist:
                        sc = SAMPLE_STATUS_COLORS.get(s["sample_status"], "#888")
                        bl_str = ""
                        if s.get("reference_id"):
                            bl_str = (f" · {s.get('display_name') or s.get('genome_build','?')}")
                        tgt = f" · {s['target']}" if s.get("target") else ""
                        proj = f" · 📁 {s['project']}" if s.get("project") else ""
                        st.markdown(f"""
                        <div class="card" style="padding:.7rem 1rem">
                            <div style="display:flex;justify-content:space-between;align-items:center">
                                <div>
                                    <strong>{s['name']}</strong>
                                    <span style="opacity:.55;font-size:.82rem">
                                        {bl_str}{tgt}{proj}
                                    </span>
                                </div>
                                <span class="badge" style="background:{sc}22;color:{sc};
                                    border:1px solid {sc}55">
                                    {s['sample_status']}
                                </span>
                            </div>
                            <div style="font-size:.78rem;opacity:.45;margin-top:.3rem">
                                Created: {s.get('created_at','—')} ·
                                Layout: {(s.get('reads_layout') or '?').upper()} ·
                                {s.get('r1_paths','').count(',')+1} R1 file(s)
                            </div>
                        </div>
                        """, unsafe_allow_html=True)
                        col_dl, col_jobs = st.columns([1, 1])
                        with col_dl:
                            if s.get("output_dir"):
                                st.caption(f"📂 `{s['output_dir']}`")
                        with col_jobs:
                            if st.button("🔍 Job History", key=f"sjobs_{s['id']}",
                                         use_container_width=True):
                                st.session_state["view_sample_id"] = s["id"]

                    # Job history for selected sample
                    if st.session_state.get("view_sample_id"):
                        sid = st.session_state["view_sample_id"]
                        sjobs = api_get(f"/api/samples/{sid}/jobs") or []
                        if sjobs:
                            rows_t = [{
                                "Job ID": j["id"],
                                "Batch":  j.get("batch_id","—"),
                                "Status": f"{STATUS_ICONS.get(j['status'],'')} {j['status']}",
                                "Started": j.get("started_at","—") or "—",
                                "Finished": j.get("finished_at","—") or "—",
                                "Steps": f"{j.get('current_step',0)}/{j.get('total_steps',8)}",
                            } for j in sjobs]
                            st.dataframe(pd.DataFrame(rows_t), hide_index=True,
                                         use_container_width=True)

    # ── By Project ────────────────────────────────────────────────────
    with tab_project:
        proj_groups: dict[str, list] = {}
        for s in samples:
            p = s.get("project") or "(no project)"
            proj_groups.setdefault(p, []).append(s)

        if not proj_groups:
            st.info("No samples found.")
        else:
            for proj, slist in sorted(proj_groups.items()):
                with st.expander(
                    f"📁 **{proj}** — {len(slist)} sample(s)", expanded=True
                ):
                    rows_p = [{
                        "Name":    s["name"],
                        "Assay":   (s.get("assay_type") or "").upper(),
                        "Species": s.get("display_name") or s.get("genome_build") or "—",
                        "Target":  s.get("target") or "—",
                        "Layout":  (s.get("reads_layout") or "?").upper(),
                        "Status":  s.get("sample_status","—"),
                        "Created": s.get("created_at","—"),
                    } for s in slist]
                    st.dataframe(pd.DataFrame(rows_p), hide_index=True,
                                 use_container_width=True)

    # ── Table view ─────────────────────────────────────────────────────
    with tab_table:
        if not samples:
            st.info("No samples found.")
        else:
            rows_t = [{
                "ID":      s["id"],
                "Name":    s["name"],
                "Assay":   (s.get("assay_type") or "").upper(),
                "Species": s.get("display_name") or "—",
                "Target":  s.get("target") or "—",
                "Project": s.get("project") or "—",
                "Layout":  (s.get("reads_layout") or "?").upper(),
                "Status":  f"{s.get('sample_status','—')}",
                "Created": s.get("created_at","—"),
            } for s in samples]
            st.dataframe(pd.DataFrame(rows_t), hide_index=True,
                         use_container_width=True)


# ═══════════════════════════════════════════════════════════════════════════
# PAGE: File Browser
# ═══════════════════════════════════════════════════════════════════════════
elif page == "📁 File Browser":
    st.markdown("""
    <div class="page-header">
        <h1>📁 File Browser</h1>
        <p>Browse and download output files from /data/output</p>
    </div>
    """, unsafe_allow_html=True)

    if "fb_path" not in st.session_state:
        st.session_state.fb_path = ""
    current_path = st.session_state.fb_path

    st.markdown(f"**Current:** `/data/output/{current_path}`")
    col_up, _ = st.columns([1, 10])
    with col_up:
        if current_path and st.button("⬆️ Up"):
            parts = current_path.strip("/").split("/")
            st.session_state.fb_path = "/".join(parts[:-1])
            st.rerun()

    files = api_get("/api/files", {"path": current_path})
    if files is not None:
        if not files:
            st.info("Directory is empty.")
        else:
            df_files = pd.DataFrame(files)
            df_files.insert(0, "Select", False)
            df_files["Size (KB)"] = df_files.apply(
                lambda r: f"{r['size']/1024:.1f}" if not r["is_dir"] else "—", axis=1
            )
            df_files["Modified"] = df_files["modified"].apply(
                lambda t: datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M")
            )
            df_files["Type"] = df_files["is_dir"].apply(
                lambda d: "📁" if d else "📄"
            )

            edited_f = st.data_editor(
                df_files[["Select","Type","name","Size (KB)","Modified","path","is_dir"]],
                column_config={
                    "Select": st.column_config.CheckboxColumn("✔", width="small"),
                    "path": None, "is_dir": None,
                },
                disabled=["Type","name","Size (KB)","Modified"],
                hide_index=True, use_container_width=True,
                key=f"fb_{current_path}",
            )

            dirs = df_files[df_files["is_dir"] == True]
            if not dirs.empty:
                st.markdown("**Navigate into folder:**")
                cols_nav = st.columns(min(len(dirs), 5))
                for i, (_, row) in enumerate(dirs.iterrows()):
                    with cols_nav[i % len(cols_nav)]:
                        if st.button(f"📁 {row['name']}", key=f"nav_{row['path']}"):
                            st.session_state.fb_path = row["path"]
                            st.rerun()

            selected = edited_f[edited_f["Select"] == True]["path"].tolist()
            st.divider()
            if st.button("📥 Download Selected", type="primary"):
                if not selected:
                    st.warning("No files selected.")
                else:
                    with st.spinner("Preparing download…"):
                        resp = requests.post(
                            f"{API_BASE}/api/download",
                            json={"paths": selected}, stream=True,
                        )
                        if resp.status_code == 200:
                            fname = "epiflow_results.zip"
                            if "content-disposition" in resp.headers:
                                cd = resp.headers["content-disposition"]
                                if "filename=" in cd:
                                    fname = cd.split("filename=")[1].strip('"')
                            st.download_button(
                                "✅ Click to save archive",
                                data=resp.raw.read(),
                                file_name=fname,
                                mime="application/zip",
                            )
                        else:
                            st.error(f"Download failed: {resp.text}")


# ═══════════════════════════════════════════════════════════════════════════
# PAGE: Reference Manager
# ═══════════════════════════════════════════════════════════════════════════
elif page == "📚 Reference Manager":
    st.markdown("""
    <div class="page-header">
        <h1>📚 Reference Manager</h1>
        <p>Manage Bowtie2 genome indices and auxiliary files</p>
    </div>
    """, unsafe_allow_html=True)

    tab_list, tab_build, tab_logs = st.tabs([
        "📋 Genome Indices",
        "🔨 Build New Index",
        "📄 Build Logs",
    ])

    with tab_list:
        refs = api_get("/api/references") or []
        if not refs:
            st.info("No references in the database.")
        else:
            for r in refs:
                ist = r.get("index_status", "missing")
                ib_icon, ib_color, ib_label = INDEX_STATUS_BADGE.get(ist, ("❓","#888",ist))
                bl = r.get("blacklist_path") or ""
                gb = r["genome_build"]

                with st.expander(
                    f"{ib_icon} **{r.get('display_name') or gb}** "
                    f"({r.get('scientific_name','')})  —  {ib_label}",
                    expanded=False,
                ):
                    col_a, col_b = st.columns(2)
                    with col_a:
                        st.markdown(f"**Genome Build:** `{gb}`")
                        st.markdown(f"**Index Path:** `{r.get('index_path','—')}`")
                        st.markdown(f"**Effective Size:** `{r.get('effective_genome_size','—')}`")
                    with col_b:
                        st.markdown(f"**Blacklist:**")
                        if bl:
                            st.code(bl, language=None)
                        else:
                            st.caption("No blacklist linked.")
                        if r.get("aux_files"):
                            st.markdown("**Other files:** " +
                                        ", ".join(f"`{f}`" for f in r["aux_files"]))

                    # Status badge
                    st.markdown(
                        f"**Status:** {index_badge(ist)}",
                        unsafe_allow_html=True,
                    )

                    st.divider()
                    col_del, col_up, _ = st.columns([1, 1, 3])

                    with col_del:
                        if st.button(f"🗑️ Delete Index", key=f"del_{r['id']}"):
                            r2 = api_delete(f"/api/references/{r['id']}")
                            if r2:
                                st.success(r2.get("message","Deleted."))
                                time.sleep(1)
                                st.rerun()

                    with col_up:
                        up_aux = st.file_uploader(
                            "Upload blacklist / aux file",
                            key=f"aux_{r['id']}",
                            label_visibility="collapsed",
                        )
                        if up_aux and st.button(
                            f"Upload to {gb}", key=f"do_up_{r['id']}"
                        ):
                            with st.spinner(f"Uploading {up_aux.name}…"):
                                result = api_post(
                                    f"/api/references/{gb}/upload",
                                    files={"file": (up_aux.name, up_aux.getvalue())},
                                )
                            if result:
                                st.success(result.get("message","Uploaded!"))
                                time.sleep(1)
                                st.rerun()

    with tab_build:
        st.subheader("Build a Bowtie2 Index")
        st.markdown(
            "Select a pre-configured genome or specify a custom FASTA source "
            "(URL or local server path)."
        )

        PRESETS = {
            "Human (hg38)":       ("hg38",     "https://hgdownload.soe.ucsc.edu/goldenPath/hg38/bigZips/hg38.fa.gz"),
            "Mouse (mm10)":       ("mm10",     "https://hgdownload.soe.ucsc.edu/goldenPath/mm10/bigZips/mm10.fa.gz"),
            "Mouse (mm39)":       ("mm39",     "https://hgdownload.soe.ucsc.edu/goldenPath/mm39/bigZips/mm39.fa.gz"),
            "Rat (rn7)":          ("rn7",      "https://hgdownload.soe.ucsc.edu/goldenPath/rn7/bigZips/rn7.fa.gz"),
            "Fruit Fly (dm6)":    ("dm6",      "https://hgdownload.soe.ucsc.edu/goldenPath/dm6/bigZips/dm6.fa.gz"),
            "Zebrafish (danRer11)":("danRer11","https://hgdownload.soe.ucsc.edu/goldenPath/danRer11/bigZips/danRer11.fa.gz"),
            "C. elegans (ce11)":  ("ce11",     "https://hgdownload.soe.ucsc.edu/goldenPath/ce11/bigZips/ce11.fa.gz"),
            "Custom":             ("", ""),
        }

        preset = st.selectbox("Select Genome", list(PRESETS.keys()))
        default_gb, default_url = PRESETS[preset]

        if preset == "Custom":
            build_gb   = st.text_input("Genome Build Name (e.g. hg38)", key="custom_gb")
            build_url  = st.text_input("FASTA URL or local path (.fa / .fa.gz)",
                                        key="custom_fasta")
            build_dn   = st.text_input("Display Name (optional)", key="custom_dn")
            build_sci  = st.text_input("Scientific Name (optional)", key="custom_sci")
        else:
            build_gb   = default_gb
            build_url  = default_url
            build_dn   = ""
            build_sci  = ""
            st.info(f"Will build `{build_gb}` from:\n`{build_url}`")

        refs_now = api_get("/api/references") or []
        existing = next((r for r in refs_now if r["genome_build"] == build_gb), None)
        if existing and existing["index_status"] == "building":
            st.warning(f"⚠️ `{build_gb}` is currently building. Please wait.")
            build_disabled = True
        else:
            build_disabled = False

        if st.button("🚀 Start Build", type="primary", disabled=build_disabled):
            if not build_gb or not build_url:
                st.error("Genome build name and FASTA source are required.")
            else:
                with st.spinner("Submitting build request…"):
                    res = api_post("/api/references/build", {
                        "genome_build": build_gb,
                        "fasta_source": build_url,
                        "display_name": build_dn or None,
                        "scientific_name": build_sci or None,
                    })
                if res:
                    st.success(res.get("message", "Build started!"))
                    st.session_state["log_gb"] = build_gb
                    time.sleep(1)
                    st.rerun()

    with tab_logs:
        st.subheader("Build Logs")
        refs_log = api_get("/api/references") or []
        gb_options = [r["genome_build"] for r in refs_log
                      if r.get("build_log_path")]
        selected_log_gb = st.selectbox(
            "Select genome build",
            gb_options or ["(none)"],
            index=0,
            key="log_gb_sel",
        )
        col_lg1, col_lg2 = st.columns([1, 4])
        with col_lg1:
            refresh_log = st.button("🔄 Refresh")
        with col_lg2:
            auto_log = st.toggle("Auto-refresh (5s)", value=False, key="log_auto")

        if selected_log_gb and selected_log_gb != "(none)":
            logs = api_get(f"/api/references/logs/{selected_log_gb}", {"tail": 80})
            if logs and logs.get("lines"):
                text = "".join(logs["lines"])
                st.markdown(
                    f'<div class="log-viewer"><pre>{text}</pre></div>',
                    unsafe_allow_html=True,
                )
            else:
                st.info("No log output yet.")

        if auto_log and selected_log_gb and selected_log_gb != "(none)":
            time.sleep(5)
            st.rerun()
