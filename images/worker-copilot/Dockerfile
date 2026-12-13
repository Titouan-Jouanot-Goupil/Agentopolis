# Worker image for the copilot adapter: the GitHub Copilot CLI (npm package
# @github/copilot, pinned in package.json; `npm ci` checks every package's SHA-512
# against package-lock.json), git, ripgrep, a C toolchain, Node.js and npm, and the
# city's adapter code (standard library only).
# Build context: the repo root.   docker compose --profile workers build worker-copilot
# Pick releases at least 7 days old (the city's cool-down for third-party updates);
# to bump: change the version in package.json, regenerate package-lock.json
# (npm install --package-lock-only --ignore-scripts) and COPILOT_VERSION below.
FROM node:24-trixie-slim AS fetch
ARG COPILOT_VERSION=1.0.121
WORKDIR /opt/copilot
COPY images/worker-copilot/package.json images/worker-copilot/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund \
 && node_modules/.bin/copilot --version | grep -q "$COPILOT_VERSION"

FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends git ca-certificates ripgrep gcc libc6-dev make \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --gid 0 --home-dir /tmp/home --no-create-home --shell /usr/sbin/nologin worker \
 && mkdir -m 770 /login && chown 10001:0 /login

COPY --from=fetch /usr/local/bin/node /usr/local/bin/node
COPY --from=fetch /usr/local/lib/node_modules /usr/local/lib/node_modules
COPY --from=fetch /opt/copilot /opt/copilot
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && ln -s ../lib/node_modules/corepack/dist/corepack.js /usr/local/bin/corepack \
 && ln -s /opt/copilot/node_modules/.bin/copilot /usr/local/bin/copilot \
 && node --version && npm --version && copilot --version

# The npm loader unpacks the CLI (with a native addon) into $XDG_CACHE_HOME/copilot/pkg on
# first use. Job containers mount /tmp noexec, so unpack it here, into the read-only image.
ENV XDG_CACHE_HOME=/opt/copilot-cache
RUN mkdir -p /opt/copilot-cache && HOME=/tmp copilot help config >/dev/null && ls /opt/copilot-cache/copilot/pkg

COPY city/__init__.py /opt/city/city/__init__.py
COPY city/adapters/ /opt/city/city/adapters/
# The worker user is in group 0: nothing it runs may be group-writable.
RUN chmod -R go-w /opt/city /opt/copilot /opt/copilot-cache
# /login is the worker's own volume, used as COPILOT_HOME (its OAuth token is a file there).
ENV PYTHONPATH=/opt/city CITY_COPILOT_BIN=/usr/local/bin/copilot CITY_LOGIN_DIR=/login HOME=/tmp/home
USER 10001:0
WORKDIR /work
# -P: never put the working directory (/work, the job's repo) first on sys.path, or a
# project that has its own city/ package (the city's own repo) would replace the adapters.
ENTRYPOINT ["python", "-P", "-m", "city.adapters"]
