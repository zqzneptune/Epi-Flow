# ─────────────────────────────────────────────────
# Epi-Flow UI — Dockerfile
# ─────────────────────────────────────────────────
# Provides: Miniconda + bioinformatics tools + FastAPI + Streamlit
# The entrypoint script handles conda env creation on first boot.
# ─────────────────────────────────────────────────

FROM continuumio/miniconda3:latest

LABEL maintainer="zqzneptune" \
      description="Epi-Flow UI — graphical controller for epi_flow.sh"

# System deps
RUN apt-get update && apt-get install -y --no-install-recommends \
        procps curl && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy entire repo into the container
COPY . /app/

# Install Python UI dependencies
RUN pip install --no-cache-dir -r ui/requirements.txt

# Make scripts executable
RUN chmod +x epi_flow.sh ui/entrypoint.sh

# Persistent data directory (mounted volume in production)
RUN mkdir -p /root/.epi-flow_data/db

# Ports: 8501 = Streamlit, 8000 = FastAPI
EXPOSE 8501 8000

ENTRYPOINT ["ui/entrypoint.sh"]
