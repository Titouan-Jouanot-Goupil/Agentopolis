# The security service: Trivy, the docker CLI with its compose and buildx
# plugins, and the city package. Build context: the repo root.
# Pinned downloads, each checked against its SHA-256; never `curl | bash`.
# Pins are bumped by hand after a 7-day cool-down (the Security page lists new
# releases): in March 2026 a poisoned Trivy release was published and pulled.
FROM python:3.13-slim AS fetch

ARG TRIVY_VERSION=0.76.2
ARG TRIVY_SHA256=bc0fc726e017b8927a62b2d3531d7a84ee01769daf5c99ed866dced54089fdbf
ARG DOCKER_VERSION=29.10.1
ARG DOCKER_SHA256=061642059fa7f2ed9b2f04a327a951cff4249585cf04b2661c2a6539197c9962
ARG COMPOSE_VERSION=5.8.1
ARG COMPOSE_SHA256=cf2713394ca63900da5d00e0be12045634cea93a504e1ab2f2ae24eed7f2d359
ARG BUILDX_VERSION=0.39.1
ARG BUILDX_SHA256=903090816da68f8bc1a2ff5346dd163a5adacfce4548d003c75df42cd47a9bf4

RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /fetch
RUN curl -fsSLo trivy.tgz "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/trivy_${TRIVY_VERSION}_Linux-64bit.tar.gz" \
 && echo "${TRIVY_SHA256}  trivy.tgz" | sha256sum -c - && tar xzf trivy.tgz trivy \
 && curl -fsSLo docker.tgz "https://download.docker.com/linux/static/stable/x86_64/docker-${DOCKER_VERSION}.tgz" \
 && echo "${DOCKER_SHA256}  docker.tgz" | sha256sum -c - && tar xzf docker.tgz docker/docker \
 && curl -fsSLo docker-compose "https://github.com/docker/compose/releases/download/v${COMPOSE_VERSION}/docker-compose-linux-x86_64" \
 && echo "${COMPOSE_SHA256}  docker-compose" | sha256sum -c - \
 && curl -fsSLo docker-buildx "https://github.com/docker/buildx/releases/download/v${BUILDX_VERSION}/buildx-v${BUILDX_VERSION}.linux-amd64" \
 && echo "${BUILDX_SHA256}  docker-buildx" | sha256sum -c - \
 && chmod 755 trivy docker/docker docker-compose docker-buildx

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
# pip takes only releases at least 7 days old; a patch run for a Critical fix sets it empty.
ARG PIP_UPLOADED_PRIOR_TO=P7D

RUN apt-get update && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --gid 0 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin city \
 && install -d -o 10001 -g 0 -m 2770 /cache/trivy    # a new trivy-cache volume takes this owner
COPY --from=fetch /fetch/trivy /usr/local/bin/trivy
COPY --from=fetch /fetch/docker/docker /usr/local/bin/docker
COPY --from=fetch /fetch/docker-compose /fetch/docker-buildx /usr/local/lib/docker/cli-plugins/

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY city ./city
RUN if [ -n "$PIP_UPLOADED_PRIOR_TO" ]; then export PIP_UPLOADED_PRIOR_TO; else unset PIP_UPLOADED_PRIOR_TO; fi \
 && pip install .

USER 10001:0
CMD ["city-security", "run"]
