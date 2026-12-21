#!/bin/sh
# Generates /etc/nginx/conf.d/00-magi-proxies.conf from MAGI_WEB_TRUSTED_PROXIES.
# The value ends up in nginx configuration, so every entry is validated strictly.
set -eu

out=/etc/nginx/conf.d/00-magi-proxies.conf
list=${MAGI_WEB_TRUSTED_PROXIES:-}
body=""

old_ifs=$IFS
IFS=','
set -f
for raw in $list; do
    entry=$(printf '%s' "$raw" | tr -d ' \t\r\n')
    [ -n "$entry" ] || continue
    case "$entry" in
        *[!0-9a-fA-F.:/]*)
            echo "MAGI_WEB_TRUSTED_PROXIES: invalid entry (only IP addresses or CIDR networks are allowed)" >&2
            exit 1
            ;;
    esac
    if ! printf '%s\n' "$entry" | grep -Eq '^[0-9a-fA-F.:]+(/[0-9]{1,3})?$' \
        || ! printf '%s\n' "$entry" | grep -Eq '[.:]'; then
        echo "MAGI_WEB_TRUSTED_PROXIES: invalid entry (only IP addresses or CIDR networks are allowed)" >&2
        exit 1
    fi
    body="${body}set_real_ip_from ${entry};
"
done
set +f
IFS=$old_ifs

if [ -n "$body" ]; then
    {
        printf '%s' "$body"
        echo "real_ip_header X-Forwarded-For;"
        echo "real_ip_recursive on;"
        echo "# Behind a trusted proxy the scheme it reports is honoured."
        echo 'map $http_x_forwarded_proto $magi_forwarded_proto {'
        echo '    default $http_x_forwarded_proto;'
        echo '    ""      $scheme;'
        echo '}'
    } >"$out"
    echo "magi: trusted proxies configured"
else
    {
        echo "# No trusted proxy: the client address and scheme are always the ones seen here."
        echo 'map $scheme $magi_forwarded_proto {'
        echo '    default $scheme;'
        echo '}'
    } >"$out"
fi
