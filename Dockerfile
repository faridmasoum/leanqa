# LeanQA container image: the web panel, the API and the MCP endpoint on port 7878.
#
#   docker build -t leanqa .
#   docker run --rm -p 127.0.0.1:7878:7878 -v leanqa-data:/data leanqa
#
# Most people use docker compose instead (see docker-compose.yml and docs/docker.md).

# The official Playwright image ships Chromium and every system library it needs.
# Its version must match the Playwright Python package, otherwise the browser is not found.
ARG PLAYWRIGHT_VERSION=1.66.0

# --- Stage 1: build the web panel -------------------------------------------------
FROM node:lts-slim AS panel
WORKDIR /build/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
# vite writes the result to ../src/leanqa/web_dist (see web/vite.config.ts)
RUN mkdir -p /build/src/leanqa && npm run build

# --- Stage 2: the application ---------------------------------------------------
FROM mcr.microsoft.com/playwright/python:v${PLAYWRIGHT_VERSION}-noble
ARG PLAYWRIGHT_VERSION

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DEBIAN_FRONTEND=noninteractive

WORKDIR /opt/leanqa
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY --from=panel /build/src/leanqa/web_dist ./src/leanqa/web_dist
# Pin Playwright to the version of the base image so the bundled Chromium is the one it expects.
RUN pip install "playwright==${PLAYWRIGHT_VERSION}" . \
 && mkdir -p /data /projects \
 && chown pwuser:pwuser /data

# Settings for running inside a container. Every one can be overridden at run time.
ENV LEANQA_HOST=0.0.0.0 \
    LEANQA_PORT=7878 \
    LEANQA_HEADLESS=true \
    LEANQA_HOME=/data \
    LEANQA_PROJECTS_ROOT=/projects \
    LEANQA_OPEN_BROWSER=false

# The non-root user provided by the Playwright image.
USER pwuser
WORKDIR /data

EXPOSE 7878
VOLUME /data

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python3 -c "import os, urllib.request as u; u.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('LEANQA_PORT', '7878'), timeout=4)" || exit 1

CMD ["leanqa", "up"]
