# testssl.sh: TLS settings of the public site, for the tester's website check.
# Upstream publishes moving tags only (3.2, no 3.2.x): like a base image, the
# security service rebuilds this one when the tag moves.
FROM ghcr.io/testssl/testssl.sh:3.2
USER root
RUN apk upgrade --no-cache
USER 1000:1000
