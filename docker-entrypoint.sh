#!/bin/sh
# Bring the database schema up to date before starting whatever was asked for.
#
# Set RUN_MIGRATIONS=0 to skip this - useful for sidecar containers that share a
# database with the scraper, so two containers do not race on the same DDL.
set -e

if [ "${RUN_MIGRATIONS:-1}" = "1" ]; then
    echo "Running database migrations..."
    alembic upgrade head
fi

exec "$@"
