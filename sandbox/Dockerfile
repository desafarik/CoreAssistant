# Sandbox image for the python.run tool (docs/ARCHITECTURE.md D.8.4).
# Runs LLM-written code: no network (enforced at `docker run`), non-root, read-only rootfs.
#   docker build -t coreassistant-sandbox:1 sandbox
FROM python:3.12-slim

RUN pip install --no-cache-dir \
      numpy==2.3.* pandas==2.3.* scipy==1.16.* matplotlib==3.10.* \
      openpyxl==3.1.* python-dateutil tabulate \
 && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin sandbox

ENV MPLBACKEND=Agg \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    MPLCONFIGDIR=/tmp/mpl

USER sandbox
WORKDIR /tmp
