# syntax=docker/dockerfile:1

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    KID_PC_DATA_DIR=/data \
    KID_PC_PANEL_PORT=5000

WORKDIR /app

RUN groupadd --system --gid 10001 kidpc \
    && useradd --system --uid 10001 --gid kidpc --home-dir /app kidpc \
    && mkdir -p /data \
    && chown kidpc:kidpc /data

COPY requirements-server.txt ./
RUN python -m pip install --no-cache-dir -r requirements-server.txt

COPY requirements.txt gunicorn.conf.py ./
COPY src ./src
COPY scripts ./scripts
COPY static ./static
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

RUN chmod -R a+rX /app \
    && chmod 0755 /usr/local/bin/docker-entrypoint.sh

USER kidpc
VOLUME ["/data"]
EXPOSE 5000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('KID_PC_PANEL_PORT', '5000') + '/healthz', timeout=3).read()"]

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["gunicorn", "--config", "gunicorn.conf.py", "src.wsgi:app"]
