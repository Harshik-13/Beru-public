#!/bin/sh
set -eu

# Enforce single-worker invariant for V1 single-instance deployment
if [ "${WEB_CONCURRENCY:-1}" != "1" ]; then
    echo "ERROR: Beru V1 requires WEB_CONCURRENCY=1 (got ${WEB_CONCURRENCY})" >&2
    exit 1
fi

# Schema migrations run as a dedicated release-time job (`backend/scripts/migrate.py`),
# NOT on every application container startup.
exec uvicorn app.main:app \
    --host 0.0.0.0 \
    --port "${PORT:-8000}" \
    --workers 1 \
    --no-access-log \
    --proxy-headers \
    --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-127.0.0.1}"
