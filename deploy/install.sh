#!/usr/bin/env bash
# Installs or restarts MAGI with HTTPS on Docker or Podman. Safe to run again.
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: deploy/install.sh [options]
  --engine docker|podman  container engine (default: the first one that works)
  --host NAME             host name or address in the certificate (default: this machine)
  --https-port PORT       published HTTPS port (default 8443)
  --http-port PORT        published HTTP port, redirects to HTTPS (default 8080)
  --no-start              prepare .env and the certificate only
  --yes                   never ask questions
  --help                  show this help
USAGE
}

die() {
    echo "error: $*" >&2
    exit 1
}

engine="" host="" https_port="" http_port="" start=1 ask=1
while [ $# -gt 0 ]; do
    case "$1" in
        --engine) [ $# -ge 2 ] || die "$1 needs a value"; engine=$2; shift ;;
        --host) [ $# -ge 2 ] || die "$1 needs a value"; host=$2; shift ;;
        --https-port) [ $# -ge 2 ] || die "$1 needs a value"; https_port=$2; shift ;;
        --http-port) [ $# -ge 2 ] || die "$1 needs a value"; http_port=$2; shift ;;
        --no-start) start=0 ;;
        --yes) ask=0 ;;
        --help | -h) usage; exit 0 ;;
        *) usage >&2; die "unknown option: $1" ;;
    esac
    shift
done
case "$engine" in
    "" | docker | podman) ;;
    *) die "--engine must be docker or podman" ;;
esac

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# --- engine -----------------------------------------------------------------
compose=()
cli=""
problem="neither 'docker compose' nor 'podman compose' / 'podman-compose' was found"
for candidate in ${engine:-docker podman}; do
    command -v "$candidate" >/dev/null 2>&1 || continue
    if "$candidate" compose version >/dev/null 2>&1; then
        found=("$candidate" compose)
    elif [ "$candidate" = podman ] && command -v podman-compose >/dev/null 2>&1; then
        found=(podman-compose)
    else
        continue
    fi
    if ! "$candidate" info >/dev/null 2>&1; then
        problem="$candidate is installed but not reachable (is the daemon or machine running, and may this user use it?)"
        continue
    fi
    cli=$candidate
    compose=("${found[@]}")
    break
done
[ -n "$cli" ] || die "$problem"
compose+=(-f compose.yaml -f deploy/compose.tls.yml)

# --- settings ---------------------------------------------------------------
# Value of a non-secret setting in .env, empty when unset.
setting() {
    [ -f .env ] || return 0
    sed -n "s/^$1=//p" .env | tail -n 1 | tr -d '\r"'"'"
}
pick() {
    local value
    for value in "$@"; do
        if [ -n "$value" ]; then
            printf '%s' "$value"
            return 0
        fi
    done
}

flags="$host$https_port$http_port"
host=$(pick "$host" "$(setting MAGI_TLS_HOST)" "$(hostname)")
https_port=$(pick "$https_port" "${MAGI_HTTPS_PORT:-}" "$(setting MAGI_HTTPS_PORT)" 8443)
http_port=$(pick "$http_port" "${MAGI_WEB_PORT:-}" "$(setting MAGI_WEB_PORT)" 8080)
bind=$(pick "${MAGI_WEB_BIND:-}" "$(setting MAGI_WEB_BIND)" 0.0.0.0)

[[ $host =~ ^[A-Za-z0-9._:-]+$ ]] || die "invalid host name: $host"
for port in "$https_port" "$http_port"; do
    [[ $port =~ ^[0-9]+$ ]] && [ "$port" -ge 1 ] && [ "$port" -le 65535 ] || die "invalid port: $port"
done
[ "$https_port" != "$http_port" ] || die "the HTTP and HTTPS ports must differ"
export MAGI_HTTPS_PORT=$https_port MAGI_WEB_PORT=$http_port MAGI_WEB_BIND=$bind

# --- .env -------------------------------------------------------------------
# The file and its secrets come from init.sh, so there is one way to make them.
new_env=0
[ -e .env ] || new_env=1
bash ./init.sh --quiet
if [ "$new_env" -eq 1 ]; then
    printf '\n# Written by the install script.\nMAGI_TLS_HOST=%s\nMAGI_HTTPS_PORT=%s\nMAGI_WEB_PORT=%s\n' \
        "$host" "$https_port" "$http_port" >>.env
elif [ -n "$flags" ]; then
    echo "Options given apply to this run only: to keep them set MAGI_TLS_HOST,"
    echo "MAGI_HTTPS_PORT and MAGI_WEB_PORT in .env."
fi

if [ "$start" -eq 1 ]; then
    "${compose[@]}" build
fi

# --- certificate ------------------------------------------------------------
certs=deploy/certs
mkdir -p "$certs"
# The directory is private; the files are readable so that the unprivileged user of
# the web container can open them through the mount.
chmod 700 "$certs"

