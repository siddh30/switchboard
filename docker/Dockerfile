# The sandbox the coding harnesses run in. They see only the task folder.
FROM node:26-bookworm-slim
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
      git ripgrep openssh-client ca-certificates python3 python3-pytest curl poppler-utils >/dev/null \
 && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
RUN npm install --silent --global opencode-ai@1.19.6 @openai/codex@0.180.0
ENV UV_TOOL_DIR=/opt/uv-tools UV_TOOL_BIN_DIR=/usr/local/bin UV_PYTHON_INSTALL_DIR=/opt/uv-python
RUN uv tool install -q openhands==1.16.0 --python 3.12 --with authlib && chmod -R a+rX /opt
RUN git config --system --add safe.directory '*'
WORKDIR /work
