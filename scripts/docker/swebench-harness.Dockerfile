ARG BASE_IMAGE
ARG DOCKER_CLI_IMAGE=docker.1ms.run/library/docker:29.2.1-cli@sha256:cab69e2d0a1a2ea9a1ce1060252f439e83483ae41ec09317aecb33b08a0656a5
FROM ${DOCKER_CLI_IMAGE} AS docker-cli

FROM ${BASE_IMAGE}

# 评分器安装到基础解释器，不修改任务的 testbed 虚拟环境。
RUN /opt/miniconda3/bin/python -m pip install --no-cache-dir "swebench==5.0.2" \
    && /opt/miniconda3/bin/python -m pip freeze > /opt/mew-swebench-requirements.txt

# 官方评分器通过命令行清理测试容器，只复制客户端，不启动额外服务。
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
RUN docker --version

LABEL mewcode.evaluation="swebench-harness" mewcode.swebench.version="5.0.2"
