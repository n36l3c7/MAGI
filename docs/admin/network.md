# Network exposure

Compose publishes Postgres and the API on `127.0.0.1` only. To make the API reachable
from other machines set `MAGI_API_BIND` (for example `0.0.0.0`) in `.env`, and put a
TLS-terminating reverse proxy in front of it. The database port is never exposed.

## Behind a reverse proxy

Direct access (browser, then web container, then API) is the default and needs no
setting: the API records the address that reached the web container. The API trusts
`X-Forwarded-For` only from the web container, which has a fixed address on a Compose
network (`MAGI_NET_SUBNET`, `MAGI_WEB_ADDRESS`; override `MAGI_TRUSTED_PROXIES` only
if you know why). Requests that reach the API port directly cannot set the header.

To put your own TLS proxy in front of the web container, set
`MAGI_WEB_TRUSTED_PROXIES` in `.env` to the proxy's address (or CIDR) as the web
container sees it, comma-separated for several. The proxy must set `X-Forwarded-For`
and `X-Forwarded-Proto`. Never list addresses you do not control: whoever is listed
can choose the client address that is recorded. The session cookie is `Secure`
outside development, so any use other than `localhost` needs HTTPS.

To serve MAGI over HTTPS with the install script, see [Install](../get-started/install.md#https).
