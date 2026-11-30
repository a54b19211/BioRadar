#!/bin/sh
# Acceptance helper.
#   scripts/radar.sh run <python module> [args...]   run `python -m <module>` with the service environment
#   scripts/radar.sh get '<path>'                    GET http://127.0.0.1:18100<path> as the built-in admin
#   scripts/radar.sh post '<path>' '<json>'          the same with POST and the JSON as the request body
#   scripts/radar.sh biocheck <file>                 POST the file to BioCheck /v4/card and print the answer
# The credentials come from ~/.config/bioradar/radar.env; they are never printed or put on a command line.
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
BASE=http://127.0.0.1:18100
cd "$ROOT"
set -a
. "$HOME/.config/bioradar/radar.env"
set +a

case "${1:-}" in
run)
    [ $# -ge 2 ] || { echo "usage: radar.sh run <module> [args...]" >&2; exit 2; }
    shift
    module=$1
    shift
    PYTHONPATH=services exec .venv/bin/python -m "$module" "$@"
    ;;
get | post)
    method=$1
    case "$method" in
    get) want=2 ;;
    post) want=3 ;;
    esac
    [ $# -eq "$want" ] || { echo "usage: radar.sh get '<path>' | post '<path>' '<json>'" >&2; exit 2; }
    : "${BIORADAR_DEV_CREDENTIAL:?BIORADAR_DEV_CREDENTIAL is not set}"
    jar=$(mktemp)
    trap 'rm -f "$jar"' EXIT INT TERM
    printf '%s' "$BIORADAR_DEV_CREDENTIAL" | sed 's/\\/\\\\/g; s/"/\\"/g' |
        { printf '{"name":"admin","credential":"'; cat; printf '"}'; } |
        curl -s -f -o /dev/null -c "$jar" -X POST -H 'Content-Type: application/json' \
            --data @- "$BASE/api/session" || { echo "login failed" >&2; exit 1; }
    out=$(mktemp)
    trap 'rm -f "$jar" "$out"' EXIT INT TERM
    if [ "$method" = post ]; then
        code=$(printf '%s' "$3" | curl -s -o "$out" -w '%{http_code}' -b "$jar" -X POST \
            -H 'Content-Type: application/json' --data-binary @- "$BASE$2") || { echo "request failed: $2" >&2; exit 1; }
    else
        code=$(curl -s -o "$out" -w '%{http_code}' -b "$jar" "$BASE$2") || { echo "request failed: $2" >&2; exit 1; }
    fi
    cat "$out"
    [ "$code" -lt 400 ] || { echo "http $code: $2" >&2; exit 1; }
    ;;
biocheck)
    [ $# -eq 2 ] && [ -f "$2" ] || { echo "usage: radar.sh biocheck <file>" >&2; exit 2; }
    : "${BIORADAR_BIOCHECK_URL:?BIORADAR_BIOCHECK_URL is not set}"
    : "${BIORADAR_BIOCHECK_TOKEN:?BIORADAR_BIOCHECK_TOKEN is not set}"
    out=$(mktemp)
    conf=$(mktemp)
    trap 'rm -f "$out" "$conf"' EXIT INT TERM
    printf 'header = "Authorization: Bearer %s"\n' "$BIORADAR_BIOCHECK_TOKEN" >"$conf"
    code=$(curl -s -o "$out" -w '%{http_code}' -K "$conf" -X POST -H 'Content-Type: application/json' \
        --data-binary @"$2" "${BIORADAR_BIOCHECK_URL%/}/v4/card") || { echo "request failed: biocheck" >&2; exit 1; }
    cat "$out"
    [ "$code" -lt 400 ] || { echo "http $code: biocheck" >&2; exit 1; }
    ;;
*)
    echo "usage: radar.sh run <module> [args...] | get '<path>' | post '<path>' '<json>' | biocheck <file>" >&2
    exit 2
    ;;
esac
