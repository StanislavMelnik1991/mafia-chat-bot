#!/bin/sh
# Точка входа api-контейнера: применяем миграции и стартуем uvicorn.
set -e

alembic upgrade head

exec uvicorn app.main:app \
    --host "${API_HOST:-0.0.0.0}" \
    --port "${API_PORT:-8080}" \
    --log-level "${LOG_LEVEL:-info}"
