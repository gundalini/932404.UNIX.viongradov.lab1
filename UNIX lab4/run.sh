#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd "$(dirname "$0")" && pwd)
cd "$SCRIPT_DIR"

if docker compose version >/dev/null 2>&1; then
    compose() { docker compose "$@"; }
elif command -v docker-compose >/dev/null 2>&1; then
    compose() { docker-compose "$@"; }
else
    echo "Error: docker compose is not available" >&2
    exit 1
fi

usage() {
    cat <<EOF
Usage: $0 <command> [args]

Commands:
  start [API_REPLICAS] [WORKER_REPLICAS]   build and start the service (default: 2 api, 2 worker)
  stop                                     stop and remove containers
  status                                   show container status
  logs [SERVICE...]                        follow container logs
  clean                                    stop, remove project images and network
EOF
}

case "${1:-}" in
    start)
        api_replicas=${2:-2}
        worker_replicas=${3:-2}
        case "$api_replicas" in
            ''|*[!0-9]*) echo "API_REPLICAS must be a positive integer" >&2; usage; exit 1 ;;
        esac
        case "$worker_replicas" in
            ''|*[!0-9]*) echo "WORKER_REPLICAS must be a positive integer" >&2; usage; exit 1 ;;
        esac
        if [ "$api_replicas" -lt 1 ] || [ "$worker_replicas" -lt 1 ]; then
            echo "Replica counts must be at least 1" >&2
            exit 1
        fi
        compose up -d --build --remove-orphans \
            --scale api="$api_replicas" \
            --scale worker="$worker_replicas"
        compose ps
        echo "Service is starting on http://127.0.0.1:${LAB4_PORT:-8080}"
        ;;
    stop)
        compose down --remove-orphans
        ;;
    status)
        compose ps
        ;;
    logs)
        shift
        compose logs -f --tail=100 "$@"
        ;;
    clean)
        compose down --remove-orphans --rmi local --volumes
        ;;
    *)
        usage
        exit 1
        ;;
esac
