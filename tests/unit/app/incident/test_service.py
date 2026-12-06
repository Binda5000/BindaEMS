"""Tests für den Zusammenbau des Vorfall-Pakets."""

import json
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, insert

from bindaems.app.db.engine import migrate, open_database
from bindaems.app.db.schema import decision_table
from bindaems.app.incident.service import IncidentSources, build_incident_package
from bindaems.app.incident.window import IncidentWindow
from bindaems.shared.config import Secrets
from bindaems.shared.control import CommandKind
from bindaems.shared.decisions import Decision, DecisionResult

VON = datetime(2026, 12, 5, 17, 0, tzinfo=UTC)
BIS = datetime(2026, 12, 5, 18, 0, tzinfo=UTC)
TOKEN = "t" * 32
SECRETS = Secrets(internal_token=SecretStr(TOKEN), ha_token=SecretStr("ha-geheim-42"))  # type: ignore[call-arg]


def _decision(id_: str, ts: datetime, text: str = "x") -> Decision:
    return Decision(
        id=id_,
        ts=ts,
        actuator="a",
        kind=CommandKind.SET_POWER
        if hasattr(CommandKind, "SET_POWER")
        else next(iter(CommandKind)),
        requested=1.0,
        applied=1.0,
        dry_run=False,
        outcome="allowed",
        result=next(iter(DecisionResult)),
        codes=("c",),
        text=text,
        inputs={"p": 1.0},
    )


class FakeCore:
    def __init__(self, decisions: list[Decision] | None = None, fail: bool = False) -> None:
        self.decs = decisions or []
        self.fail = fail

    async def health(self) -> dict[str, Any]:
        if self.fail:
            raise httpx.ConnectError("core weg")
        return {"version": "9", "watchdog": {"version": "1", "expected_version": "1"}}

    async def intent(self) -> None:
        return None

    async def decisions(self, since: datetime, limit: int) -> tuple[list[Decision], bool]:
        if self.fail:
            raise httpx.ConnectError("core weg")
        return self.decs, False


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    eng = open_database(tmp_path / "bindaems.sqlite3")
    migrate(eng)
    yield eng
    eng.dispose()


def _sources(tmp_path: Path, engine: Engine, core: FakeCore | None, **kw: Any) -> IncidentSources:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("influx:\n  url: http://u:p@h:8086\n")
    base: dict[str, Any] = {
        "engine": engine,
        "influx": None,
        "core": core,
        "config_path": cfg,
        "ops_check": None,
        "environ": {"BINDAEMS_VERSION": "img9", "BINDAEMS_INTERNAL_TOKEN": TOKEN},
        "secrets": SECRETS,
    }
    base.update(kw)
    return IncidentSources(**base)


def _db_decision(engine: Engine, id_: str, ts: datetime) -> None:
    d = _decision(id_, ts, text="aus db")
    with engine.begin() as conn:
        conn.execute(
            insert(decision_table).values(
                id=d.id,
                ts=d.ts,
                actuator=d.actuator,
                kind=str(d.kind),
                requested=d.requested,
                applied=d.applied,
                dry_run=d.dry_run,
                outcome=d.outcome,
                result=str(d.result),
                codes=list(d.codes),
                text=d.text,
                inputs=dict(d.inputs),
            )
        )


def _lines(z: zipfile.ZipFile, name: str) -> list[dict[str, Any]]:
    return [json.loads(x) for x in z.read(name).decode().splitlines()]


async def test_decisions_merge_db_and_core_dedup_by_id(tmp_path: Path, engine: Engine) -> None:
    _db_decision(engine, "d1", VON + timedelta(minutes=5))
    _db_decision(engine, "d2", VON + timedelta(minutes=10))
    core = FakeCore(
        [
            _decision("d2", VON + timedelta(minutes=10)),
            _decision("d3", VON + timedelta(minutes=1)),
            _decision("d4", BIS),
        ]
    )
    now = BIS + timedelta(hours=2)
    target = tmp_path / "sub" / "p.zip"
    path = await build_incident_package(
        _sources(tmp_path, engine, core),
        IncidentWindow(VON, BIS),
        target,
        source="cli",
        note=None,
        logs=None,
        now=now,
    )
    assert path == target
    z = zipfile.ZipFile(path)
    rows = _lines(z, "entscheidungen.jsonl")
    assert [r["id"] for r in rows] == ["d3", "d1", "d2"]
    assert set(rows[0]) == set(rows[1])
    assert rows[1]["ts"].endswith("Z")


async def test_core_unreachable_is_part_error(tmp_path: Path, engine: Engine) -> None:
    _db_decision(engine, "d1", VON + timedelta(minutes=5))
    path = await build_incident_package(
        _sources(tmp_path, engine, FakeCore(fail=True)),
        IncidentWindow(VON, BIS),
        tmp_path / "p.zip",
        source="ui",
        note=None,
        logs=None,
        now=BIS,
    )
    z = zipfile.ZipFile(path)
    manifest = json.loads(z.read("manifest.json"))
    missing = {m["teil"] for m in manifest["fehlend"]}
    assert {"core_health.json", "entscheidungen.jsonl (core)", "messwerte"} <= missing
    assert len(_lines(z, "entscheidungen.jsonl")) == 1
    assert "audit.jsonl" in z.namelist()


