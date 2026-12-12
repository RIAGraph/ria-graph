# Hosted RIAGraph MCP server. Built and run by deploy/compose.yml; see deploy/README.md.
FROM python:3.12-slim
RUN useradd --uid 10001 --create-home rg
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY riagraph ./riagraph
RUN pip install --no-cache-dir . && rm -rf /root/.cache
USER rg
ENV PYTHONUNBUFFERED=1 RIAGRAPH_DB=/data/riagraph.duckdb RIAGRAPH_NO_AUTO_UPDATE=1 \
    RIAGRAPH_THREADS=2 RIAGRAPH_MEMORY_LIMIT=1GB RIAGRAPH_TEMP_DIR=/tmp/duckdb
EXPOSE 8095
HEALTHCHECK --interval=30s --timeout=8s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8095/health', timeout=6)"
CMD ["riagraph", "serve", "--host", "0.0.0.0", "--port", "8095"]
