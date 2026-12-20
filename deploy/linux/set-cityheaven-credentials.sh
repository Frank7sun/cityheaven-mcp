#!/bin/sh
# Set optional CityHeaven login credentials for cityheaven-mcp.
#
# Run this yourself on the server (e.g. from the Proxmox host shell):
#   pct exec 104 -- /opt/cityheaven-mcp/bin/set-cityheaven-credentials.sh
#
# It prompts locally (password input is hidden), writes only the
# CITYHEAVEN_EMAIL / CITYHEAVEN_PASSWORD lines into the env file
# (preserving other lines such as the MCP token), chmods it 600, and
# restarts the service. Values are never printed. Do not paste your
# password into chat or commit the env file.
set -eu

ENV_FILE="${CITYHEAVEN_ENV_FILE:-/etc/cityheaven-mcp/env}"
SERVICE="${CITYHEAVEN_SERVICE:-cityheaven-mcp.service}"

printf 'CityHeaven ID (email): '
read -r EMAIL
printf 'CityHeaven password (hidden): '
stty -echo 2>/dev/null || true
read -r PASSWORD
stty echo 2>/dev/null || true
printf '\n'

if [ -z "$EMAIL" ] || [ -z "$PASSWORD" ]; then
    echo "Empty email or password; nothing changed." >&2
    exit 1
fi
case "$EMAIL$PASSWORD" in
    *"
"*) echo "Newlines are not allowed; nothing changed." >&2; exit 1 ;;
esac

mkdir -p "$(dirname "$ENV_FILE")"
touch "$ENV_FILE"
TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT
# Keep every line except previous CITYHEAVEN_EMAIL/PASSWORD entries.
grep -v -e '^CITYHEAVEN_EMAIL=' -e '^CITYHEAVEN_PASSWORD=' "$ENV_FILE" > "$TMP" || true
# Quote values (systemd EnvironmentFile syntax) so spaces/# survive.
ESC_EMAIL=$(printf '%s' "$EMAIL" | sed 's/\\/\\\\/g; s/"/\\"/g; s/\$/\\$/g')
ESC_PASSWORD=$(printf '%s' "$PASSWORD" | sed 's/\\/\\\\/g; s/"/\\"/g; s/\$/\\$/g')
{
    printf 'CITYHEAVEN_EMAIL="%s"\n' "$ESC_EMAIL"
    printf 'CITYHEAVEN_PASSWORD="%s"\n' "$ESC_PASSWORD"
} >> "$TMP"
unset ESC_EMAIL ESC_PASSWORD
chmod 600 "$TMP"
mv "$TMP" "$ENV_FILE"
chmod 600 "$ENV_FILE"
trap - EXIT
unset EMAIL PASSWORD

if command -v systemctl >/dev/null 2>&1; then
    systemctl restart "$SERVICE"
    echo "Credentials saved to $ENV_FILE (600) and $SERVICE restarted."
else
    echo "Credentials saved to $ENV_FILE (600). Restart the MCP server to apply."
fi
