# fd-commitment-registry image — 承诺登记与裁决账，作为 MCP 服务在 /mcp 上。
#
# 依赖为零（stdlib sqlite3），只装 [mcp] 的 fastmcp。这一份是全会话里最便宜的镜像：
# 无 torch、无 vendor wheel、无编译步骤。
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY pyproject.toml README.md ./
COPY fd_commitment_registry ./fd_commitment_registry

RUN pip install ".[mcp]"

RUN useradd --create-home --uid 1000 appuser
USER appuser

# 账本落 /data（PVC 挂这里）。首次启动 sqlite 自动建表。
VOLUME ["/data"]
ENV COMMITMENT_REGISTRY_DB=/data/commitment-registry.db

EXPOSE 8330
CMD ["commitment-registry-mcp", "--transport", "http", "--host", "0.0.0.0", "--port", "8330"]
