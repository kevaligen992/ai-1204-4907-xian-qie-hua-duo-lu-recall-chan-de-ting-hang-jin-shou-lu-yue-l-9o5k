FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    FCR_HOST=0.0.0.0 \
    FCR_PORT=8000 \
    FCR_DB_PATH=/app/data/flower_cold_recall.sqlite3 \
    FCR_POLICY_PATH=/app/configs/floral_recall_policy.json \
    FCR_SAMPLE_DIR=/app/sample_data

WORKDIR /app

COPY configs ./configs
COPY sample_data ./sample_data
COPY src ./src
COPY tests ./tests
COPY docs ./docs
COPY README.md pyproject.toml requirements.txt ./

RUN mkdir -p /app/data /app/exports

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"

CMD ["python3", "-m", "flower_cold_recall.api"]
