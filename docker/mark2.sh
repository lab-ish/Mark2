#!/bin/sh
# Wrapper of docker/compose.yaml that runs the build as the host user.
#
#   docker/mark2.sh build              Debug publish (fast, no AOT)
#   docker/mark2.sh release [args...]  Release publish with AOT, as in CI (e.g. -p:EmccLinkOptimizationFlag=-O1)
#                                      GHPAGES_BASE=/Mark2/ sets the base path (default /)
#   docker/mark2.sh cert               Make a self-signed certificate for this host in docker/certs/
#   docker/mark2.sh up | down | logs   Start / stop / show nginx: http://localhost:8080/ (this machine only)
#                                      and https://<host>:8443/ (other machines; accept the certificate warning)
#   docker/mark2.sh tools <cmd...>     Run a command in the tools container (test data, E2E)
set -eu
cd "$(dirname "$0")"
UID=$(id -u) GID=$(id -g)
export UID GID
compose() { docker compose -f compose.yaml "$@"; }

make_cert() {
    # .NET on WebAssembly needs a secure context, so other machines need HTTPS
    mkdir -p certs
    san="DNS:localhost,DNS:web,DNS:$(hostname),IP:127.0.0.1"
    for ip in $(hostname -I); do
          case "$ip" in *:*) ;; *) san="$san,IP:$ip" ;; esac
    done
    docker run --rm -u "$UID:$GID" -v "$PWD/certs:/certs" mark2-tools:1.58 \
          openssl req -quiet -x509 -newkey rsa:2048 -nodes -days 825 -subj "/CN=Mark2 test server" \
          -addext "subjectAltName=$san" -keyout /certs/mark2.key -out /certs/mark2.crt
    echo "certs/mark2.crt: $san"
}

case "${1:-}" in
build)
        compose run --rm build
        ;;
release)
        shift
        compose run --rm -e GHPAGES_BASE="${GHPAGES_BASE:-/}" build sh -c 'rm -rf /out/* && dotnet publish Mark2 -c Release -p GHPages=true -p GHPagesBase=${GHPAGES_BASE:-/} -o /out "$@"' sh "$@"
        ;;
cert)
        make_cert
        ;;
up)
        [ -f certs/mark2.crt ] || make_cert
        compose up -d --force-recreate web
        ;;
tools)
        shift
        compose run --rm tools "$@"
        ;;
down)
        compose down
        ;;
logs)
        compose logs web
        ;;
*)
        sed -n '2,12p' "$0"
        exit 1
        ;;
esac
