# Image for the city's own Python services: web, dispatcher, and the
# short-lived git containers the dispatcher starts (hence git and ssh).
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Security updates for the base image's Debian packages; a non-root user in
# group 0, so it can read the secret files (mode 640) mounted by rootless Docker.
RUN apt-get update && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends git openssh-client \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --gid 0 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin city

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY city ./city
RUN pip install ".[test]"
COPY tests ./tests

USER 10001:0
EXPOSE 3032
CMD ["city", "web", "--port", "3032"]