make_certificate() {
    local san name out
    if [[ $host =~ ^[0-9]+(\.[0-9]+){3}$ || $host == *:* ]]; then
        name="IP:$host"
    else
        name="DNS:$host"
    fi
    san="$name,DNS:localhost,IP:127.0.0.1"
    if command -v openssl >/dev/null 2>&1; then
        openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 825 \
            -subj /CN=MAGI -addext "subjectAltName=$san" -addext extendedKeyUsage=serverAuth \
            -keyout "$certs/magi.key" -out "$certs/magi.crt" 2>/dev/null
        return
    fi
    # No openssl here: use the one in the backend image.
    if [ "$start" -eq 0 ]; then
        "${compose[@]}" build api
    fi
    # shellcheck disable=SC2016
    out=$("$cli" run --rm -e "MAGI_SAN=$san" --entrypoint sh magi-backend:local -c \
        'openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 825 -subj /CN=MAGI -addext subjectAltName=$MAGI_SAN -addext extendedKeyUsage=serverAuth -keyout /tmp/k -out /tmp/c 2>/dev/null && cat /tmp/c /tmp/k')
    printf '%s\n' "$out" | sed -n '/BEGIN CERTIFICATE/,/END CERTIFICATE/p' >"$certs/magi.crt"
    printf '%s\n' "$out" | sed -n '/BEGIN .*PRIVATE KEY/,/END .*PRIVATE KEY/p' >"$certs/magi.key"
    [ -s "$certs/magi.crt" ] && [ -s "$certs/magi.key" ]
}

if [ -f "$certs/magi.crt" ] && [ -f "$certs/magi.key" ]; then
    echo "Certificate found in $certs: kept."
elif [ -e "$certs/magi.crt" ] || [ -e "$certs/magi.key" ]; then
    die "$certs must hold both magi.crt and magi.key (remove what is there to generate a new pair)"
else
    make_certificate || die "could not generate the certificate"
    echo "Self-signed certificate for $host created in $certs."
fi
chmod 644 "$certs/magi.crt" "$certs/magi.key"

admin="${compose[*]} exec api python -m magi.cli create-admin --username admin"
if [ "$start" -eq 0 ]; then
    echo "Prepared. Run the script again without --no-start to start MAGI."
    exit 0
fi

# --- start ------------------------------------------------------------------
# The web application is started last: with no account, its first visitor becomes
# administrator. The API comes first (with the database and the migrations), on loopback.
MAGI_API_BIND=127.0.0.1 "${compose[@]}" up -d api

# "needed" while there is no user, "done" afterwards.
first_run() {
    "${compose[@]}" exec -T api python -c "import json,urllib.request as u;print('needed' if json.load(u.urlopen('http://127.0.0.1:8000/api/v1/auth/bootstrap',timeout=5))['needed'] else 'done')" 2>/dev/null | tr -d '\r'
}

echo "Waiting for the API to answer..."
state=""
for _ in $(seq 1 100); do
    state=$(first_run) || state=""
    case "$state" in needed | done) break ;; esac
    sleep 3
done
case "$state" in
    needed | done) ;;
    *) die "the API did not become healthy; see: ${compose[*]} logs" ;;
esac

if [ "$state" = needed ]; then
    # Left running by an earlier run, it would already be open to anybody.
    "${compose[@]}" stop web >/dev/null 2>&1 || true
    if [ "$ask" -eq 1 ] && [ -t 0 ]; then
        echo "MAGI has no administrator yet."
        read -r -p "Create it now? [y/N] " answer || answer=""
        if [[ $answer =~ ^[Yy] ]]; then
            "${compose[@]}" exec api python -m magi.cli create-admin --username admin ||
                die "the administrator was not created and the web application was not started: run the script again"
            state='done'
        fi
    fi
fi

"${compose[@]}" up -d
# Picks up a replaced certificate and the new address of a recreated API container.
"${compose[@]}" restart web

echo "Waiting for MAGI to answer..."
healthy=0
for _ in $(seq 1 100); do
    if "${compose[@]}" exec -T web curl -fsk -o /dev/null https://127.0.0.1:8443/health >/dev/null 2>&1; then
        healthy=1
        break
    fi
    sleep 3
done
[ "$healthy" -eq 1 ] || die "MAGI did not become healthy; see: ${compose[*]} logs"

url_host=$host
if [[ $host == *:* ]]; then url_host="[$host]"; fi
cat <<DONE

MAGI is running at https://$url_host:$https_port

The certificate is self-signed, so the browser warns about it. To use your own, replace
deploy/certs/magi.crt (full chain) and deploy/certs/magi.key, then run this script again.
DONE

if [ "$state" = needed ]; then
    cat >&2 <<WARNING

!!! WARNING: MAGI HAS NO ADMINISTRATOR !!!
Whoever opens https://$url_host:$https_port first becomes the administrator.
Create it now, from $PWD:
  $admin
WARNING
fi
