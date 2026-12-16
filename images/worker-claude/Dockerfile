# Worker image for the claude adapter: Claude Code (the same pinned release and SHA-256
# as images/planner/Dockerfile: bump both together), git, ripgrep, a C toolchain, Node.js
# and npm, and the city's adapter code. It signs in with the admin's own Claude
# subscription through `claude setup-token` (a long-lived token kept in the worker's own
# /login volume), never an API key. Build: docker compose --profile workers build worker-claude
FROM python:3.13-slim AS fetch
ARG CLAUDE_VERSION=2.1.332
ARG CLAUDE_SHA256=a2df1f41bb00250992926420d0063f89b127cb81abdd284dbefb80c50ff1d026
ARG TARGETARCH
COPY images/planner/fetch.py /fetch.py
RUN test "${TARGETARCH:-amd64}" = amd64 || { echo "only amd64 is pinned"; exit 1; } \
 && python /fetch.py "https://downloads.claude.ai/claude-code-releases/${CLAUDE_VERSION}/linux-x64/claude" \
        "$CLAUDE_SHA256" /out/claude \
 && chmod 755 /out/claude

FROM node:24-trixie-slim AS node

FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends git ca-certificates ripgrep gcc libc6-dev make \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --gid 0 --home-dir /tmp/home --no-create-home --shell /usr/sbin/nologin worker \
 && mkdir -m 770 /login && chown 10001:0 /login
COPY --from=fetch /out/claude /usr/local/bin/claude

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && ln -s ../lib/node_modules/corepack/dist/corepack.js /usr/local/bin/corepack \
 && node --version && npm --version

COPY city/__init__.py /opt/city/city/__init__.py
COPY city/adapters/ /opt/city/city/adapters/
RUN chmod -R go-w /opt/city
ENV PYTHONPATH=/opt/city CITY_CLAUDE_BIN=/usr/local/bin/claude CITY_LOGIN_DIR=/login HOME=/tmp/home \
    DISABLE_AUTOUPDATER=1 DISABLE_TELEMETRY=1 CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY=1
USER 10001:0
WORKDIR /work
# -P: never put the working directory (/work, the job's repo) first on sys.path.
ENTRYPOINT ["python", "-P", "-m", "city.adapters"]
