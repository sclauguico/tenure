#!/bin/sh
# API on :8110 plus two workers, all on the scripted backend. Ctrl-C stops everything.
export SCRIPTED_LATENCY=${SCRIPTED_LATENCY:-1.2}
export ADMIN_TOKEN=${ADMIN_TOKEN:-local-admin}
trap 'kill 0' INT TERM
uv run uvicorn tenure.api:app --port 8110 --log-level warning &
uv run tenure worker &
uv run tenure worker &
wait
