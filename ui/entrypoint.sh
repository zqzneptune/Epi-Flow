#!/bin/bash
set -euo pipefail

# ─────────────────────────────────────────────────
# Epi-Flow UI — Entrypoint Script
# ─────────────────────────────────────────────────
# 1. Ensures ~/.epi-flow_data exists
# 2. Checks/creates conda environment from environment.yml
# 3. Launches FastAPI (background) + Streamlit (foreground)
# ─────────────────────────────────────────────────

EPI_FLOW_DATA="${EPI_FLOW_DATA:-/data}"
ENV_NAME="epiflow"

echo "═══════════════════════════════════════════════"
echo "  🧬 Epi-Flow UI — Starting up..."
echo "═══════════════════════════════════════════════"

# --- Step 1: Ensure data directory ---
echo "[INIT] Ensuring data directories in ${EPI_FLOW_DATA}"
mkdir -p "${EPI_FLOW_DATA}/db"
mkdir -p "${EPI_FLOW_DATA}/output"
mkdir -p "${EPI_FLOW_DATA}/reference"
echo "[INIT] Data directories ready."

# --- Step 2: Conda environment ---
echo "[INIT] Checking conda environment '${ENV_NAME}'..."
if conda env list | grep -qE "^${ENV_NAME}\s"; then
    echo "[INIT] Conda environment '${ENV_NAME}' found."
else
    echo "[INIT] Conda environment '${ENV_NAME}' not found. Creating..."
    conda env create -f /app/environment.yml -n "${ENV_NAME}" --yes
    echo "[INIT] Conda environment '${ENV_NAME}' created successfully."
fi

# Activate for child processes
echo "[INIT] Activating conda environment..."
eval "$(conda shell.bash hook)"
conda activate "${ENV_NAME}" || {
    echo "[WARN] Direct activation failed. Using PATH approach."
    CONDA_PREFIX="$(conda info --envs | grep "${ENV_NAME}" | awk '{print $NF}')"
    export PATH="${CONDA_PREFIX}/bin:${PATH}"
}

# Verify key tools
echo "[INIT] Verifying bioinformatics tools..."
for tool in fastqc cutadapt bowtie2 samtools picard macs3; do
    if command -v "$tool" &>/dev/null; then
        echo "  ✓ ${tool}"
    else
        echo "  ✗ ${tool} NOT FOUND (will be available after env setup)"
    fi
done

# --- Step 3: Launch services ---
echo ""
echo "═══════════════════════════════════════════════"
echo "  🚀 Launching Epi-Flow UI services"
echo "═══════════════════════════════════════════════"

# FastAPI backend (background)
echo "[LAUNCH] Starting FastAPI on port 8000..."
cd /app
uvicorn ui.backend.main:app --host 0.0.0.0 --port 8000 --log-level info &
FASTAPI_PID=$!
echo "[LAUNCH] FastAPI started (PID: ${FASTAPI_PID})"

# Wait for API to be ready
echo "[LAUNCH] Waiting for API to be ready..."
for i in $(seq 1 30); do
    if curl -sf http://localhost:8000/docs > /dev/null 2>&1; then
        echo "[LAUNCH] API is ready!"
        break
    fi
    sleep 1
done

# Streamlit frontend (foreground — keeps container alive)
echo "[LAUNCH] Starting Streamlit on port 8501..."
streamlit run ui/frontend/app.py \
    --server.port 8501 \
    --server.address 0.0.0.0 \
    --server.headless true \
    --browser.gatherUsageStats false
