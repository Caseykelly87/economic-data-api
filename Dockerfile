# syntax=docker/dockerfile:1.7

# One image for local runs, the smoke stack and Cloud Run. Every pinned
# dependency ships a wheel for Python 3.12 on Linux, so no compiler is
# installed; the builder stage only keeps pip and its cache out of the
# runtime image.

# ---------------------------------------------------------------------------
# Builder: install the pinned dependencies into a virtual environment.
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt /tmp/requirements.txt
RUN pip install --only-binary=:all: -r /tmp/requirements.txt


# ---------------------------------------------------------------------------
# Runtime: the virtual environment, the application and its bundled
# grocery files, run as an unprivileged user.
# ---------------------------------------------------------------------------
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    LOG_FORMAT=json \
    PORT=8000

RUN useradd --create-home --uid 1000 appuser

COPY --from=builder /opt/venv /opt/venv

WORKDIR /code
COPY --chown=appuser:appuser app /code/app

USER appuser

EXPOSE 8000

# Used by docker and compose; Cloud Run ignores it and probes the port.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT', '8000'), timeout=4)"]

# Cloud Run sets PORT (8080) and expects one process per instance.
# --proxy-headers trusts X-Forwarded-For and -Proto from the platform's
# front end, so logged client addresses and redirects are correct.
CMD ["sh", "-c", "exec python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --workers ${WORKERS:-1} --proxy-headers --forwarded-allow-ips='*'"]
