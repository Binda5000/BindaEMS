#!/usr/bin/env bash
# Erstellt auf der VM ein Vorfall-Paket (ZIP zur Fehlersuche) inklusive der Docker-Logs von
# ems-core und ems-app. Läuft im Compose-Ordner (/opt/bindaems) und fasst nur lesend an: das
# Werkzeug in der app liest Datenbank, InfluxDB und core; die Datei .env wird nie gelesen.
#
# Aufruf:
#   ./vorfall.sh "2026-12-05 18:00" "2026-12-05 19:00" ["e-Golf lädt ohne Überschuss"]
#
# Zeiten sind Zeit in Europe/Vienna (JJJJ-MM-TT HH:MM), unabhängig von der Zeitzone der VM. Das Paket liegt danach in dem Ordner, aus dem das
# Skript aufgerufen wurde (nicht im Skript-Ordner).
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

# Aufrufer-Ordner merken, bevor ins Compose-Verzeichnis gewechselt wird: dorthin kommt das Paket.
caller_dir="$PWD"
cd "$(dirname "$0")"

# docker compose logs verlangt RFC 3339 oder eine Dauer: die Eingabe gilt als Zeit in Europe/Vienna
# (die VM läuft oft in UTC) und wird mit GNU date umgerechnet.
VON="$(TZ=Europe/Vienna date -d "$1" --iso-8601=seconds)"
BIS="$(TZ=Europe/Vienna date -d "$2" --iso-8601=seconds)"
NOTIZ="${3:-}"

tmp="$(mktemp -d)"
remote_core=/tmp/vorfall-ems-core.log
remote_app=/tmp/vorfall-ems-app.log

remote_zip=""
zip_copied=0

# Die per `docker compose cp` angelegten Dateien gehören root, die app läuft als ems: in /tmp
# (Sticky-Bit) kann ems sie nicht löschen, also als root aufräumen. Das ZIP bleibt im Container,
# solange es nicht sicher auf der VM liegt.
cleanup() {
  local files=("$remote_core" "$remote_app")
  if [[ "$zip_copied" == 1 && -n "$remote_zip" ]]; then
    files+=("$remote_zip")
  fi
  docker compose exec -T -u root ems-app rm -f "${files[@]}" >/dev/null 2>&1 || true
  rm -rf "$tmp"
}
trap cleanup EXIT

for service in ems-core ems-app; do
  docker compose logs --no-color --timestamps --since "$VON" --until "$BIS" "$service" \
    >"$tmp/$service.log"
done
# mktemp-Dateien sind mit umask 077 nur für den Besitzer lesbar; ems im Container muss sie lesen.
chmod a+r "$tmp/ems-core.log" "$tmp/ems-app.log"
docker compose cp "$tmp/ems-core.log" "ems-app:$remote_core"
docker compose cp "$tmp/ems-app.log" "ems-app:$remote_app"

args=(--config /config/config.yaml --von "$VON" --bis "$BIS"
  --logs-core "$remote_core" --logs-app "$remote_app" --out /data/vorfall/)
if [[ -n "$NOTIZ" ]]; then
  args+=(--notiz "$NOTIZ")
fi
output="$(docker compose exec -T ems-app python -m bindaems.tools.export_incident "${args[@]}")"
printf '%s\n' "$output"

found_zip="$(printf '%s\n' "$output" | sed -n 's/^Paket: \(.*\) ([0-9]* Teile, [0-9]* fehlend)$/\1/p' | head -n 1)"
if [[ -z "$found_zip" ]]; then
  echo "Das Werkzeug hat keinen Paketpfad gemeldet." >&2
  exit 1
fi
remote_zip="$found_zip"
if ! docker compose cp "ems-app:$remote_zip" "$caller_dir/"; then
  echo "Kopieren fehlgeschlagen. Das Paket liegt weiter im Container: ems-app:$remote_zip" >&2
  exit 1
fi
zip_copied=1

local_zip="$caller_dir/$(basename "$remote_zip")"
echo "Fertig: $local_zip"
echo "Hinweis: Diese ZIP-Datei kannst du in das Claude-Projekt hochladen."
