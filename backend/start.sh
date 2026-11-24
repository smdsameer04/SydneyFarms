#!/usr/bin/env sh
set -eu

case "${DATABASE_URL:-}" in
  postgres://*|postgresql://*|postgresql+psycopg://*) ;;
  *)
    echo "DATABASE_URL must point to PostgreSQL before starting the Render API." >&2
    exit 1
    ;;
esac

alembic upgrade head
python -m app.db.verify_schema
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
