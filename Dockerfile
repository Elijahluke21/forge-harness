# Forge engine (`forge serve`) and the Jarvis web app, for the NAS.
#   docker build -t forge .
#   see deploy/nas/docker-compose.yml

# 1. Build the web app
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json web/.npmrc ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build   # writes ../harness/web

# 2. The engine
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git bash ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml ./
COPY harness ./harness
COPY --from=web /harness/web ./harness/web
RUN pip install --no-cache-dir ".[server]"

# Config, memory and sessions live in /data (mount it); projects in /projects.
ENV HOME=/data FORGE_CONFIG=/data/config.yaml
VOLUME ["/data", "/projects"]
WORKDIR /projects
EXPOSE 8787
CMD ["forge", "serve", "--host", "0.0.0.0", "--port", "8787"]
