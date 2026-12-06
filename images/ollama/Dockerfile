# Ollama, CPU only: the official binary and its CPU libraries, without the
# 4 GB of CUDA and Vulkan runners the VM has no GPU for. Runs as a non-root user.
ARG OLLAMA_VERSION=0.40.21
FROM ollama/ollama:${OLLAMA_VERSION} AS src
RUN mkdir /slim && find /usr/lib/ollama -maxdepth 1 ! -type d -exec cp -a {} /slim/ \;

FROM debian:trixie-slim
RUN apt-get update && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends ca-certificates libstdc++6 \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --gid 0 --home-dir /data --no-create-home --shell /usr/sbin/nologin ollama \
 && mkdir -p /data && chown 10001:0 /data && chmod 770 /data
COPY --from=src /usr/bin/ollama /usr/bin/ollama
COPY --from=src /slim/ /usr/lib/ollama/
ENV HOME=/data OLLAMA_MODELS=/data/models OLLAMA_HOST=0.0.0.0:11434
USER 10001:0
EXPOSE 11434
ENTRYPOINT ["/usr/bin/ollama"]
CMD ["serve"]
