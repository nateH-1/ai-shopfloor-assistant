FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# CTranslate2 (local speech recognition) uses the OpenMP runtime.
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app/backend
COPY requirements-runtime.txt ./
RUN python -m pip install --no-compile -r requirements-runtime.txt
COPY *.py ./
COPY rag/ ./rag/

# Match start-dev.ps1's repository-root working directory and relative data paths.
WORKDIR /app
ENV PYTHONPATH=/app/backend
EXPOSE 5000
# Keep one process: conversation memory, document locks, and cleanup are in-process.
# Threads allow health checks and other users' requests during model inference.
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "1", "--worker-class", "gthread", "--threads", "8", "--timeout", "360", "--access-logfile", "-", "--error-logfile", "-", "wsgi:app"]
