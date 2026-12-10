FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    OPSAGENT_DATA_DIR=/data PORT=8000

WORKDIR /app
COPY pyproject.toml README.md ./
COPY opsagent ./opsagent
COPY examples ./examples
RUN pip install --no-cache-dir . \
 && useradd --create-home agent \
 && mkdir -p /data && chown agent /data
USER agent

EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz')"
CMD ["sh", "-c", "opsagent web --host 0.0.0.0 --port ${PORT}"]
