FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# CTranslate2 (local speech recognition) uses the OpenMP runtime.
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app/backend
COPY requirements.txt ./
RUN python -m pip install -r requirements.txt
COPY . ./

# Match start-dev.ps1's repository-root working directory and relative data paths.
WORKDIR /app
ENV PYTHONPATH=/app/backend
EXPOSE 5000
# Keep request threads in one process so chat memory and pending feedback are shared.
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "1", "--threads", "4", "--access-logfile", "-", "wsgi:app"]
