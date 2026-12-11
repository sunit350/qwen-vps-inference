#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
source ops/database.sh
release=${1:-}
[[ $release =~ ^[0-9a-f]{40}$ && $(git rev-parse HEAD) == "$release" ]]
: "${PUBLIC_HOST:?Set PUBLIC_HOST through the approved workflow}"
[[ $PUBLIC_HOST =~ ^[a-zA-Z0-9]([a-zA-Z0-9.-]*[a-zA-Z0-9])?$ && $PUBLIC_HOST == *.* ]]
export PUBLIC_HOST
export GATEWAY_IMAGE="ai-gateway:$release"
export APP_DATABASE_NAME=${APP_DATABASE_NAME:-llm_platform}
[[ $APP_DATABASE_NAME =~ ^(llm_platform|llm_restore_[a-z0-9_]+)$ && ${#APP_DATABASE_NAME} -le 63 ]]
compose=(docker compose -f compose.yaml -f compose.production.yaml)
if [[ ${ENABLE_MONITORING:-0} == 1 ]]; then compose+=(-f compose.monitoring.yaml); fi
database=$APP_DATABASE_NAME

backup_dir=${BACKUP_DIR:-/var/backups/qwen-inference}
mkdir -p -- "$backup_dir"
backup_dir=$(realpath -- "$backup_dir")
[[ $backup_dir != "$PWD" && $backup_dir != "$PWD/"* ]]
exec 9>"$backup_dir/release.lock"
flock -n 9

pg() {
    "${compose[@]}" exec -T postgres "$@"
}

upgrade_database() {
    APP_DATABASE_NAME="$1" "${compose[@]}" run --rm --no-deps gateway python -m alembic upgrade head
    APP_DATABASE_NAME="$1" "${compose[@]}" run --rm --no-deps gateway python -m alembic check
}

query() {
    pg psql -X -w -U llm_app -d "$database" -At -v ON_ERROR_STOP=1 -c "$1"
}

require_no_pending_work() {
    local exists pending
    exists=$(query "select to_regclass('public.inference_attempts') is not null")
    if [[ $exists == t ]]; then
        pending=$(query "select exists(select 1 from inference_attempts where released_at is null)")
        [[ $pending == f ]]
    fi
    exists=$(query "select to_regclass('public.usage_events') is not null")
    if [[ $exists == t ]]; then
        pending=$(query "select exists(select 1 from usage_events where status = 'RUNNING')")
        [[ $pending == f ]]
    fi
}

backup="$backup_dir/$(date -u +%Y%m%dT%H%M%SZ)-${release:0:12}-$$.dump"
scratch="llm_rehearsal_$(date -u +%Y%m%d%H%M%S)_$$"
cutover=0
on_error() {
    local result=$?
    trap - ERR
    if ((cutover)); then
        "${compose[@]}" stop gateway || true
        printf 'Release interrupted. Gateway stopped for review. Backup path: %s\n' "$backup" >&2
    fi
    exit "$result"
}
trap on_error ERR

"${compose[@]}" config -q
pg pg_isready -U llm_app -d "$database"
"${compose[@]}" build gateway
"${compose[@]}" pull caddy qwen
caddy_image=$("${compose[@]}" config --images caddy)
docker run --rm --network none --env PUBLIC_HOST --entrypoint caddy \
    --volume "$PWD/ops/Caddyfile:/etc/caddy/Caddyfile:ro" \
    "$caddy_image" validate --config /etc/caddy/Caddyfile --adapter caddyfile
require_no_pending_work

{
    printf 'release=%s\n' "$release"
    for service in gateway qwen caddy; do
        previous=$("${compose[@]}" ps -q "$service")
        if [[ -n $previous ]]; then
            printf 'previous_%s_image=%s\n' "$service" "$(docker inspect --format '{{.Image}}' "$previous")"
        fi
    done
} > "${backup}.release-info"

cutover=1
"${compose[@]}" stop -t 330 gateway
require_no_pending_work
backup_database "$database" "$backup"
rehearse_database "$backup" "$scratch"

"${compose[@]}" up -d --no-deps qwen
backend_ready=0
for _ in {1..15}; do
    if "${compose[@]}" run --rm --no-deps gateway python -m gateway.scripts.check_readiness backend; then
        backend_ready=1
        break
    fi
    sleep 4
done
((backend_ready))
upgrade_database "$database"
"${compose[@]}" up -d --wait --wait-timeout 150 --no-deps gateway
"${compose[@]}" exec -T gateway python -m gateway.scripts.check_readiness gateway backend
"${compose[@]}" up -d --no-deps caddy
curl --silent --show-error --fail --retry 12 --retry-all-errors --retry-delay 5 --max-time 10 \
    "https://$PUBLIC_HOST/health/ready" > /dev/null
printf 'Release ready. Verified backup: %s\n' "$backup"
