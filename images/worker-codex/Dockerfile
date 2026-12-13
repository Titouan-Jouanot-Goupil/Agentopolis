# Worker image for the codex adapter: the Codex CLI and its code-mode host (a
# pinned release, each SHA-256 checked), ripgrep, which Codex searches with, a C
# toolchain (gcc, make) so jobs can build and check C code, and the city's
# adapter code (standard library only).
# Build context: the repo root.   docker compose --profile workers build
# Pick releases at least 7 days old (the city's cool-down for third-party updates).
FROM python:3.13-slim AS fetch
ARG CODEX_VERSION=0.172.0
ARG CODEX_SHA256_AMD64=a2342a8f7f68f088be30620ccfe9cb84162c93a6b56177855961cda3ed6be392
ARG CODEX_SHA256_ARM64=0b99526c185a4425fe96a2214fb7b6a6a7f7c1471883b7afbebe97e15e83e79e
# Codex's command tool runs through this helper, a separate asset of the same
# release; without it every command fails ("host executable was not found").
ARG HOST_SHA256_AMD64=20b0a4bcf332415a5997914c943d04af6c3627af0c379fdbf65400550e352bb4
ARG HOST_SHA256_ARM64=b6637ebaa353ea3a934d40e3751289a9a39ed81cf96fe3fa3afea11e3840dc68
ARG TARGETARCH
COPY images/worker-codex/fetch_codex.py /fetch_codex.py
RUN if [ "$TARGETARCH" = "arm64" ]; then SUM="$CODEX_SHA256_ARM64"; HOST="$HOST_SHA256_ARM64"; \
    else SUM="$CODEX_SHA256_AMD64"; HOST="$HOST_SHA256_AMD64"; fi \
 && python /fetch_codex.py "$CODEX_VERSION" "${TARGETARCH:-amd64}" "$SUM" /codex \
 && python /fetch_codex.py "$CODEX_VERSION" "${TARGETARCH:-amd64}" "$HOST" /codex-code-mode-host codex-code-mode-host \
 && chmod 755 /codex /codex-code-mode-host

# Node.js and npm, from the image the preview builds use (same version): jobs build a
# site with the read-only node_modules the city mounts, without downloading anything.
FROM node:24-trixie-slim AS node

FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends git ca-certificates ripgrep gcc libc6-dev make \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --gid 0 --home-dir /tmp/home --no-create-home --shell /usr/sbin/nologin worker \
 && mkdir -m 770 /login && chown 10001:0 /login
COPY --from=fetch /codex /codex-code-mode-host /usr/local/bin/

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && ln -s ../lib/node_modules/corepack/dist/corepack.js /usr/local/bin/corepack \
 && node --version && npm --version

COPY city/__init__.py /opt/city/city/__init__.py
COPY city/adapters/ /opt/city/city/adapters/
# The worker user is in group 0: nothing it runs may be group-writable.
RUN chmod -R go-w /opt/city
# /login is the worker's own volume: a new volume takes this folder's owner and mode.
ENV PYTHONPATH=/opt/city CITY_CODEX_BIN=/usr/local/bin/codex CITY_LOGIN_DIR=/login HOME=/tmp/home
USER 10001:0
WORKDIR /work
# -P: never put the working directory (/work, the job's repo) first on sys.path, or a
# project that has its own city/ package (the city's own repo) would replace the adapters.
ENTRYPOINT ["python", "-P", "-m", "city.adapters"]
