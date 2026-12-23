#!/bin/sh
# Turns HTTPS on when a certificate is mounted in /etc/nginx/certs (magi.crt, magi.key).
# Without it the server is plain HTTP on 8080 only.
#   MAGI_HTTPS_PORT  port HTTPS is published on, used by the redirect (default 8443)
set -eu

maps=/etc/nginx/conf.d/00-magi-tls.conf
server=/etc/nginx/conf.d/magi-tls.inc
cert=/etc/nginx/certs/magi.crt
key=/etc/nginx/certs/magi.key

if [ ! -f "$cert" ] || [ ! -f "$key" ]; then
    # shellcheck disable=SC2016 # nginx variables, not shell ones
    printf 'map $scheme $magi_hsts {\n    default "";\n}\n' >"$maps"
    : >"$server"
    exit 0
fi

port=${MAGI_HTTPS_PORT:-8443}
case "$port" in
    ''|*[!0-9]*)
        echo "MAGI_HTTPS_PORT: not a port number" >&2
        exit 1
        ;;
esac
suffix=":$port"
[ "$port" != 443 ] || suffix=""

cat >"$maps" <<'MAPS'
# HSTS only on answers that leave over HTTPS from this server.
map $scheme $magi_hsts {
    https   "max-age=31536000";
    default "";
}
# Plain HTTP is redirected, except the container health check and requests that a
# trusted reverse proxy received over HTTPS.
map "$magi_forwarded_proto:$uri" $magi_to_https {
    "~*^https:"   0;
    "~:/healthz$" 0;
    default       1;
}
MAPS

cat >"$server" <<SERVER
listen 8443 ssl;
listen [::]:8443 ssl;
http2 on;
ssl_certificate $cert;
ssl_certificate_key $key;
ssl_protocols TLSv1.2 TLSv1.3;
ssl_session_cache shared:magi_tls:1m;
if (\$magi_to_https) {
    return 308 https://\$host${suffix}\$request_uri;
}
SERVER
echo "magi: HTTPS enabled"
