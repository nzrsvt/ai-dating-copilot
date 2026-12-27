FROM python:3.13-slim
ENV PLAYWRIGHT_BROWSERS_PATH=/browsers PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src src
# Playwright brings its own Node.js, which needs libatomic1.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && pip install --no-cache-dir . \
    && playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home app && mkdir /data && chown app /data
USER app
ENV COPILOT_HOST=0.0.0.0 COPILOT_DATA_DIR=/data
CMD ["copilot", "serve"]
