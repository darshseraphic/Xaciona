#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/../.."
root=$(pwd -P)
state=deployment-state
marker=$state/compose-install-unix
keys='postgres-data xaciona-data admin-secret migrator-secret app-secret server-tls ca-public'
fail() { printf '%s\n' "$*" >&2; exit 1; }
case "$root" in *'
'*) fail 'Unsupported newline in installation path.' ;; esac
[ ! -L "$state" ] && [ ! -L "$marker" ] || fail 'Installation state must not be a symbolic link.'
[ ! -e "$state/compose-install.json" ] || fail 'This installation has Windows-managed state. Use its original setup procedure.'
docker compose version --short >/dev/null
docker info --format '{{.ServerVersion}}' >/dev/null
configured=${XACIONA_PROJECT_NAME:-}
[ -n "$configured" ] || configured=${COMPOSE_PROJECT_NAME:-}
if [ -z "$configured" ] && [ -f .env ]; then
    configured=$(sed -n 's/^ *\(XACIONA_PROJECT_NAME\|COMPOSE_PROJECT_NAME\) *= *\([a-z0-9][a-z0-9_-]*\) *$/\2/p' .env | tail -n 1)
fi
if [ -f "$marker" ]; then
    project=$(sed -n 's/^project=//p' "$marker")
    saved_root=$(sed -n 's/^root=//p' "$marker")
    [ "$saved_root" = "$root" ] || fail 'Installation marker belongs to another directory.'
    [ -z "$configured" ] || [ "$configured" = "$project" ] || fail 'Compose project conflicts with installation marker.'
else
    project=$configured
    if [ -z "$project" ]; then
        existing=$(docker volume ls --format '{{.Name}}')
        containers=$(docker ps -aq --filter 'label=com.docker.compose.project=xaciona')
        if printf '%s\n' "$existing" | grep -Fxq 'xaciona_postgres-data' || [ -n "$containers" ]; then
            project=xaciona
        else
            project=xaciona-$(od -An -N 16 -tx1 /dev/urandom | tr -d ' \n')
        fi
    fi
fi
case "$project" in ''|*[!a-z0-9_-]*|[-_]*) fail 'Invalid Compose project name.' ;; esac
inventory() {
    all=$(docker volume ls --format '{{.Name}}') || fail 'Cannot inspect Docker volumes.'
    for key in $keys; do
        name=${project}_$key
        if printf '%s\n' "$all" | grep -Fxq "$name"; then
            owner=$(docker volume inspect --format '{{index .Labels "com.docker.compose.project"}}' "$name") || fail "Cannot inspect $name."
            volume=$(docker volume inspect --format '{{index .Labels "com.docker.compose.volume"}}' "$name") || fail "Cannot inspect $name."
            [ "$owner" = "$project" ] && [ "$volume" = "$key" ] || fail "Conflicting volume $name."
            created=$(docker volume inspect --format '{{.CreatedAt}}' "$name") || fail "Cannot inspect $name."
            [ -n "$created" ] || fail "Missing identity for $name."
            printf '%s|%s\n' "$key" "$created"
        fi
    done
}
check_containers() {
    ids=$(docker ps -aq --filter "label=com.docker.compose.project=$project")
    for id in $ids; do
        dir=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$id")
        [ "$dir" = "$root" ] || fail 'Compose containers belong to another installation directory.'
    done
}
current=$(inventory)
check_containers
if [ -f "$marker" ]; then
    while IFS= read -r line; do
        case "$line" in
            volume=*) printf '%s\n' "$current" | grep -Fxq "${line#volume=}" ||
                fail 'A recorded volume is missing or changed. Restore matching volumes.' ;;
        esac
    done < "$marker"
    phase=$(sed -n 's/^phase=//p' "$marker")
    count=$(printf '%s\n' "$current" | grep -c . || true)
    if [ "$phase" = ready ] || printf '%s\n' "$current" | grep -q '^postgres-data|'; then
        [ "$count" -eq 7 ] || fail 'Incomplete PostgreSQL installation. Restore matching volumes.'
    fi
    [ "$phase" = ready ] || [ "$phase" = initializing ] || fail 'Invalid installation marker.'
else
    if [ -n "$current" ] || [ -n "$(docker ps -aq --filter "label=com.docker.compose.project=$project")" ]; then
        count=$(printf '%s\n' "$current" | grep -c . || true)
        ids=$(docker ps -aq --filter "label=com.docker.compose.project=$project")
        [ "$count" -eq 7 ] && [ -n "$ids" ] || fail 'Existing resources lack a verifiable installation marker.'
        # Existing containers have already been checked against this directory.
    fi
fi
mkdir -p "$state"
temp=$(mktemp "$state/.compose-install.XXXXXX")
trap 'rm -f "$temp"' EXIT HUP INT TERM
record() {
    {
        printf 'project=%s\nroot=%s\nphase=%s\n' "$project" "$root" "$1"
        printf '%s\n' "$current" | while IFS= read -r line; do
            [ -z "$line" ] || printf 'volume=%s\n' "$line"
        done
    } > "$temp"
    mv "$temp" "$marker"
    temp=$(mktemp "$state/.compose-install.XXXXXX")
}
# Use only the repository's reviewed Compose file and private named volumes.
docker compose -f compose.yaml -p "$project" config --quiet
record initializing
if docker compose -f compose.yaml -p "$project" up --build -d --wait --wait-timeout 240; then
    result=0
else
    result=1
fi
current=$(inventory)
check_containers
count=$(printf '%s\n' "$current" | grep -c . || true)
if [ "$result" -ne 0 ] || [ "$count" -ne 7 ]; then
    record initializing
    fail 'Deployment did not complete. Preserve volumes and inspect Compose logs.'
fi
record ready
printf 'PostgreSQL installation %s is ready. Use docker compose -f compose.yaml -p %s for administration.\n' "$project" "$project"
