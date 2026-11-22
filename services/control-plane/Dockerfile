# syntax=docker/dockerfile:1
# 控制面镜像：builder 装依赖 → slim 运行层（非 root，uvicorn 8100）
# 国内镜像：pip 全程走 aliyun（含 setuptools 等构建依赖）

FROM python:3.12-slim AS builder
ENV PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/ \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY pyproject.toml ./
COPY app ./app
# [k8s] extra 必装：否则 ApisixCRDProvider 静默降级 render-only，CR 永远不会 apply
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --prefer-binary ".[k8s]"

FROM python:3.12-slim
RUN useradd --system --uid 10001 cap
WORKDIR /srv
COPY --from=builder /opt/venv /opt/venv
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1
USER 10001
EXPOSE 8100
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8100"]
