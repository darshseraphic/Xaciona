# PostgreSQL-first deployment image. The legacy SQLite launcher remains available.
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    XACIONACHAT_DATA=/app/data

WORKDIR /app

RUN groupadd --system --gid 10001 xaciona \
    && useradd --system --uid 10001 --gid xaciona --home-dir /home/xaciona --create-home xaciona \
    && install -d -o 10001 -g 10001 /app/data

COPY requirements.txt requirements-redis.txt ./
RUN python -m pip install --no-cache-dir --disable-pip-version-check -r requirements.txt -r requirements-redis.txt

COPY app/ ./app/
COPY deployment/ ./deployment/
COPY run.py ./

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).read()" || exit 1

CMD ["python", "-m", "deployment.serve"]
