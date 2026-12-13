# Worker image for the antigravity adapter: the Google Antigravity CLI (a pinned
# release, SHA-256 checked against the digest GitHub publishes), git, ripgrep, a C
# toolchain, Node.js and npm (to build sites with the city's read-only
# node_modules), and the city's adapter code (standard library only).
# The CLI needs a CPU with PCLMUL and AVX2 (a VM's CPU type "host" or x86-64-v3 plus pclmulqdq).
# Build context: the repo root.   docker compose --profile workers build worker-antigravity
# Pick releases at least 7 days old (the city's cool-down for third-party updates).
FROM python:3.13-slim AS fetch
ARG ANTIGRAVITY_VERSION=1.5.28
ARG ANTIGRAVITY_SHA256_AMD64=b648a39bbab6d15c9b8516395cc59a14e39ae6c3ead23dc7f9d98cfe37371613
ARG ANTIGRAVITY_SHA256_ARM64=5080e164544c0fd2f94bb2734e8a510d93793f0d7f0a58e62e5b9542540d7479
ARG TARGETARCH
COPY images/worker-antigravity/fetch_antigravity.py /fetch_antigravity.py
RUN if [ "$TARGETARCH" = "arm64" ]; then SUM="$ANTIGRAVITY_SHA256_ARM64"; else SUM="$ANTIGRAVITY_SHA256_AMD64"; fi \
 && python /fetch_antigravity.py "$ANTIGRAVITY_VERSION" "${TARGETARCH:-amd64}" "$SUM" /antigravity \
 && chmod 755 /antigravity

FROM node:24-trixie-slim AS node

FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends git ca-certificates ripgrep gcc libc6-dev make \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --gid 0 --home-dir /tmp/home --no-create-home --shell /usr/sbin/nologin worker \
 && mkdir -m 770 /login && chown 10001:0 /login
COPY --from=fetch /antigravity /usr/local/bin/antigravity
RUN ln -s antigravity /usr/local/bin/agy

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
# /login is the worker's own volume, used as the CLI's HOME (its Google token is a file there).
ENV PYTHONPATH=/opt/city CITY_ANTIGRAVITY_BIN=/usr/local/bin/antigravity CITY_LOGIN_DIR=/login HOME=/tmp/home
USER 10001:0
WORKDIR /work
# -P: never put the working directory (/work, the job's repo) first on sys.path, or a
# project that has its own city/ package (the city's own repo) would replace the adapters.
ENTRYPOINT ["python", "-P", "-m", "city.adapters"]
