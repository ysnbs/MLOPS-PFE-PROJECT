# FireGuard images (CPU). Built by scripts/build_image.ps1; checked by .github/workflows/container.yml.
#   --target base        the API without a model (/ready answers 503); used by CI
#   --target model       base + build/model (from `python main.py export-model`)
#   --target drift-base  the drift job (serving.drift: Evidently) without a reference; used by CI
#   --target drift       drift-base + build/model/release.json + drift_reference.csv
# The drift job is a separate image so Evidently and its dependencies (pandas, scikit-learn,
# statsmodels, plotly, a web server...) never enter the API image or widen its CVE surface.
# Python 3.13 on Debian trixie, pinned by digest (update the digest deliberately).
ARG PYTHON_IMAGE=python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

FROM ${PYTHON_IMAGE} AS deps
# Wheels only, every file hash-checked against the lock (scripts/lock_deps.ps1).
# The venv gets no pip of its own; the base image's pip installs into it.
COPY requirements/serving.txt /tmp/serving.txt
RUN python -m venv --without-pip /opt/venv \
    && pip --python /opt/venv/bin/python install --no-cache-dir --no-compile --disable-pip-version-check \
        --require-hashes --no-deps --only-binary=:all: -r /tmp/serving.txt


FROM ${PYTHON_IMAGE} AS drift-deps
COPY requirements/drift.txt /tmp/drift.txt
RUN python -m venv --without-pip /opt/venv \
    && pip --python /opt/venv/bin/python install --no-cache-dir --no-compile --disable-pip-version-check \
        --require-hashes --no-deps --only-binary=:all: -r /tmp/drift.txt


FROM ${PYTHON_IMAGE} AS runtime
# Shared by the API and the drift job. No apt packages are installed (opencv-python-headless
# and the drift wheels need no system libraries); only Debian updates newer than the pinned
# base image (security fixes) are applied. Nothing installs packages at runtime, so the base
# image's pip (and its vendored urllib3/msgpack/setuptools, which Trivy reports) is removed.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall -y --disable-pip-version-check pip \
    && groupadd --gid 10001 fireguard \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent \
        --shell /usr/sbin/nologin fireguard
# No _created series: half the Prometheus series for no dashboard or alert use.
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PROMETHEUS_DISABLE_CREATED_SERIES=True
WORKDIR /app


FROM runtime AS drift-base
COPY --from=drift-deps /opt/venv /opt/venv
# HOME on the /tmp tmpfs (read-only root FS); no telemetry from Evidently (no egress anyway);
# no SyntaxWarnings from Evidently's docstrings in the job log.
ENV HOME=/tmp \
    DO_NOT_TRACK=1 \
    EVIDENTLY_DISABLE_TELEMETRY=1 \
    PYTHONWARNINGS=ignore::SyntaxWarning
COPY src/__init__.py src/config.py src/paths.py src/utils.py src/
COPY serving/__init__.py serving/drift.py serving/
USER 10001:10001
CMD ["python", "-m", "serving.drift"]


FROM drift-base AS drift
ARG MODEL_VERSION=dev
# The reference of exactly this model version (checked against release.json at every run).
COPY build/model/release.json build/model/drift_reference.csv /opt/model/
LABEL org.opencontainers.image.title="fireguard-drift" \
      org.opencontainers.image.version="${MODEL_VERSION}" \
      fireguard.model.version="${MODEL_VERSION}"


FROM runtime AS base
COPY --from=deps /opt/venv /opt/venv
# Ultralytics (/tmp/Ultralytics: it appends the name), matplotlib and torch write only under
# /tmp (a tmpfs with --read-only); no pip installs or downloads at runtime.
ENV YOLO_CONFIG_DIR=/tmp \
    MPLCONFIGDIR=/tmp/matplotlib \
    YOLO_AUTOINSTALL=False \
    YOLO_OFFLINE=True
# /metrics on its own port, never on the API port: publishing 8000 alone never exposes it
# (the chart sets the same port; unset it to serve /metrics on the API port, see MONITORING.md).
ENV FIREGUARD_METRICS_PORT=9090
# Only the modules the API imports (not serving/drift.py: Evidently is not in this image).
COPY src/__init__.py src/config.py src/paths.py src/utils.py src/contract.py src/features.py src/
COPY serving/__init__.py serving/app.py serving/metrics.py serving/model.py serving/schemas.py \
     serving/settings.py serving/
COPY serving/static/ serving/static/
COPY contracts/model_contract.yaml contracts/
USER 10001:10001
EXPOSE 8000 9090
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]
# One uvicorn worker per container (scale with replicas): the model and the Prometheus
# registry live in this one process (serving/metrics.py).
CMD ["uvicorn", "--factory", "serving.app:create_app", "--host", "0.0.0.0", "--port", "8000"]


FROM base AS model
ARG MODEL_VERSION=dev
# Root-owned: the app user can read the model but not change it.
COPY build/model/ /opt/model/
LABEL org.opencontainers.image.title="fireguard-api" \
      org.opencontainers.image.version="${MODEL_VERSION}" \
      fireguard.model.version="${MODEL_VERSION}"
