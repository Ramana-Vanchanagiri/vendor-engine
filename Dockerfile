FROM python:3.12-slim
# INSTALL_BROWSER=1 adds Playwright + Chromium (needs >= 2 GB RAM on the host). Default: plain HTTP crawling only.
ARG INSTALL_BROWSER=0
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
WORKDIR /app
COPY pyproject.toml README.md alembic.ini ./
COPY src ./src
COPY config ./config
COPY alembic ./alembic
# Editable install keeps config/ resolvable relative to the source tree.
RUN pip install -e . \
 && if [ "$INSTALL_BROWSER" = "1" ]; then pip install -e ".[browser]" && playwright install --with-deps chromium \
    && chmod -R a+rX /ms-playwright; fi
RUN useradd -m app && mkdir -p /app/exports && chown -R app /app
USER app
CMD ["vendor-engine", "--help"]
