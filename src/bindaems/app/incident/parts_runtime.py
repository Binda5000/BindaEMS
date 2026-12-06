"""Laufzeit-Teile des Vorfall-Pakets: core, Versionen, Konfiguration, Betriebscheck, Logs."""

import asyncio
import json
import platform
import re
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Final, Protocol

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from bindaems import __version__
from bindaems.app.incident.package import PackageWriter
from bindaems.app.incident.parts_db import Record, decision_records
from bindaems.app.incident.redact import redact_config
from bindaems.app.incident.window import IncidentWindow
from bindaems.shared.control import Intent
from bindaems.shared.decisions import Decision, decision_to_json
from bindaems.shared.timeutil import ensure_utc

DECISION_LIMIT: Final = 5000
_PAST: Final = "Zeitraum liegt zurück"
_NO_CORE: Final = "core nicht erreichbar"
_COMPOSE_PREFIX: Final = re.compile(r"^\S+\s+\|\s?")
_DOCKER_TS: Final = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d)\s")


class CoreSource(Protocol):
    """Der Teil von ``CoreLink``, den das Vorfall-Paket braucht."""

    async def health(self) -> dict[str, Any]: ...

    async def intent(self) -> Intent | None: ...

    async def decisions(self, since: datetime, limit: int) -> tuple[list[Decision], bool]: ...


def _reason(exc: BaseException) -> str:
    return str(exc) or type(exc).__name__


def _json_default(value: object) -> Any:
    if isinstance(value, datetime):
        return ensure_utc(value).isoformat().removesuffix("+00:00") + "Z"
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _dumps(value: object, **kwargs: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=_json_default, **kwargs)


def _json_part(out: PackageWriter, name: str, value: object) -> None:
    out.text(name, _dumps(value, indent=2) + "\n")


def _db_decision(row: Record) -> Record:
    """Zeile der Tabelle ``decision`` in die JSON-Form von ``decision_to_json``."""
    return {
        "id": row["id"],
        "ts": ensure_utc(row["ts"]),
        "actuator": row["actuator"],
        "kind": row["kind"],
        "requested": row["requested"],
        "applied": row["applied"],
        "dry_run": bool(row["dry_run"]),
        "outcome": row["outcome"],
        "result": row["result"],
        "codes": list(row["codes"] or []),
        "text": row["text"],
        "inputs": dict(row["inputs"] or {}),
    }


def _core_decision(decision: Decision) -> Record:
    data = decision_to_json(decision)
    data["ts"] = ensure_utc(decision.ts)
    return data


async def write_decisions(
    core: CoreSource | None, engine: Engine, window: IncidentWindow, out: PackageWriter
) -> None:
    """``entscheidungen.jsonl``: DB und core, nach ``id`` dedupliziert, nach ``ts`` sortiert."""
    merged: dict[str, Record] = {}
    try:
        for row in await asyncio.to_thread(decision_records, engine, window):
            merged[str(row["id"])] = _db_decision(row)
    except Exception as exc:
        out.missing("entscheidungen.jsonl (Datenbank)", _reason(exc))
    if core is None:
        out.missing("entscheidungen.jsonl (core)", _NO_CORE)
    else:
        try:
            decisions, more = await core.decisions(window.von, DECISION_LIMIT)
            for decision in decisions:
                if window.von <= decision.ts < window.bis:
                    merged.setdefault(decision.id, _core_decision(decision))
            if more and decisions and decisions[-1].ts < window.bis:
                out.missing(
                    "entscheidungen.jsonl (core)",
                    f"mehr als {DECISION_LIMIT} Entscheidungen, nur die ersten vom core geladen",
                )
        except Exception as exc:
            out.missing("entscheidungen.jsonl (core)", _reason(exc))
    out.jsonl("entscheidungen.jsonl", sorted(merged.values(), key=lambda r: r["ts"]))


