# Worker image for the grok adapter: the Grok CLI (Grok Build by xAI; a pinned release,
# SHA-256 checked against the .sha256 xAI publishes), git, ripgrep, a C toolchain,
# Node.js and npm, and the city's adapter code (standard library only).
# Build context: the repo root.   docker compose --profile workers build worker-grok
# Pick releases at least 7 days old (the city's cool-down for third-party updates):
# https://x.ai/cli/unified/agent-host-<version>-linux-x86_64.sha256 (Last-Modified = release date).
FROM python:3.13-slim AS fetch
ARG GROK_VERSION=2.0.15
ARG GROK_SHA256_AMD64=20ffe0ce67642d8e24092ec0e63d7ae0c3108c8aaf804f929066a63f583cf7cf
ARG GROK_SHA256_ARM64=
ARG TARGETARCH
COPY images/worker-grok/fetch_grok.py /fetch_grok.py
RUN if [ "$TARGETARCH" = "arm64" ]; then SUM="$GROK_SHA256_ARM64"; else SUM="$GROK_SHA256_AMD64"; fi \
 && test -n "$SUM" \
 && python /fetch_grok.py "$GROK_VERSION" "${TARGETARCH:-amd64}" "$SUM" /grok \
 && chmod 755 /grok

FROM node:24-trixie-slim AS node

FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends git ca-certificates ripgrep gcc libc6-dev make \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --gid 0 --home-dir /tmp/home --no-create-home --shell /usr/sbin/nologin worker \
 && mkdir -m 770 /login && chown 10001:0 /login
COPY --from=fetch /grok /usr/local/bin/grok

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
# /login is the worker's own volume, used as the CLI's HOME (its login is ~/.grok/auth.json there).
ENV PYTHONPATH=/opt/city CITY_GROK_BIN=/usr/local/bin/grok CITY_LOGIN_DIR=/login HOME=/tmp/home
USER 10001:0
WORKDIR /work
# -P: never put the working directory (/work, the job's repo) first on sys.path, or a
# project that has its own city/ package (the city's own repo) would replace the adapters.
ENTRYPOINT ["python", "-P", "-m", "city.adapters"]
