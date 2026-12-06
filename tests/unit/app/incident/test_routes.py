"""Tests für ``GET /api/incident``."""

import asyncio
import io
import zipfile
from pathlib import Path
from typing import Any

import pytest
from tests.app_helpers import login_as

from bindaems.app.incident import routes as incident_routes
from bindaems.app.incident.routes import incident_router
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
    async def slow(*args: Any, **kwargs: Any) -> Path:
        raise AssertionError("darf nicht gebaut werden")

    monkeypatch.setattr(incident_routes, "build_incident_package", slow)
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
