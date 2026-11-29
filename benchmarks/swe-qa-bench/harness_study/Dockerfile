FROM node:24-bookworm-slim AS node
FROM ghcr.io/astral-sh/uv:0.9.17 AS uv
FROM ubuntu:24.04
COPY --from=node /usr/local /usr/local
COPY --from=uv /uv /usr/local/bin/uv
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 PATH=/opt/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin PYTHONPATH=/opt
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git ripgrep bash python3 python3-venv build-essential unzip bubblewrap socat passwd && rm -rf /var/lib/apt/lists/* && python3 -m venv /opt/venv && useradd -m -s /bin/bash study
COPY candidate.tgz /tmp/candidate.tgz
RUN npm install -g /tmp/candidate.tgz && rm /tmp/candidate.tgz && zg --version
COPY harness_study /opt/harness_study
ARG HARNESS
RUN python -c "import importlib; importlib.import_module('harness_study.' + '$HARNESS').install()"
RUN mkdir -p /app /out && chown study:study /app /out
USER study
ENV HOME=/home/study
WORKDIR /app
