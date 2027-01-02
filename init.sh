#!/usr/bin/env bash
# Prepares a checkout of MAGI: creates .env with random secrets. Starts nothing.
# An existing .env is never changed. deploy/install.sh uses this for the same step.
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: ./init.sh [options]
  --quiet  do not print the next steps (used by deploy/install.sh)
  --help   show this help
USAGE
}

die() {
    echo "error: $*" >&2
    exit 1
}

quiet=0
while [ $# -gt 0 ]; do
    case "$1" in
        --quiet) quiet=1 ;;
        --help | -h) usage; exit 0 ;;
        *) usage >&2; die "unknown option: $1" ;;
    esac
    shift
done

cd "$(dirname "${BASH_SOURCE[0]}")"

random_hex() {
    if command -v openssl >/dev/null 2>&1; then
        openssl rand -hex "$1"
    else
        head -c "$1" /dev/urandom | od -An -v -tx1 | tr -d ' \n'
    fi
}

if [ -e .env ]; then
    [ -f .env ] || die ".env exists and is not a file"
    echo ".env already exists: kept as it is."
    # Not under Git Bash, whose permission bits do not say who can read a file.
    case "$(uname -s)" in
        MINGW* | MSYS*) ;;
        *)
            if [ -n "$(find -L .env -prune \( -perm -040 -o -perm -004 \))" ]; then
                echo "warning: .env holds secrets and other users can read it: chmod 600 .env" >&2
            fi
            ;;
    esac
    if grep -Eq '^(POSTGRES_PASSWORD=(CHANGE_ME)?|MAGI_SECRET_KEY=)[[:space:]]*$' .env; then
        die "set POSTGRES_PASSWORD and MAGI_SECRET_KEY in .env first"
    fi
else
    [ -f env.example ] || die "env.example is missing: run this from a complete checkout"
    for engine in docker podman; do
        if command -v "$engine" >/dev/null 2>&1 && "$engine" volume inspect magi_magi-db >/dev/null 2>&1; then
            die "a MAGI database volume exists but .env does not. Restore the previous .env: new secrets cannot open the old data."
        fi
    done
    db_password=$(random_hex 24)
    secret_key=$(random_hex 48)
    [ ${#db_password} -eq 48 ] && [ ${#secret_key} -eq 96 ] || die "could not generate random secrets"
    umask 077
    trap 'rm -f .env.tmp' EXIT
    while IFS= read -r line || [ -n "$line" ]; do
        line=${line%$'\r'}
        case "$line" in
            POSTGRES_PASSWORD=*) line="POSTGRES_PASSWORD=$db_password" ;;
            DATABASE_URL=*) line=${line/CHANGE_ME/$db_password} ;;
            MAGI_SECRET_KEY=) line="MAGI_SECRET_KEY=$secret_key" ;;
        esac
        printf '%s\n' "$line"
    done <env.example >.env.tmp
    mv .env.tmp .env
    chmod 600 .env 2>/dev/null || echo "warning: could not restrict the permissions of .env" >&2
    echo ".env created with new random secrets. Keep a copy somewhere safe."
fi

[ "$quiet" -eq 0 ] || exit 0

port=$(sed -n 's/^MAGI_WEB_PORT=//p' .env | tail -n 1 | tr -d '\r"'"'")
cat <<NEXT

Next, start MAGI:
  docker compose up -d --build      (or: podman compose up -d --build)
Then open http://localhost:${port:-8080}
NEXT
