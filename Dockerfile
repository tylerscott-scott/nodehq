FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY nodehq ./nodehq
RUN python -m pip install . \
    && useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin nodehq \
    && mkdir -p /app/data /app/config \
    && chmod 0700 /app/config \
    && chown -R nodehq:nodehq /app

COPY docker/entrypoint.py /usr/local/bin/nodehq-docker-entrypoint

USER nodehq
EXPOSE 8840

# /api/health needs no credentials. Check the app directly on container loopback.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import os, urllib.request; port = 8840 if os.getenv('NODEHQ_DOCKER_FORWARD') == '0' else 18840; urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=3).read()"]

ENTRYPOINT ["python", "/usr/local/bin/nodehq-docker-entrypoint"]
CMD ["nodehq"]
