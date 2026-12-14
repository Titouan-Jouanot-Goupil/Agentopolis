# Worker image for the kiro adapter: the Kiro CLI (Amazon; a pinned release, SHA-256
# checked against the checksum Kiro publishes), git, ripgrep, a C toolchain, Node.js
# and npm (to build sites with the city's read-only node_modules), and the city's
# adapter code (standard library only).
# Build context: the repo root.   docker compose --profile workers build worker-kiro
# Pick releases at least 7 days old (the city's cool-down for third-party updates);
# the checksums are in https://prod.download.cli.kiro.dev/stable/index.json.
FROM python:3.13-slim AS fetch
ARG KIRO_VERSION=3.9.0
ARG KIRO_SHA256_AMD64=384a367d0056297690050c01b6b89cb017878a06348584a1aa42658786644195
ARG KIRO_SHA256_ARM64=
ARG TARGETARCH
COPY images/worker-kiro/fetch_kiro.py /fetch_kiro.py
RUN if [ "$TARGETARCH" = "arm64" ]; then SUM="$KIRO_SHA256_ARM64"; else SUM="$KIRO_SHA256_AMD64"; fi \
 && test -n "$SUM" \
 && mkdir /out && python /fetch_kiro.py "$KIRO_VERSION" "${TARGETARCH:-amd64}" "$SUM" /out \
 && chmod 755 /out/kiro-cli

FROM node:24-trixie-slim AS node

FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends git ca-certificates ripgrep gcc libc6-dev make \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --gid 0 --home-dir /tmp/home --no-create-home --shell /usr/sbin/nologin worker \
 && mkdir -m 770 /login && chown 10001:0 /login
COPY --from=fetch /out/kiro-cli /usr/local/bin/kiro-cli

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
# /login is the worker's own volume, used as the CLI's HOME (its login is a SQLite file there).
ENV PYTHONPATH=/opt/city CITY_KIRO_BIN=/usr/local/bin/kiro-cli CITY_LOGIN_DIR=/login HOME=/tmp/home
USER 10001:0
WORKDIR /work
# -P: never put the working directory (/work, the job's repo) first on sys.path, or a
# project that has its own city/ package (the city's own repo) would replace the adapters.
ENTRYPOINT ["python", "-P", "-m", "city.adapters"]
