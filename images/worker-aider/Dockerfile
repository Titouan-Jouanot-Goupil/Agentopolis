# Worker image for the aider adapter: Aider (in its own venv) and the city's
# adapter code (standard library only). Build context: the repo root.
#   docker compose --profile workers build
# Aider supports Python up to 3.12.
FROM python:3.12-slim

ARG AIDER_VERSION=0.86.2
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --gid 0 --home-dir /tmp/home --no-create-home --shell /usr/sbin/nologin worker
RUN python -m venv /opt/aider && /opt/aider/bin/pip install "aider-chat==${AIDER_VERSION}"

COPY city/__init__.py /opt/city/city/__init__.py
COPY city/adapters/ /opt/city/city/adapters/
ENV PYTHONPATH=/opt/city CITY_AIDER_BIN=/opt/aider/bin/aider LITELLM_LOCAL_MODEL_COST_MAP=True HOME=/tmp/home

USER 10001:0
WORKDIR /work
ENTRYPOINT ["python", "-m", "city.adapters"]
