# FireGuard API image (CPU). Built by scripts/build_image.ps1; checked by .github/workflows/container.yml.
#   --target base   the API without a model (/ready answers 503); used by CI
#   --target model  base + build/model (from `python main.py export-model`)
# Python 3.13 on Debian trixie, pinned by digest (update the digest deliberately).
ARG PYTHON_IMAGE=python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

FROM ${PYTHON_IMAGE} AS deps
# Wheels only, every file hash-checked against the lock (scripts/lock_deps.ps1).
# The venv gets no pip of its own; the base image's pip installs into it.
COPY requirements/serving.txt /tmp/serving.txt
RUN python -m venv --without-pip /opt/venv \
    && pip --python /opt/venv/bin/python install --no-cache-dir --no-compile --disable-pip-version-check \
        --require-hashes --no-deps --only-binary=:all: -r /tmp/serving.txt


FROM ${PYTHON_IMAGE} AS base
# opencv-python-headless needs no system libraries, so no apt packages are installed; only
# Debian updates newer than the pinned base image (security fixes) are applied.
# The runtime never installs packages, so the base image's pip (and its vendored
# urllib3/msgpack/setuptools, which Trivy reports) is removed.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall -y --disable-pip-version-check pip \
    && groupadd --gid 10001 fireguard \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent \
        --shell /usr/sbin/nologin fireguard
COPY --from=deps /opt/venv /opt/venv
# Ultralytics (/tmp/Ultralytics: it appends the name), matplotlib and torch write only under
# /tmp (a tmpfs with --read-only); no pip installs or downloads at runtime.
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    YOLO_CONFIG_DIR=/tmp \
    MPLCONFIGDIR=/tmp/matplotlib \
    YOLO_AUTOINSTALL=False \
    YOLO_OFFLINE=True
WORKDIR /app
# Only the modules serving/ imports (src/__init__ config paths utils contract release tracking).
COPY src/__init__.py src/config.py src/paths.py src/utils.py src/contract.py src/
COPY serving/*.py serving/
COPY serving/static/ serving/static/
COPY contracts/model_contract.yaml contracts/
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]
CMD ["uvicorn", "--factory", "serving.app:create_app", "--host", "0.0.0.0", "--port", "8000"]


FROM base AS model
ARG MODEL_VERSION=dev
# Root-owned: the app user can read the model but not change it.
COPY build/model/ /opt/model/
LABEL org.opencontainers.image.title="fireguard-api" \
      org.opencontainers.image.version="${MODEL_VERSION}" \
      fireguard.model.version="${MODEL_VERSION}"
