#!/usr/bin/env bash
set -Eeuo pipefail
export LMS_IMAGE="lms-app:${GITHUB_SHA:?}"
export HTTP_PORT=8080
cp .env.template .env
cat >> .env <<'ENV'
DJANGO_SECRET_KEY=ci-only-secret-key-not-used-on-any-server-0123456789
POSTGRES_PASSWORD=ci-only-password
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
ENV
compose=(docker compose --env-file .env -f compose.production.yml)
# Called by the EXIT trap below.
# shellcheck disable=SC2329
cleanup() {
  result=$?
  if (( result != 0 )); then "${compose[@]}" logs --tail=80; fi
  "${compose[@]}" down -v
  rm -f .env
  exit "$result"
}
trap cleanup EXIT
"${compose[@]}" config --quiet
"${compose[@]}" up -d --wait --wait-timeout 180 db redis
"${compose[@]}" run --rm migrate
"${compose[@]}" up -d --wait --wait-timeout 180 web worker beat nginx
curl --fail --retry 5 --retry-connrefused http://127.0.0.1:8080/health/
curl --fail http://127.0.0.1:8080/api/docs/ > /dev/null
curl --fail http://127.0.0.1:8080/static/admin/css/base.css > /dev/null
"${compose[@]}" exec -T worker celery -A config inspect ping --timeout=10
# Simulate process failure. Docker restart policy must recover the web process.
web_container=$("${compose[@]}" ps -q web)
initial_restarts=$(docker inspect --format '{{.RestartCount}}' "$web_container")
"${compose[@]}" exec -T web python -c 'import os, signal; os.kill(int(open("/tmp/gunicorn.pid").read()), signal.SIGKILL)' || true
for ((attempt=0; attempt<30; attempt++)); do
  restarts=$(docker inspect --format '{{.RestartCount}}' "$web_container")
  if (( restarts > initial_restarts )) && curl --fail --silent http://127.0.0.1:8080/health/; then
    exit 0
  fi
  sleep 2
done
exit 1
