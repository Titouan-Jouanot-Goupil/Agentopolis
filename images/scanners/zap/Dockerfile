# ZAP: a baseline (passive) scan of the live site, daily, and a full scan of the
# tester's throwaway copy, weekly. Pin bumped by hand after the 7-day cool-down.
ARG ZAP_VERSION=2.17.1
FROM zaproxy/zap-stable:${ZAP_VERSION}
USER root
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
USER 1000:1000
