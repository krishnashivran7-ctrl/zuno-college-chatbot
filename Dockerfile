FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

COPY zuno-source.zip /tmp/zuno-source.zip
RUN python -c "import zipfile; zipfile.ZipFile('/tmp/zuno-source.zip').extractall('/app')" \
    && pip install --no-cache-dir -r /app/requirements-backend.txt \
    && rm /tmp/zuno-source.zip

CMD ["sh", "-c", "exec gunicorn --workers 1 --threads 4 --timeout 120 --bind 0.0.0.0:${PORT:-10000} app:app"]
