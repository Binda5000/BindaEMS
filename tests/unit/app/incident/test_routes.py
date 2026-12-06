"""Tests für ``GET /api/incident``."""

import asyncio
import io
import os
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest
from tests.app_helpers import login_as

from bindaems.app.incident import routes as incident_routes
from bindaems.app.incident.routes import _sweep_orphans, incident_router
from bindaems.app.incident.service import IncidentSources
from bindaems.shared.timeutil import ManualClock

PARAMS = {"von": "2026-10-09T09:00:00+02:00", "bis": "2026-10-09T10:00:00+02:00"}


@pytest.fixture
def work_dir(tmp_path: Path) -> Path:
    return tmp_path / "vorfall"


@pytest.fixture
def sources(engine, tmp_path: Path) -> IncidentSources:
    config = tmp_path / "config.yaml"
    config.write_text("app: {}\n", encoding="utf-8")
    return IncidentSources(
        engine=engine,
        influx=None,
        core=None,
        config_path=config,
        ops_check=None,
        environ={},
        secrets=None,
    )


@pytest.fixture
def client(make_client, sources, guard, clock: ManualClock, work_dir, audit):
    return make_client(incident_router(sources, guard, clock, work_dir, audit))


def test_anonymous_is_rejected(client) -> None:
    assert client.get("/api/incident", params=PARAMS).status_code == 401


def test_viewer_is_forbidden(client, auth) -> None:
    login_as(client, auth, "viewer")
    assert client.get("/api/incident", params=PARAMS).status_code == 403


def test_operator_gets_zip(client, auth, work_dir) -> None:
    login_as(client, auth, "operator")
    response = client.get("/api/incident", params={**PARAMS, "notiz": "Test"})
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert (
        "bindaems-vorfall-2026-10-09-0900-bis-1000.zip" in response.headers["content-disposition"]
    )
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert "manifest.json" in archive.namelist()
    assert list(work_dir.iterdir()) == []


def test_invalid_window_422(client, auth) -> None:
    login_as(client, auth, "operator")
    response = client.get("/api/incident", params={"von": PARAMS["bis"], "bis": PARAMS["von"]})
    assert response.status_code == 422
    assert response.json()["detail"] == "Der Beginn muss vor dem Ende liegen."


def test_note_too_long_422(client, auth) -> None:
    login_as(client, auth, "operator")
    response = client.get("/api/incident", params={**PARAMS, "notiz": "x" * 501})
    assert response.status_code == 422


def test_second_request_conflicts(
    make_client, sources, guard, clock, work_dir, audit, auth, monkeypatch
) -> None:
    async def must_not_build(*args: Any, **kwargs: Any) -> Path:
        raise AssertionError("darf nicht gebaut werden")

    monkeypatch.setattr(incident_routes, "build_incident_package", must_not_build)
    lock = asyncio.Lock()
    client = make_client(incident_router(sources, guard, clock, work_dir, audit, lock))
    login_as(client, auth, "operator")

    async def hold() -> None:
        async with lock:
            response = await asyncio.to_thread(client.get, "/api/incident", params=PARAMS)
            assert response.status_code == 409
            assert response.json()["detail"] == "Es entsteht gerade ein Paket."

    asyncio.run(hold())
    assert not lock.locked()
    assert list(work_dir.glob("*")) == []


def _write_partial(target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"halb")


def test_temp_file_removed_after_build_error(
    make_client, sources, guard, clock, work_dir, audit, auth, monkeypatch
) -> None:
    async def failing(sources: Any, window: Any, target: Path, **kwargs: Any) -> Path:
        await asyncio.to_thread(_write_partial, target)
        raise RuntimeError("kaputt")

    monkeypatch.setattr(incident_routes, "build_incident_package", failing)
    client = make_client(incident_router(sources, guard, clock, work_dir, audit))
    login_as(client, auth, "operator")
    with pytest.raises(RuntimeError, match="kaputt"):  # der Test-Client reicht den 500er durch
        client.get("/api/incident", params=PARAMS)
    assert list(work_dir.iterdir()) == []


def test_export_is_audited(client, auth, audit) -> None:
    login_as(client, auth, "operator", "bedienerin")
    assert client.get("/api/incident", params=PARAMS).status_code == 200
    entry = audit.latest_of(["incident.export"])[0]
    assert entry.actor == "bedienerin"
    assert entry.source == "ui"
    assert entry.details == {
        "von": "2026-10-09T07:00:00+00:00",
        "bis": "2026-10-09T08:00:00+00:00",
    }


def test_temp_file_removed_when_audit_fails(
    make_client, sources, guard, clock, work_dir, audit, auth, monkeypatch
) -> None:
    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("audit kaputt")

    client = make_client(incident_router(sources, guard, clock, work_dir, audit))
    login_as(client, auth, "operator")
    monkeypatch.setattr(audit, "record", broken)
    with pytest.raises(RuntimeError, match="audit kaputt"):
        client.get("/api/incident", params=PARAMS)
    assert list(work_dir.iterdir()) == []


def _aged(path: Path, hours: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"alt")
    moment = time.time() - hours * 3600
    os.utime(path, (moment, moment))
    return path


def test_old_orphans_are_swept(client, auth, work_dir) -> None:
    old = _aged(work_dir / ("a" * 32 + ".zip"), 2)
    login_as(client, auth, "operator")
    assert client.get("/api/incident", params=PARAMS).status_code == 200
    assert not old.exists()


def test_young_orphans_are_kept(client, auth, work_dir) -> None:
    young = _aged(work_dir / ("b" * 32 + ".zip"), 0.1)
    login_as(client, auth, "operator")
    assert client.get("/api/incident", params=PARAMS).status_code == 200
    assert young.exists()


def test_cli_packages_are_not_swept(client, auth, work_dir) -> None:
    cli = _aged(work_dir / "bindaems-vorfall-x.zip", 5)
    other = _aged(work_dir / ("A" * 32 + ".zip"), 5)
    login_as(client, auth, "operator")
    assert client.get("/api/incident", params=PARAMS).status_code == 200
    assert cli.exists()
    assert other.exists()


def test_sweep_errors_are_ignored(work_dir, monkeypatch) -> None:
    _sweep_orphans(work_dir / "fehlt")  # Verzeichnis fehlt: kein Fehler, kein Log
    old = _aged(work_dir / ("c" * 32 + ".zip"), 2)

    def broken(self: Path, **kwargs: Any) -> None:
        raise PermissionError("nein")

    monkeypatch.setattr(Path, "unlink", broken)
    _sweep_orphans(work_dir)
    assert old.exists()
