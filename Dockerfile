# Stage 1: Build React + Vite + TypeScript frontend
FROM node:22-alpine AS frontend-builder
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --ignore-scripts
COPY frontend/index.html frontend/vite.config.ts frontend/tsconfig.json ./
COPY frontend/src ./src
RUN npm run build

# Stage 2: Production FastAPI runtime (non-root, single worker)
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/backend \
    WEB_CONCURRENCY=1 \
    PORT=8000 \
    TELEGRAM_ENABLED=false \
    DB_ECHO=false

WORKDIR /app

# Create unprivileged runtime user
RUN groupadd --system beru && useradd --system --gid beru --create-home --home-dir /home/beru beru

# Install Python package dependencies
COPY pyproject.toml README.md ./
COPY backend/app ./backend/app
RUN pip install . && rm -rf /root/.cache

# Copy migrations, alembic config, management/migration/entrypoint scripts
COPY alembic.ini ./
COPY migrations ./migrations
COPY backend/scripts/manage_pilot_user.py ./backend/scripts/manage_pilot_user.py
COPY backend/scripts/migrate.py ./backend/scripts/migrate.py
COPY backend/scripts/docker-entrypoint.sh ./backend/scripts/docker-entrypoint.sh
RUN chmod +x /app/backend/scripts/docker-entrypoint.sh

# Copy built frontend static assets
COPY --from=frontend-builder /build/frontend/dist ./frontend/dist

RUN chown -R beru:beru /app
USER beru

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:' + __import__('os').environ.get('PORT', '8000') + '/health', timeout=3)" || exit 1

ENTRYPOINT ["/app/backend/scripts/docker-entrypoint.sh"]
