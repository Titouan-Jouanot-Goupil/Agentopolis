# The planner: Claude Code in tmux, served to the website by ttyd on a unix
# socket, with the city MCP server. Built and started by docker compose.
# Pinned downloads, each checked against its SHA-256; never `curl | bash`.

FROM python:3.13-slim AS fetch
ARG TARGETARCH
# Claude Code: the "stable" channel when pinned (downloads.claude.ai/claude-code-releases/<v>/manifest.json).
ARG CLAUDE_VERSION=2.1.332
ARG CLAUDE_SHA256=a2df1f41bb00250992926420d0063f89b127cb81abdd284dbefb80c50ff1d026
# ttyd: static build from github.com/tsl0922/ttyd/releases (SHA256SUMS). Not packaged in Debian 13.
ARG TTYD_VERSION=1.7.7
ARG TTYD_SHA256=8a217c968aba172e0dbf3f34447218dc015bc4d5e59bf51db2f2cd12b7be4f55
COPY images/planner/fetch.py /fetch.py
RUN test "${TARGETARCH:-amd64}" = amd64 || { echo "only amd64 is pinned: add the arm64 hashes"; exit 1; } \
 && python /fetch.py "https://downloads.claude.ai/claude-code-releases/${CLAUDE_VERSION}/linux-x64/claude" \
        "$CLAUDE_SHA256" /out/claude \
 && python /fetch.py "https://github.com/tsl0922/ttyd/releases/download/${TTYD_VERSION}/ttyd.x86_64" \
        "$TTYD_SHA256" /out/ttyd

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
# check C code the workers wrote. The user is in
# group 0, like every city container, to share the socket with the web container.
RUN apt-get update && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends tmux git ca-certificates less procps gcc libc6-dev make \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --gid 0 --home-dir /home/planner --shell /bin/bash planner \
 && mkdir -p /home/planner /run/planner /etc/claude-code \
 && chown 10001:0 /home/planner /run/planner && chmod 770 /home/planner /run/planner

COPY --from=fetch /out/claude /usr/local/bin/claude
COPY --from=fetch /out/ttyd /usr/local/bin/ttyd
# Claude Code's managed files: the city's settings (claude.ai login only, no
# updates, no telemetry), its only MCP server, and the planner's rules.
COPY images/planner/managed-settings.json images/planner/managed-mcp.json images/planner/CLAUDE.md /etc/claude-code/
COPY images/planner/tmux.conf /etc/tmux.conf
COPY city/__init__.py /opt/city/city/__init__.py
COPY city/planner/ /opt/city/city/planner/
COPY city/mcp/ /opt/city/city/mcp/
# The planner user is in group 0: nothing it runs from may be group-writable,
# even under the read-only root filesystem.
RUN chmod -R go-w /etc/claude-code /etc/tmux.conf /opt/city

USER 10001:0
WORKDIR /srv/city/projects
ENTRYPOINT ["python", "-m", "city.planner"]
CMD ["start"]
