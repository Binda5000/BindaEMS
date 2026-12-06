"""Endpunkt des Vorfall-Pakets (``GET /api/incident``).

Ohne ``from __future__ import annotations`` (siehe ``auth/routes.py``).
"""

import asyncio
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Annotated
from uuid import uuid4

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from bindaems.app.audit import AuditLog
from bindaems.app.auth.service import SessionInfo
from bindaems.app.auth.web import Guard
from bindaems.app.incident.service import IncidentSources, build_incident_package
from bindaems.app.incident.window import IncidentWindow, WindowError
from bindaems.shared.timeutil import Clock

NOTE_MAX = 500
ORPHAN_AGE_SECONDS = 3600
_ORPHAN_NAME = re.compile(r"^[0-9a-f]{32}\.zip$")

log = structlog.get_logger(__name__)


def _sweep_orphans(work_dir: Path) -> None:
    """Entfernt alte ZIPs der Route (``<uuid>.zip``), die ein Abbruch oder Absturz zurückließ.

    Jüngere Dateien bleiben, sie werden womöglich gerade noch gesendet; die ZIPs der CLI
    (``bindaems-vorfall-*.zip``) passen nicht auf das Muster. Fehler werden nur protokolliert."""
    if not work_dir.exists():  # vor dem ersten Paket fehlt der Ordner: nichts aufzuräumen
        return
    try:
        cutoff = time.time() - ORPHAN_AGE_SECONDS
        for entry in work_dir.iterdir():
            try:
                if _ORPHAN_NAME.match(entry.name) and entry.stat().st_mtime < cutoff:
                    entry.unlink(missing_ok=True)
            except OSError as exc:
                log.warning(
                    "Alte Datei im Vorfall-Ordner nicht gelöscht", path=str(entry), error=str(exc)
                )
    except OSError as exc:
        log.warning("Vorfall-Ordner nicht lesbar", path=str(work_dir), error=str(exc))


def incident_router(
    sources: IncidentSources,
    guard: Guard,
    clock: Clock,
    work_dir: Path,
    audit: AuditLog,
    lock: asyncio.Lock | None = None,
) -> APIRouter:
    """``lock`` sorgt dafür, dass höchstens ein Paket gleichzeitig entsteht (nur für Tests von
    außen vorgebbar)."""
    router = APIRouter(prefix="/api/incident")
    Operator = Annotated[SessionInfo, Depends(guard.require("operator"))]
    building = lock or asyncio.Lock()

    @router.get("", response_class=FileResponse)
    async def download(
        session: Operator,
        von: Annotated[datetime, Query()],
        bis: Annotated[datetime, Query()],
        notiz: Annotated[str | None, Query(max_length=NOTE_MAX)] = None,
    ) -> FileResponse:
        """Das Paket als ZIP; die Datei wird nach dem Senden gelöscht."""
        now = clock.now()
        try:
            window = IncidentWindow.build(von, bis, now)
        except WindowError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
        if building.locked():
            raise HTTPException(status.HTTP_409_CONFLICT, "Es entsteht gerade ein Paket.")
        async with building:
            await asyncio.to_thread(_sweep_orphans, work_dir)
            path = work_dir / f"{uuid4().hex}.zip"
            try:
                await build_incident_package(
                    sources, window, path, source="ui", note=notiz, logs=None, now=now
                )
                audit.record(
                    session.user.username,
                    "ui",
                    "incident.export",
                    details={"von": window.von.isoformat(), "bis": window.bis.isoformat()},
                )
            except BaseException:
                path.unlink(missing_ok=True)
                raise
        return FileResponse(
            path,
            media_type="application/zip",
            filename=window.file_name(),
            background=BackgroundTask(path.unlink, missing_ok=True),
        )

    return router
