# The layout check's browser (issue #22): Chromium without its window parts, driven by
# Playwright. Built by the tester when a check starts, removed after it (DISK-01).
FROM python:3.13-slim
ARG PLAYWRIGHT_VERSION=1.65.3
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browsers PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
 && pip install --no-cache-dir playwright==${PLAYWRIGHT_VERSION} \
 && playwright install --with-deps --only-shell chromium \
 && rm -rf /var/lib/apt/lists/*
ENV HOME=/tmp
USER 10003:10003
ENTRYPOINT ["python"]