async def write_core_parts(
    core: CoreSource | None,
    engine: Engine,
    window: IncidentWindow,
    out: PackageWriter,
    now: datetime,
    ops_check: Callable[[], Mapping[str, Any]] | None,
) -> dict[str, Any] | None:
    """Entscheidungen, Health, Absicht und Betriebscheck; gibt die Health-Antwort zurück."""
    await write_decisions(core, engine, window, out)
    recent = window.is_recent(now)
    health: dict[str, Any] | None = None

    if not recent:
        out.missing("core_health.json", _PAST)
        out.missing("absicht.json", _PAST)
        out.missing("betriebscheck.json", _PAST)
        return None

    if core is None:
        out.missing("core_health.json", _NO_CORE)
        out.missing("absicht.json", _NO_CORE)
    else:
        try:
            health = await core.health()
            _json_part(out, "core_health.json", health)
        except Exception as exc:
            health = None
            out.missing("core_health.json", _reason(exc))
        try:
            intent = await core.intent()
            if intent is None:
                out.missing("absicht.json", "core kennt keine gültige Absicht")
            else:
                _json_part(out, "absicht.json", intent.model_dump(mode="json"))
        except Exception as exc:
            out.missing("absicht.json", _reason(exc))

    if ops_check is None:
        out.missing("betriebscheck.json", "nur im Paket aus der UI")
    else:
        try:
            _json_part(out, "betriebscheck.json", await asyncio.to_thread(ops_check))
        except Exception as exc:
            out.missing("betriebscheck.json", _reason(exc))
    return health


def _db_revision(engine: Engine) -> str | None:
    try:
        with engine.connect() as conn:
            value = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    except SQLAlchemyError:
        return None
    return None if value is None else str(value)


def write_versions(
    engine: Engine,
    environ: Mapping[str, str],
    health: Mapping[str, Any] | None,
    out: PackageWriter,
) -> None:
    """``versionen.json``; aus der Umgebung kommt nur ``BINDAEMS_VERSION``."""
    core = {k: v for k, v in (health or {}).items() if "version" in str(k)}
    dog = (health or {}).get("watchdog")
    dog = dog if isinstance(dog, Mapping) else {}
    versions: dict[str, Any] = {
        "app": __version__,
        "image": environ.get("BINDAEMS_VERSION"),
        "db_revision": _db_revision(engine),
        "python": platform.python_version(),
        "core": core,
        "watchdog": {
            "version": dog.get("version"),
            "expected_version": dog.get("expected_version"),
        },
    }
    out.set_versions(versions)
    _json_part(out, "versionen.json", versions)


def write_config(path: Path, out: PackageWriter) -> None:
    """``konfiguration.yaml`` nach ``redact_config``; bei jedem Fehler fehlt der Teil."""
    try:
        content = redact_config(path.read_text(encoding="utf-8"))
    except Exception as exc:
        out.missing("konfiguration.yaml", _reason(exc))
        return
    out.text("konfiguration.yaml", content)


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _in_window(line: str, window: IncidentWindow) -> bool:
    """Nicht-JSON-Zeilen und Zeilen ohne lesbaren ``timestamp`` bleiben erhalten."""
    body = _DOCKER_TS.sub("", line, count=1)
    if not body.lstrip().startswith("{"):
        return True
    try:
        data = json.loads(body)
    except ValueError:
        return True
    moment = _parse_time(data.get("timestamp")) if isinstance(data, dict) else None
    return moment is None or window.von <= moment < window.bis


def _log_lines(path: Path, window: IncidentWindow) -> Iterator[str]:
    with path.open(encoding="utf-8", errors="replace") as handle:
        for raw in handle:
            line = _COMPOSE_PREFIX.sub("", raw.rstrip("\r\n"), count=1)
            if _in_window(line, window):
                yield line


def write_logs(logs: Mapping[str, Path] | None, window: IncidentWindow, out: PackageWriter) -> None:
    """``logs/<Name>.log``, zeilenweise gelesen und auf das Fenster gefiltert."""
    if not logs:
        out.missing("logs", "nur im Paket aus vorfall.sh (Docker-Logs von core und app)")
        return
    for label, path in logs.items():
        name = f"logs/{label}.log"
        try:
            lines = _log_lines(path, window)
            first = next(lines, None)  # öffnet die Datei, bevor das ZIP-Mitglied entsteht
            out.lines(name, _chain(first, lines))
        except Exception as exc:
            out.missing(name, _reason(exc))


def _chain(first: str | None, rest: Iterator[str]) -> Iterator[str]:
    if first is not None:
        yield first
        yield from rest