async def test_live_parts_only_for_recent_window(tmp_path: Path, engine: Engine) -> None:
    now = BIS + timedelta(hours=2)
    path = await build_incident_package(
        _sources(tmp_path, engine, FakeCore()),
        IncidentWindow(VON, BIS),
        tmp_path / "p.zip",
        source="cli",
        note=None,
        logs=None,
        now=now,
    )
    z = zipfile.ZipFile(path)
    missing = {m["teil"]: m["grund"] for m in json.loads(z.read("manifest.json"))["fehlend"]}
    assert missing["core_health.json"] == "Zeitraum liegt zurück"
    assert "core_health.json" not in z.namelist()


async def test_versions_contains_image_but_no_other_env(tmp_path: Path, engine: Engine) -> None:
    path = await build_incident_package(
        _sources(tmp_path, engine, FakeCore()),
        IncidentWindow(VON, BIS),
        tmp_path / "p.zip",
        source="cli",
        note="Anlass",
        logs=None,
        now=BIS,
    )
    z = zipfile.ZipFile(path)
    versions = json.loads(z.read("versionen.json"))
    assert versions["image"] == "img9"
    assert versions["core"] == {"version": "9"}
    assert versions["watchdog"] == {"version": "1", "expected_version": "1"}
    for name in z.namelist():
        assert TOKEN.encode() not in z.read(name)


async def test_logs_filtered_to_window_and_redacted(tmp_path: Path, engine: Engine) -> None:
    log = tmp_path / "app.log"
    log.write_text(
        'ems-app-1  | {"timestamp": "2026-12-05T16:00:00Z", "msg": "alt"}\n'
        'ems-app-1  | {"timestamp": "2026-12-05T17:30:00Z", '
        f'"msg": "token {TOKEN} ha-geheim-42"}}\n'
    )
    path = await build_incident_package(
        _sources(tmp_path, engine, None),
        IncidentWindow(VON, BIS),
        tmp_path / "p.zip",
        source="cli",
        note=None,
        logs={"ems-app": log},
        now=BIS + timedelta(days=1),
    )
    z = zipfile.ZipFile(path)
    text = z.read("logs/ems-app.log").decode()
    assert "alt" not in text
    assert "token" in text
    assert TOKEN not in text
    assert "ha-geheim-42" not in text
    assert "«geschwärzt»" in text


async def test_config_is_redacted(tmp_path: Path, engine: Engine) -> None:
    path = await build_incident_package(
        _sources(tmp_path, engine, None),
        IncidentWindow(VON, BIS),
        tmp_path / "p.zip",
        source="cli",
        note=None,
        logs=None,
        now=BIS,
    )
    text = zipfile.ZipFile(path).read("konfiguration.yaml").decode()
    assert "u:p@" not in text
    assert "h:8086" in text


async def test_part_exceptions_never_escape(
    tmp_path: Path, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    import bindaems.app.incident.service as service

    class Boom:
        pass

    async def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("kaputt")

    def boom_sync(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("kaputt")

    monkeypatch.setattr(service, "write_db_parts", boom_sync)
    monkeypatch.setattr(service, "write_influx_parts", boom)
    monkeypatch.setattr(service, "write_core_parts", boom)
    monkeypatch.setattr(service, "write_versions", boom_sync)
    path = await build_incident_package(
        _sources(tmp_path, engine, None, influx=Boom()),
        IncidentWindow(VON, BIS),
        tmp_path / "p.zip",
        source="cli",
        note=None,
        logs=None,
        now=BIS,
    )
    missing = {
        m["teil"] for m in json.loads(zipfile.ZipFile(path).read("manifest.json"))["fehlend"]
    }
    assert {"Datenbank", "messwerte", "core", "versionen.json"} <= missing


async def test_package_without_logs_records_them_as_missing(tmp_path: Path, engine: Engine) -> None:
    path = await build_incident_package(
        _sources(tmp_path, engine, None),
        IncidentWindow(VON, BIS),
        tmp_path / "p.zip",
        source="ui",
        note=None,
        logs=None,
        now=BIS,
    )
    z = zipfile.ZipFile(path)
    missing = {m["teil"]: m["grund"] for m in json.loads(z.read("manifest.json"))["fehlend"]}
    assert "vorfall.sh" in missing["logs"]
    assert "logs" in z.read("LIESMICH.md").decode()


async def test_blocking_parts_run_off_the_event_loop(
    tmp_path: Path, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    import bindaems.app.incident.parts_runtime as runtime
    import bindaems.app.incident.service as service

    loop_thread = threading.get_ident()
    seen: dict[str, int] = {}

    def spy(name: str, func: Any) -> Any:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            seen[name] = threading.get_ident()
            return func(*args, **kwargs)

        return wrapper

    for owner, name in [
        (service, "write_db_parts"),
        (service, "write_config"),
        (service, "write_versions"),
        (service, "write_logs"),
        (runtime, "decision_records"),
    ]:
        monkeypatch.setattr(owner, name, spy(name, getattr(owner, name)))
    await build_incident_package(
        _sources(tmp_path, engine, FakeCore()),
        IncidentWindow(VON, BIS),
        tmp_path / "p.zip",
        source="ui",
        note=None,
        logs=None,
        now=BIS,
    )
    assert set(seen) == {
        "write_db_parts",
        "write_config",
        "write_versions",
        "write_logs",
        "decision_records",
    }
    assert all(ident != loop_thread for ident in seen.values()), seen
