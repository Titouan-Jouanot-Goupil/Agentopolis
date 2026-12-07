# Preview builds: Node.js (npm, and corepack for pnpm and yarn) to run a
# project's install and build commands. The dispatcher starts one short-lived
# container per build (user 10001, read-only root, no capabilities, a memory
# cap, only the exported copy of the job's branch mounted).
#   docker compose --profile workers build preview
# Node and its bundled npm come from the base image: the nightly rebuild takes a
# fresh one, like every other city image.
FROM node:24-trixie-slim

RUN apt-get update && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --gid 0 --home-dir /tmp --no-create-home --shell /usr/sbin/nologin builder
ENV HOME=/tmp npm_config_cache=/tmp/.npm COREPACK_HOME=/tmp/corepack npm_config_update_notifier=false CI=1
WORKDIR /src
USER 10001:0
CMD ["node", "--version"]
