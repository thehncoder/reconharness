FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RECON_DB_PATH=/app/data/reconharness.db

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY pyproject.toml .
COPY reconharness ./reconharness
COPY sample_data ./sample_data

RUN useradd --create-home --shell /bin/bash appuser \
    && mkdir -p /app/data /app/exports \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8080

CMD ["python", "-m", "reconharness.cli", "--db", "/app/data/reconharness.db", "serve", "--host", "0.0.0.0", "--port", "8080"]
