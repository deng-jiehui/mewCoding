# 构建时可指定内网镜像地址。业务容器不挂载本机项目与编程助手的配置。
ARG PYTHON_IMAGE=python:3.12-slim-bookworm
FROM ${PYTHON_IMAGE} AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv/mew
COPY pyproject.toml ./
COPY src/mewcode/ src/mewcode/
RUN python -m pip install --no-cache-dir ".[web]"

# 仅供 CI 验证。测试和 Git 不进入服务镜像。
FROM base AS test
RUN apt-get update && apt-get install -y --no-install-recommends git
RUN python -m pip install --no-cache-dir -e ".[dev,evaluation]"
COPY tests/ tests/
COPY config.example.yaml README.md ./
CMD ["python", "-m", "pytest", "-q", "-rs", "--tb=short"]

FROM base AS service
RUN useradd --create-home --uid 12001 mew
USER mew
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=4s --start-period=8s --retries=5 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz',timeout=2)"]
CMD ["python", "-m", "uvicorn", "mewcode.web.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--no-proxy-headers"]
