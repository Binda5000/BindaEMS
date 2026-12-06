#!/usr/bin/env bash
# Erstellt auf der VM ein Vorfall-Paket (ZIP zur Fehlersuche) inklusive der Docker-Logs von
# ems-core und ems-app. Läuft im Compose-Ordner (/opt/bindaems) und fasst nur lesend an: das
# Werkzeug in der app liest Datenbank, InfluxDB und core; die Datei .env wird nie gelesen.
#
# Aufruf:
#   ./vorfall.sh "2026-12-05 18:00" "2026-12-05 19:00" ["e-Golf lädt ohne Überschuss"]
#
# Zeiten sind lokale Zeit (JJJJ-MM-TT HH:MM). Das Paket liegt danach im aktuellen Ordner.
set -euo pipefail

if [[ $# -lt 2 || $# -gt 3 ]]; then
  cat >&2 <<'USAGE'
Aufruf: ./vorfall.sh "VON" "BIS" ["NOTIZ"]
  VON, BIS  lokale Zeit, z. B. "2026-12-05 18:00"
  NOTIZ     optional: was war los?
Läuft im Ordner /opt/bindaems (dort liegt docker-compose.yml).
USAGE
  exit 2
fi

cd "$(dirname "$0")"

# docker compose logs verlangt RFC 3339 oder eine Dauer: lokale Zeit mit GNU date umrechnen.
VON="$(date -d "$1" --iso-8601=seconds)"
BIS="$(date -d "$2" --iso-8601=seconds)"
NOTIZ="${3:-}"

tmp="$(mktemp -d)"
remote_core=/tmp/vorfall-ems-core.log
remote_app=/tmp/vorfall-ems-app.log

cleanup() {
  docker compose exec -T ems-app rm -f "$remote_core" "$remote_app" >/dev/null 2>&1 || true
  rm -rf "$tmp"
}
trap cleanup EXIT

for service in ems-core ems-app; do
  docker compose logs --no-color --timestamps --since "$VON" --until "$BIS" "$service" \
    >"$tmp/$service.log"
done
docker compose cp "$tmp/ems-core.log" "ems-app:$remote_core"
docker compose cp "$tmp/ems-app.log" "ems-app:$remote_app"

args=(--config /config/config.yaml --von "$VON" --bis "$BIS"
  --logs-core "$remote_core" --logs-app "$remote_app" --out /data/vorfall/)
if [[ -n "$NOTIZ" ]]; then
  args+=(--notiz "$NOTIZ")
fi
output="$(docker compose exec -T ems-app python -m bindaems.tools.export_incident "${args[@]}")"
printf '%s\n' "$output"

remote_zip="$(printf '%s\n' "$output" | sed -n 's/^Paket: \(.*\) ([0-9]* Teile, [0-9]* fehlend)$/\1/p' | head -n 1)"
if [[ -z "$remote_zip" ]]; then
  echo "Das Werkzeug hat keinen Paketpfad gemeldet." >&2
  exit 1
fi
docker compose cp "ems-app:$remote_zip" .
docker compose exec -T ems-app rm -f "$remote_zip"

local_zip="$PWD/$(basename "$remote_zip")"
echo "Fertig: $local_zip"
echo "Hinweis: Diese ZIP-Datei kannst du in das Claude-Projekt hochladen."
