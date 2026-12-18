#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

sha=${1:?Pass the tested commit SHA}
[[ $sha =~ ^[0-9a-f]{40}$ ]] || exit 2
root=/srv/lms
release="$root/releases/$sha"
cd "$release"
exec 9>"$root/deploy.lock"
flock -w 600 9
test -s .env
chmod 600 .env
export LMS_IMAGE="lms-app:$sha"
compose=(docker compose --project-name lms-production --env-file .env -f compose.production.yml)
"${compose[@]}" config --quiet
gzip -dc image.tar.gz | docker image load
"${compose[@]}" up -d --wait --wait-timeout 180 db redis
# Keep a pre-migration backup. Never reverse migrations automatically.
# Expand database credentials inside the container, not on the host.
# shellcheck disable=SC2016
"${compose[@]}" exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' \
  | gzip > "$root/backup-before-$sha.sql.gz"
"${compose[@]}" run --rm migrate
"${compose[@]}" up -d --wait --wait-timeout 180 web worker beat
# Recreate Nginx after web to refresh its upstream container IP.
"${compose[@]}" up -d --force-recreate --wait --wait-timeout 120 nginx
"${compose[@]}" exec -T worker celery -A config inspect ping --timeout=10
"${compose[@]}" exec -T nginx wget -q -O /dev/null http://127.0.0.1/health/
ln -sfn "$release" "$root/current"
# Keep the server copy private and make the active image easy to inspect.
printf '%s\n' "$LMS_IMAGE" > "$root/current-image"
rm -f image.tar.gz
printf 'Deployed %s\n' "$sha"
