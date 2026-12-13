# Forge engine (`forge serve`) for the NAS.
#   docker build -t forge .
#   see deploy/nas/docker-compose.yml
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends git bash ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY harness ./harness
RUN pip install --no-cache-dir ".[server]"

# Config, memory and sessions live in /data (mount it); projects in /projects.
ENV HOME=/data FORGE_CONFIG=/data/config.yaml
VOLUME ["/data", "/projects"]
WORKDIR /projects
EXPOSE 8787
CMD ["forge", "serve", "--host", "0.0.0.0", "--port", "8787"]
