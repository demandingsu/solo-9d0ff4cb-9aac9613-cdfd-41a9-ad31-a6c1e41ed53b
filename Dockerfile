FROM python:3.12-slim

# Runtime environment for the Flask mural comparison app.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOST=0.0.0.0 \
    PORT=8000 \
    MURAL_DATA_DIR=/data

WORKDIR /app

# Install dependencies first (better layer caching).
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# Application source, static assets, templates and bundled sample PNGs.
COPY . /app

# Uploaded images live on the named volume.
RUN mkdir -p /data/uploads

EXPOSE 8000

# Lightweight health check using the stdlib only.
HEALTHCHECK --interval=15s --timeout=5s --start-period=8s --retries=5 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).status == 200 else 1)"

CMD ["python", "run.py"]
