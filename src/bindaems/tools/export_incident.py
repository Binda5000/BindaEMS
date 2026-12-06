"""Baut das Vorfall-Paket (ZIP zur Fehlersuche) aus der Datenbank, InfluxDB und dem core.

Aufruf an der Anlage (im Container der app, meist über ``deploy/vorfall.sh``)::

    python -m bindaems.tools.export_incident --config /config/config.yaml \
        --von "2026-12-05 18:00" --bis "2026-12-05 19:00" \
        [--um "2026-12-05 18:30" --spanne 30] [--notiz "e-Golf lädt ohne Überschuss"] \
        [--logs-core DATEI|-] [--logs-app DATEI|-] [--out ZIEL]

Zeiten gelten ohne Zeitzone als lokal (Europe/Vienna); erlaubt sind ``JJJJ-MM-TT HH:MM`` und
ISO 8601 mit oder ohne Versatz. ``--um`` mit ``--spanne MIN`` (± Minuten) ersetzt ``--von`` und
``--bis``; ohne alles gilt die letzte Stunde. ``--logs-core -`` liest die Standardeingabe (höchstens
eine der beiden Logs). Ohne ``--out`` entsteht die Datei unter ``<app.data_dir>/vorfall/``; ein
Verzeichnis als ``--out`` bekommt den Standard-Dateinamen.

Die Standardausgabe zeigt ``Paket: <Pfad> (<n> Teile, <m> fehlend)`` und je fehlendem Teil eine
Zeile ``unvollständig: <Teil>: <Grund>``. Ein fehlender Teil (InfluxDB oder core nicht erreichbar)
ist kein Fehler (Exitcode 0). Exitcode 2 mit der Meldung auf stderr bei ungültiger Eingabe oder
Konfiguration, fehlender Datenbank oder nicht schreibbarer Zieldatei. Das Werkzeug liest nur: die
Datenbank mit ``mode=ro``, InfluxDB per SELECT/SHOW, den core per GET. Ein relatives
``app.data_dir`` gilt relativ zur Konfigurationsdatei. Die Logs gehen nach stderr.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from bindaems.app.cli import _secrets_error
from bindaems.app.core_link import CoreClient
from bindaems.app.db.engine import DB_FILENAME, open_database_readonly
from bindaems.app.history.influx import InfluxReader
from bindaems.app.incident.service import IncidentSources, build_incident_package
from bindaems.app.incident.window import IncidentWindow, WindowError
from bindaems.shared.config import ConfigError, load_config, load_secrets
from bindaems.shared.logging import configure_logging
from bindaems.shared.timeutil import LOCAL_TZ


class _InputError(Exception):
    """Ungültige Eingabe oder Umgebung (Exitcode 2)."""


def _time(text: str) -> datetime:
    try:
        value = datetime.fromisoformat(text.strip())
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"keine Zeit (JJJJ-MM-TT HH:MM oder ISO 8601): {text}"
        ) from None
    return value if value.tzinfo is not None else value.replace(tzinfo=LOCAL_TZ)


def _minutes(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"keine ganze Zahl: {text}") from None
    if value <= 0:
        raise argparse.ArgumentTypeError("die Spanne muss größer als 0 Minuten sein")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="export_incident", description="Vorfall-Paket (ZIP zur Fehlersuche) erstellen"
    )
    parser.add_argument("--config", type=Path, default=Path("/config/config.yaml"))
    parser.add_argument("--von", type=_time, help="Beginn, JJJJ-MM-TT HH:MM (lokal) oder ISO 8601")
    parser.add_argument("--bis", type=_time, help="Ende, JJJJ-MM-TT HH:MM (lokal) oder ISO 8601")
    parser.add_argument("--um", type=_time, help="Zeitpunkt für die Kurzform ±SPANNE")
    parser.add_argument("--spanne", type=_minutes, help="Minuten vor und nach --um")
    parser.add_argument("--notiz", help="Anlass, steht in LIESMICH.md")
    parser.add_argument("--logs-core", help="Docker-Log des core (Datei oder - für stdin)")
    parser.add_argument("--logs-app", help="Docker-Log der app (Datei oder - für stdin)")
    parser.add_argument("--out", help="Zieldatei oder Verzeichnis (Endung / = Verzeichnis)")
    return parser


def _window(args: argparse.Namespace, now: datetime) -> IncidentWindow:
    explicit = args.von is not None or args.bis is not None
    short = args.um is not None or args.spanne is not None
    if explicit and short:
        raise _InputError("--um/--spanne und --von/--bis schließen sich aus")
    if short:
        if args.um is None or args.spanne is None:
            raise _InputError("--um und --spanne gehören zusammen")
        span = timedelta(minutes=args.spanne)
        von, bis = args.um - span, args.um + span
    elif explicit:
        if args.von is None or args.bis is None:
            raise _InputError("--von und --bis gehören zusammen")
        von, bis = args.von, args.bis
    else:
        von, bis = now - timedelta(hours=1), now
    try:
        return IncidentWindow.build(von, bis, now)
    except WindowError as exc:
        raise _InputError(str(exc)) from exc


def _target(out: str | None, data_dir: Path, window: IncidentWindow) -> Path:
    """Zieldatei; ein Verzeichnis (vorhanden oder mit ``/`` am Ende) bekommt den Standardnamen."""
    if out is None:
        return data_dir / "vorfall" / window.file_name()
    path = Path(out)
    if path.is_dir() or out.endswith(("/", os.sep)):  # Path() verwirft den letzten Schrägstrich
        return path / window.file_name()
    return path


def _stdin_to_temp(temps: list[Path]) -> Path:
    handle, name = tempfile.mkstemp(prefix="vorfall-stdin-", suffix=".log")
    path = Path(name)
    temps.append(path)
    with os.fdopen(handle, "wb") as target:
        shutil.copyfileobj(sys.stdin.buffer, target)
    return path


def _logs(args: argparse.Namespace, temps: list[Path]) -> dict[str, Path] | None:
    chosen = {"ems-core": args.logs_core, "ems-app": args.logs_app}
    if sum(1 for value in chosen.values() if value == "-") > 1:
        raise _InputError("höchstens ein Log darf von der Standardeingabe kommen")
    logs = {
        label: (_stdin_to_temp(temps) if value == "-" else Path(value))
        for label, value in chosen.items()
        if value is not None
    }
    return logs or None


def _counts(path: Path) -> tuple[int, list[dict[str, Any]]]:
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    return len(manifest["teile"]), list(manifest["fehlend"])


async def _run(args: argparse.Namespace, temps: list[Path]) -> int:
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        raise _InputError(str(exc)) from exc
    try:
        secrets = load_secrets()
    except ValidationError as exc:
        raise _InputError(_secrets_error(exc)) from exc
    now = datetime.now(UTC)
    window = _window(args, now)
    logs = _logs(args, temps)
    data_dir = args.config.parent / cfg.app.data_dir  # ein absolutes data_dir gewinnt
    db_path = data_dir / DB_FILENAME
    if not db_path.is_file():
        raise _InputError(f"Datenbank nicht gefunden: {db_path}")
    target = _target(args.out, data_dir, window)
    engine = open_database_readonly(db_path)
    http = httpx.AsyncClient()
    core_http = httpx.AsyncClient(trust_env=False)  # core nie über einen Proxy
    try:
        sources = IncidentSources(
            engine=engine,
            influx=InfluxReader(cfg.influxdb, secrets.influx_password, http),
            core=CoreClient(cfg.app.core_url, secrets.internal_token, core_http),
            config_path=args.config,
            ops_check=None,
            environ=dict(os.environ),
            secrets=secrets,
        )
        try:
            await build_incident_package(
                sources, window, target, source="cli", note=args.notiz, logs=logs, now=now
            )
            parts, missing = _counts(target)
        except (OSError, SQLAlchemyError) as exc:
            raise _InputError(f"Paket nicht geschrieben: {exc}") from exc
    finally:
        await http.aclose()
        await core_http.aclose()
        engine.dispose()
    print(f"Paket: {target} ({parts} Teile, {len(missing)} fehlend)")
    for item in missing:
        print(f"unvollständig: {item['teil']}: {item['grund']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:  # argparse beendet sich bei Fehlern mit 2 (und bei --help mit 0)
        return exc.code if isinstance(exc.code, int) else 2
    temps: list[Path] = []
    try:
        return asyncio.run(_run(args, temps))
    except _InputError as exc:
        print(exc, file=sys.stderr)
        return 2
    finally:
        for path in temps:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    # nur als Programm: ``main`` lässt die Logs der Tests in Ruhe
    configure_logging("WARNING", stream=sys.stderr)
    sys.exit(main())
