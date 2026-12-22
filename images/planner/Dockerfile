# The planner: Claude Code in tmux, served to the website by ttyd on a unix
# socket, with the city MCP server. Built and started by docker compose.
# Since 0.9.7 it has full access to the city (its code, its rootless Docker):
# the docker CLI with compose and buildx, and ssh to push the city's repo.
# Pinned downloads, each checked against its SHA-256; never `curl | bash`.

FROM python:3.13-slim AS fetch
ARG TARGETARCH
# Claude Code: the "stable" channel when pinned (downloads.claude.ai/claude-code-releases/<v>/manifest.json).
ARG CLAUDE_VERSION=2.1.332
ARG CLAUDE_SHA256=a2df1f41bb00250992926420d0063f89b127cb81abdd284dbefb80c50ff1d026
# ttyd: static build from github.com/tsl0922/ttyd/releases (SHA256SUMS). Not packaged in Debian 13.
ARG TTYD_VERSION=1.7.7
ARG TTYD_SHA256=8a217c968aba172e0dbf3f34447218dc015bc4d5e59bf51db2f2cd12b7be4f55
# The docker CLI and its plugins: the same pins as images/security/Dockerfile (bump both together).
ARG DOCKER_VERSION=29.10.1
ARG DOCKER_SHA256=061642059fa7f2ed9b2f04a327a951cff4249585cf04b2661c2a6539197c9962
ARG COMPOSE_VERSION=5.8.1
ARG COMPOSE_SHA256=cf2713394ca63900da5d00e0be12045634cea93a504e1ab2f2ae24eed7f2d359
ARG BUILDX_VERSION=0.39.1
ARG BUILDX_SHA256=903090816da68f8bc1a2ff5346dd163a5adacfce4548d003c75df42cd47a9bf4
COPY images/planner/fetch.py /fetch.py
RUN test "${TARGETARCH:-amd64}" = amd64 || { echo "only amd64 is pinned: add the arm64 hashes"; exit 1; } \
 && python /fetch.py "https://downloads.claude.ai/claude-code-releases/${CLAUDE_VERSION}/linux-x64/claude" \
        "$CLAUDE_SHA256" /out/claude \
 && python /fetch.py "https://github.com/tsl0922/ttyd/releases/download/${TTYD_VERSION}/ttyd.x86_64" \
        "$TTYD_SHA256" /out/ttyd \
 && python /fetch.py "https://download.docker.com/linux/static/stable/x86_64/docker-${DOCKER_VERSION}.tgz" \
        "$DOCKER_SHA256" /out/docker.tgz \
 && python /fetch.py "https://github.com/docker/compose/releases/download/v${COMPOSE_VERSION}/docker-compose-linux-x86_64" \
        "$COMPOSE_SHA256" /out/docker-compose \
 && python /fetch.py "https://github.com/docker/buildx/releases/download/v${BUILDX_VERSION}/buildx-v${BUILDX_VERSION}.linux-amd64" \
        "$BUILDX_SHA256" /out/docker-buildx \
 && tar xzf /out/docker.tgz -C /out docker/docker && rm /out/docker.tgz \
 && chmod 755 /out/docker/docker /out/docker-compose /out/docker-buildx

FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/opt/city \
    HOME=/home/planner \
    LANG=C.UTF-8 \
    TERM=xterm-256color \
    DISABLE_AUTOUPDATER=1 \
    DISABLE_UPDATES=1 \
    DISABLE_TELEMETRY=1 \
    DISABLE_ERROR_REPORTING=1 \
    CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY=1

# tmux for the session, git to review and merge job branches, gcc and make to
# check C code the workers wrote, ssh to push the city's repo. The user is in
# group 0, like every city container: it shares the ttyd socket with the web
# container and reaches the city's rootless Docker socket.
RUN apt-get update && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends tmux git ca-certificates less procps gcc libc6-dev make openssh-client \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --gid 0 --home-dir /home/planner --shell /bin/bash planner \
 && mkdir -p /home/planner /run/planner /etc/claude-code \
 && chown 10001:0 /home/planner /run/planner && chmod 770 /home/planner /run/planner

COPY --from=fetch /out/claude /usr/local/bin/claude
COPY --from=fetch /out/ttyd /usr/local/bin/ttyd
COPY --from=fetch /out/docker/docker /usr/local/bin/docker
COPY --from=fetch /out/docker-compose /out/docker-buildx /usr/local/lib/docker/cli-plugins/
# Claude Code's managed files: the city's settings (claude.ai login only, no
# updates, no telemetry), its only MCP server, and the planner's rules.
COPY images/planner/managed-settings.json images/planner/managed-mcp.json images/planner/CLAUDE.md /etc/claude-code/
COPY images/planner/tmux.conf /etc/tmux.conf
COPY city/__init__.py city/audits.py /opt/city/city/
COPY city/planner/ /opt/city/city/planner/
COPY city/mcp/ /opt/city/city/mcp/
# The planner user is in group 0: nothing it runs from may be group-writable,
# even under the read-only root filesystem.
RUN chmod -R go-w /etc/claude-code /etc/tmux.conf /opt/city

USER 10001:0
WORKDIR /srv/city/projects
ENTRYPOINT ["python", "-m", "city.planner"]
CMD ["start"]
