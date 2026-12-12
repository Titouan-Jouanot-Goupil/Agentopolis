# Worker image for the aider adapter: Aider (in its own venv) and the city's
# adapter code (standard library only). Build context: the repo root.
#   docker compose --profile workers build
# Aider supports Python up to 3.12.
# Node.js and npm, from the image the preview builds use (same version): jobs build a
# site with the read-only node_modules the city mounts, without downloading anything.
FROM node:24-trixie-slim AS node

FROM python:3.12-slim

ARG AIDER_VERSION=0.86.2
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --gid 0 --home-dir /tmp/home --no-create-home --shell /usr/sbin/nologin worker
# aider-chat pins every dependency to an exact version, so a new Aider release
# is what moves them (the Security page shows it as a pin bump). pip still takes
# only releases at least 7 days old, for anything unpinned; a patch run for a
# Critical fix sets it empty. Both pips (the system's, which python:3.12-slim
# leaves at 25.0, and the venv's) are brought to 26.2 first: older ones lack
# that option and carry fixed CVEs.
ARG PIP_UPLOADED_PRIOR_TO=P7D
RUN unset PIP_UPLOADED_PRIOR_TO && python -m pip install "pip==26.2.2" \
 && python -m venv /opt/aider && /opt/aider/bin/pip install "pip==26.2.2"
RUN if [ -n "$PIP_UPLOADED_PRIOR_TO" ]; then export PIP_UPLOADED_PRIOR_TO; else unset PIP_UPLOADED_PRIOR_TO; fi \
 && /opt/aider/bin/pip install "aider-chat==${AIDER_VERSION}"

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && ln -s ../lib/node_modules/corepack/dist/corepack.js /usr/local/bin/corepack \
 && node --version && npm --version

COPY city/__init__.py /opt/city/city/__init__.py
COPY city/adapters/ /opt/city/city/adapters/
ENV PYTHONPATH=/opt/city CITY_AIDER_BIN=/opt/aider/bin/aider LITELLM_LOCAL_MODEL_COST_MAP=True HOME=/tmp/home

USER 10001:0
WORKDIR /work
# -P: never put the working directory (/work, the job's repo) first on sys.path, or a
# project that has its own city/ package (the city's own repo) would replace the adapters.
ENTRYPOINT ["python", "-P", "-m", "city.adapters"]
