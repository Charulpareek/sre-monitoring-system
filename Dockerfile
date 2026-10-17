# The base image is a build argument so it can be pinned by digest in CI
# (e.g. python:3.12-slim@sha256:...) or swapped for an internal mirror.
ARG PYTHON_IMAGE=python:3.12-slim

# ---------------------------------------------------------------------------
# build: install pinned dependencies and the package into a virtualenv
# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS build

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH

WORKDIR /src

# Dependencies first: this layer is reused until requirements.lock changes.
COPY requirements.lock ./
RUN pip install --require-hashes -r requirements.lock

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-deps . && sremon --version

# ---------------------------------------------------------------------------
# runtime: no compilers, no pip cache, non-root user
# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE}

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SREMON_CONFIG=/etc/sremon/sremon.yaml \
    SREMON_LOG_FORMAT=json

RUN useradd --system --uid 10001 --home-dir /data --shell /usr/sbin/nologin sremon \
    && mkdir -p /data \
    && chown sremon:sremon /data

COPY --from=build /opt/venv /opt/venv
COPY config/ /etc/sremon/

USER sremon
WORKDIR /data
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

ENTRYPOINT ["sremon"]
CMD ["serve"]
