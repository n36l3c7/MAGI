# Install

## Prerequisites

- Docker with Compose
- Python 3.13 and [uv](https://docs.astral.sh/uv/) (only for running on the host)

## Three steps

You need git and Docker or Podman (with Compose).

```sh
git clone https://github.com/n36l3c7/MAGI.git magi && cd magi
./init.sh                              # Windows: .\init.ps1
podman compose up -d --build           # or: docker compose up -d --build
```

Then open <http://localhost:8080> on the same machine. The first visit asks you to create
the first administrator, which is possible only while MAGI has no user. Until that account
exists, whoever reaches the address first becomes the administrator: create it before you
expose MAGI to a network. The page creates the account only when MAGI is opened as
`localhost`, by IP address or under the host of `MAGI_PUBLIC_URL`; under any other name, set
that variable or use the [command line](first-administrator.md).

`init.sh` and `init.ps1` start nothing: they create `.env` with random secrets and never
change an existing one. If PowerShell refuses to run scripts, use
`powershell -ExecutionPolicy Bypass -File init.ps1`. With Podman, use Docker's Compose plugin
as the provider of `podman compose`, or podman-compose 1.6 or newer (older versions misread
`compose.yaml`); on Windows and macOS start the Podman machine first.

This serves plain HTTP on the loopback address only. To open MAGI from other machines, use
HTTPS as below.

## HTTPS

One command sets up MAGI with HTTPS:

```sh
bash deploy/install.sh                                               # Linux
powershell -ExecutionPolicy Bypass -File deploy\install.ps1         # Windows
```

The script creates `.env` as `init.sh` does (an existing one is kept), generates a
self-signed certificate in `deploy/certs/`, builds and starts the stack, and prints the
address (`https://<host>:8443`). While MAGI has no user it offers to create the administrator
before the web application is started; declined, or with `--yes`, it starts it anyway and warns
with the command to run.
Options: `--engine docker|podman`, `--host NAME`, `--https-port`, `--http-port`,
`--no-start`, `--yes`, `--help`. Running it again only rebuilds what changed and restarts.

- **Exposure:** HTTPS and the HTTP port (8080, redirect only) listen on all interfaces.
  Set `MAGI_WEB_BIND=127.0.0.1` in `.env` to keep them local. The API and the database
  stay on loopback.
- **Manual commands:** name both files when you recreate containers, otherwise the web
  container goes back to plain HTTP:
  `docker compose -f compose.yaml -f deploy/compose.tls.yml up -d`.
- **Certificate:** replace `deploy/certs/magi.crt` (full chain) and `magi.key` (no
  passphrase) with your own and run the script again. The files must be readable by the
  container (mode 644 inside the private `deploy/certs/` directory; the script sets it).
- **Podman:** rootless Podman cannot publish ports below 1024, hence 8443. On Windows and
  macOS start the Podman machine first.
- **Upgrade:** make a [backup](../admin/backup.md), `git pull`, run the script
  again.
- **Own reverse proxy:** it can reach port 8080 over plain HTTP when it is listed in
  `MAGI_WEB_TRUSTED_PROXIES` and sends `X-Forwarded-Proto: https`
  (see [Behind a reverse proxy](../admin/network.md#behind-a-reverse-proxy)).
