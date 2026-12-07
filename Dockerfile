# Antigravity MCP Gateway container.
# Build:  docker build -t antigravity-mcp-gateway .
# Optional: --build-arg INSTALL_AGY=1 runs the official Antigravity CLI installer
# (https://antigravity.google/cli/install.sh) inside the image. The CLI still has to be
# signed in interactively once (see docs/clients and README); the gateway never handles
# Google credentials.
FROM python:3.11-slim

ARG INSTALL_AGY=0
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    AGMCP_HOST=0.0.0.0 AGMCP_PORT=8765 AGMCP_DATA_DIR=/data AGMCP_CONFIG=/config/gateway.toml

RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates curl tini \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 app \
    && mkdir -p /data /config /repos && chown app:app /data

WORKDIR /opt/gateway
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .

USER app
ENV PATH=/home/app/.local/bin:$PATH
RUN if [ "$INSTALL_AGY" = "1" ]; then curl -fsSL https://antigravity.google/cli/install.sh | bash; fi \
    && git config --global --add safe.directory '*'

EXPOSE 8765
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=3)" || exit 1
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["agmcp", "serve"]
