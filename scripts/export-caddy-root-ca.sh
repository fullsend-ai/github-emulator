#!/bin/sh
# Copy Caddy's local root certificate - not its private key - to
# $CADDY_ROOT_CA_EXPORT, for clients that verify the emulator's certificate
# but cannot read Caddy's data directory. docker-compose.yml shares the file
# with the actions-runner service through the caddy_root_ca volume.
#
# supervisord runs this next to Caddy in the emulator image. It does nothing
# when CADDY_ROOT_CA_EXPORT is unset.
set -eu

dest="${CADDY_ROOT_CA_EXPORT:-}"
[ -n "$dest" ] || exit 0

# Caddy keeps its data in $XDG_DATA_HOME/caddy, or $HOME/.local/share/caddy.
src="${XDG_DATA_HOME:-${HOME:-/root}/.local/share}/caddy/pki/authorities/local/root.crt"
host="${GITHUB_EMULATOR_HOSTNAME:-ghemu.local}"

# Caddy creates its local CA when it first issues a certificate. A request to
# its own site makes sure that happens.
while [ ! -s "$src" ]; do
  curl -sk -o /dev/null --resolve "$host:443:127.0.0.1" "https://$host/" || true
  sleep 1
done

mkdir -p "$(dirname "$dest")"
cp "$src" "$dest.tmp"
chmod 644 "$dest.tmp"
mv "$dest.tmp" "$dest"
echo "Exported Caddy's root certificate to $dest"
