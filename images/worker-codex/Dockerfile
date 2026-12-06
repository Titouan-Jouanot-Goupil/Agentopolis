# Worker image for the codex adapter: the Codex CLI (a pinned release, its
# SHA-256 checked) and the city's adapter code (standard library only).
# Build context: the repo root.   docker compose --profile workers build
# Pick releases at least 7 days old (the city's cool-down for third-party updates).
FROM python:3.13-slim AS fetch
ARG CODEX_VERSION=0.172.0
ARG CODEX_SHA256_AMD64=a2342a8f7f68f088be30620ccfe9cb84162c93a6b56177855961cda3ed6be392
ARG CODEX_SHA256_ARM64=0b99526c185a4425fe96a2214fb7b6a6a7f7c1471883b7afbebe97e15e83e79e
ARG TARGETARCH
COPY images/worker-codex/fetch_codex.py /fetch_codex.py
RUN if [ "$TARGETARCH" = "arm64" ]; then SUM="$CODEX_SHA256_ARM64"; else SUM="$CODEX_SHA256_AMD64"; fi \
 && python /fetch_codex.py "$CODEX_VERSION" "${TARGETARCH:-amd64}" "$SUM" /codex \
 && chmod 755 /codex

FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --gid 0 --home-dir /tmp/home --no-create-home --shell /usr/sbin/nologin worker \
 && mkdir -m 770 /login && chown 10001:0 /login
COPY --from=fetch /codex /usr/local/bin/codex

COPY city/__init__.py /opt/city/city/__init__.py
COPY city/adapters/ /opt/city/city/adapters/
# /login is the worker's own volume: a new volume takes this folder's owner and mode.
ENV PYTHONPATH=/opt/city CITY_CODEX_BIN=/usr/local/bin/codex CITY_LOGIN_DIR=/login HOME=/tmp/home
USER 10001:0
WORKDIR /work
ENTRYPOINT ["python", "-m", "city.adapters"]
