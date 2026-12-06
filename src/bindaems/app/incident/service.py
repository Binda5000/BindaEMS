"""Zusammenbau des Vorfall-Pakets aus allen Teilen."""

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import Engine

from bindaems.app.history.influx import InfluxReader
from bindaems.app.incident.package import PackageWriter
from bindaems.app.incident.parts_db import write_db_parts
from bindaems.app.incident.parts_influx import write_influx_parts
from bindaems.app.incident.parts_runtime import (
    CoreSource,
    write_config,
    write_core_parts,
    write_logs,
    write_versions,
)
from bindaems.app.incident.redact import redactor_from_env
from bindaems.app.incident.window import IncidentWindow
from bindaems.shared.config import Secrets


@dataclass(frozen=True)
class IncidentSources:
    """Alles, woraus das Paket gebaut wird (nur lesend)."""

    engine: Engine
    influx: InfluxReader | None
    core: CoreSource | None
    config_path: Path
    ops_check: Callable[[], Mapping[str, Any]] | None
    environ: Mapping[str, str]
    secrets: Secrets | None


async def build_incident_package(
    sources: IncidentSources,
    window: IncidentWindow,
    target: Path,
    *,
    source: Literal["ui", "cli"],
    note: str | None,
    logs: Mapping[str, Path] | None,
    now: datetime,
) -> Path:
    """Schreibt das Paket nach ``target``; ein Teilfehler macht nur den Teil fehlend.

    Blockierende Teile (SQLite, Schwärzen, Deflate) laufen in einem Thread, damit die Ereignis-
    schleife der app frei bleibt. Der ``PackageWriter`` ist nicht threadsicher: die Teile werden
    nacheinander awaited, nie gleichzeitig geschrieben."""
    target.parent.mkdir(parents=True, exist_ok=True)
    redactor = redactor_from_env(sources.secrets, sources.environ)
    with PackageWriter(target, window, redactor, source=source, note=note, created=now) as out:
        try:
            await asyncio.to_thread(write_db_parts, sources.engine, window, out)
        except Exception as exc:
            out.missing("Datenbank", str(exc) or type(exc).__name__)
        if sources.influx is None:
            out.missing("messwerte", "InfluxDB nicht eingerichtet")
        else:
            try:
                await write_influx_parts(sources.influx, window, out, now)
            except Exception as exc:
                out.missing("messwerte", str(exc) or type(exc).__name__)
        health = None
        try:
            health = await write_core_parts(
                sources.core, sources.engine, window, out, now, sources.ops_check
            )
        except Exception as exc:
            out.missing("core", str(exc) or type(exc).__name__)
        await asyncio.to_thread(write_config, sources.config_path, out)
        try:
            await asyncio.to_thread(write_versions, sources.engine, sources.environ, health, out)
        except Exception as exc:
            out.missing("versionen.json", str(exc) or type(exc).__name__)
        await asyncio.to_thread(write_logs, logs, window, out)
    return target
