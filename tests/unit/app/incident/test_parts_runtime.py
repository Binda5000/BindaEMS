"""Tests für die Laufzeit-Teile des Vorfall-Pakets (alles unter ``tmp_path``)."""

import json
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import Engine

from bindaems.app.db.engine import migrate, open_database
from bindaems.app.incident.package import PackageWriter
from bindaems.app.incident.parts_runtime import (
    write_config,
    write_core_parts,
    write_logs,
    write_versions,
)
from bindaems.app.incident.redact import Redactor
from bindaems.app.incident.window import IncidentWindow
from bindaems.shared.control import Intent

VON = datetime(2026, 12, 5, 17, 0, tzinfo=UTC)
BIS = datetime(2026, 12, 5, 18, 0, tzinfo=UTC)
WINDOW = IncidentWindow(VON, BIS)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    eng = open_database(tmp_path / "bindaems.sqlite3")
    migrate(eng)
    yield eng
    eng.dispose()


class FakeCore:
    def __init__(self, health: Any = None, intent: Any = None) -> None:
        self._health = health if health is not None else {"version": "1.2", "watchdog": {}}
        self._intent = intent

    async def health(self) -> dict[str, Any]:
        if isinstance(self._health, Exception):
            raise self._health
        return self._health

    async def intent(self) -> Intent | None:
        if isinstance(self._intent, Exception):
            raise self._intent
        return self._intent  # type: ignore[no-any-return]

    async def decisions(self, since: datetime, limit: int) -> tuple[list[Any], bool]:
        return [], False


def _open(tmp_path: Path, redactor: Redactor | None = None) -> PackageWriter:
    return PackageWriter(
        tmp_path / "p.zip",
        WINDOW,
        redactor or Redactor([]),
        source="cli",
        note=None,
        created=BIS,
    )


def _missing(tmp_path: Path) -> dict[str, str]:
    z = zipfile.ZipFile(tmp_path / "p.zip")
    return {m["teil"]: m["grund"] for m in json.loads(z.read("manifest.json"))["fehlend"]}


def test_logs_prefix_timestamp_filter_and_missing(tmp_path: Path) -> None:
    log = tmp_path / "core.log"
    log.write_text(
        'ems-core-1  | {"timestamp": "2026-12-05T16:59:59Z", "msg": "vorher"}\n'
        "ems-core-1  | 2026-12-05T17:00:01.123456789Z "
        '{"timestamp": "2026-12-05T17:00:01Z", "msg": "drin"}\n'
        '2026-12-05T16:00:01.1Z {"timestamp": "2026-12-05T16:00:01Z", "msg": "ohnepraefix"}\n'
        "ems-core-1  | kein json\n"
        'ems-core-1  | {"timestamp": "2026-12-05T18:00:00Z", "msg": "nachher"}\n'
        'ems-core-1  | {"timestamp": 12, "msg": "zahl"}\n'
        'ems-core-1  | {"msg": "ohne"}\n'
        "ems-core-1  | {kaputt\n"
    )
    with _open(tmp_path) as out:
        write_logs({"ems-core": log, "ems-app": tmp_path / "gibtsnicht.log"}, WINDOW, out)
    z = zipfile.ZipFile(tmp_path / "p.zip")
    text = z.read("logs/ems-core.log").decode()
    assert "vorher" not in text
    assert "nachher" not in text
    assert "ems-core-1" not in text
    assert "drin" in text
    assert "ohnepraefix" not in text
    assert "kein json" in text
    assert "zahl" in text
    assert "ohne" in text
    assert "{kaputt" in text
    assert "logs/ems-app.log" in _missing(tmp_path)


def test_config_error_is_missing(tmp_path: Path) -> None:
    with _open(tmp_path) as out:
        write_config(tmp_path / "nicht-da.yaml", out)
    assert "konfiguration.yaml" in _missing(tmp_path)


def test_config_invalid_yaml_never_raw(tmp_path: Path) -> None:
    cfg = tmp_path / "c.yaml"
    cfg.write_text("a: [unclosed\npassword: geheim-geheim\n")
    with _open(tmp_path) as out:
        write_config(cfg, out)
    z = zipfile.ZipFile(tmp_path / "p.zip")
    assert "konfiguration.yaml" not in z.namelist()
    assert "konfiguration.yaml" in _missing(tmp_path)


async def test_core_parts_variants(tmp_path: Path, engine: Engine) -> None:
    now = BIS + timedelta(minutes=1)
    core = FakeCore(
        health={
            "version": "1.2",
            "api_version": 3,
            "watchdog": {"version": "a", "expected_version": "b"},
        },
        intent=None,
    )
    with _open(tmp_path) as out:
        health = await write_core_parts(core, engine, WINDOW, out, now, lambda: {"ok": True})
        write_versions(engine, {"BINDAEMS_VERSION": "img1"}, health, out)
    z = zipfile.ZipFile(tmp_path / "p.zip")
    assert json.loads(z.read("betriebscheck.json")) == {"ok": True}
    assert "absicht.json" in _missing(tmp_path)
    versions = json.loads(z.read("versionen.json"))
    assert versions["core"] == {"version": "1.2", "api_version": 3}
    assert versions["watchdog"] == {"version": "a", "expected_version": "b"}
    assert versions["image"] == "img1"
    assert versions["db_revision"]


async def test_core_parts_errors_and_none(tmp_path: Path, engine: Engine) -> None:
    now = BIS
    core = FakeCore(health=httpx.ConnectError("nein"), intent=RuntimeError("kaputt"))

    def boom() -> dict[str, Any]:
        raise RuntimeError("check")

    with _open(tmp_path) as out:
        await write_core_parts(core, engine, WINDOW, out, now, boom)
    missing = _missing(tmp_path)
    assert missing["core_health.json"] == "nein"
    assert missing["absicht.json"] == "kaputt"
    assert missing["betriebscheck.json"] == "check"

    with _open(tmp_path) as out:
        await write_core_parts(None, engine, WINDOW, out, now, None)
    missing = _missing(tmp_path)
    assert missing["core_health.json"] == "core nicht erreichbar"
    assert missing["betriebscheck.json"] == "nur im Paket aus der UI"
    assert missing["entscheidungen.jsonl (core)"] == "core nicht erreichbar"
