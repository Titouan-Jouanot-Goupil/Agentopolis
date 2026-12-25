# Image for the city's own Python services: web, dispatcher, and the
# short-lived git containers the dispatcher starts (hence git and ssh).
FROM python:3.13-slim AS base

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

# The commit the image is built from, for the website (city/version.py). Only
# this throwaway stage sees the repository's .git; the image gets one small file.
FROM base AS version
COPY . /src
RUN cd /src && if git rev-parse --verify -q HEAD >/dev/null 2>&1; then \
      changes=false; [ -z "$(git status --porcelain --untracked-files=no)" ] || changes=true; \
      git log -1 --format="{\"commit\": \"%h\", \"date\": \"%cs\", \"changes\": $changes}" HEAD > /build.json; \
    else echo '{}' > /build.json; fi \
 && python3 city/news.py /src > /news.json

FROM base
# pip takes only releases at least 7 days old; a patch run for a Critical fix sets it empty.
ARG PIP_UPLOADED_PRIOR_TO=P7D
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY city ./city
RUN if [ -n "$PIP_UPLOADED_PRIOR_TO" ]; then export PIP_UPLOADED_PRIOR_TO; else unset PIP_UPLOADED_PRIOR_TO; fi \
 && pip install ".[test]"
# One copy of the code: the tests, `docker compose exec` and the services all use the installed
# one, so a file missing from the package fails the suite instead of the live site.
RUN rm -rf city && ln -s "$(cd / && python -c 'import city, os; print(os.path.dirname(city.__file__))')" city
COPY tests ./tests
COPY --from=version /build.json /news.json /app/
ENV CITY_BUILD_INFO=/app/build.json CITY_NEWS=/app/news.json

USER 10001:0
EXPOSE 3032
CMD ["city", "web", "--port", "3032"]
