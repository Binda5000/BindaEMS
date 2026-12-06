"""Tests für die Datenbankteile des Vorfall-Pakets (Datenbank unter ``tmp_path``)."""

import json
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, insert

from bindaems.app.db.engine import migrate, open_database, open_database_readonly
from bindaems.app.db.schema import (
    assignment_log,
    audit_log,
    charging_session,
    decision_table,
    grid_outage,
    ledger_slot,
    ops_finding,
    plan_inputs_table,
    plan_table,
    planned_charge,
    price_slot,
    settings_version,
    user_table,
)
from bindaems.app.incident.package import PackageWriter
from bindaems.app.incident.parts_db import decision_records, write_db_parts
from bindaems.app.incident.redact import Redactor
from bindaems.app.incident.window import IncidentWindow

VON = datetime(2026, 12, 5, 17, 0, tzinfo=UTC)
BIS = datetime(2026, 12, 5, 18, 0, tzinfo=UTC)
WINDOW = IncidentWindow(VON, BIS)
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
S = timedelta(seconds=1)
H = timedelta(hours=1)

DB_PARTS = {
    "einstellungen.jsonl",
    "plaene.jsonl",
    "audit.jsonl",
    "abrechnung.csv",
    "preise.csv",
    "prognosen.csv",
    "wetter.csv",
    "ladungen.jsonl",
    "zuordnung.jsonl",
    "auffaelligkeiten.jsonl",
    "netzausfaelle.jsonl",
}


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    eng = open_database(tmp_path / "bindaems.sqlite3")
    migrate(eng)
    yield eng
    eng.dispose()


def _package(engine: Engine, tmp_path: Path) -> zipfile.ZipFile:
    path = tmp_path / "p.zip"
    with PackageWriter(path, WINDOW, Redactor([]), source="cli", note=None, created=NOW) as out:
        write_db_parts(engine, WINDOW, out)
    return zipfile.ZipFile(path)


def _lines(z: zipfile.ZipFile, name: str) -> list[dict[str, Any]]:
    data = z.read(name).decode()
    return [json.loads(line) for line in data.splitlines()]


def _audit(engine: Engine, ts: datetime, action: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(audit_log).values(ts=ts, actor="x", source="ui", action=action, details=None)
        )


def _plan(engine: Engine, pid: int, created: datetime, valid_until: datetime) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(plan_table).values(
                id=pid,
                created_at=created,
                trigger="timer",
                source="solver",
                valid_until=valid_until,
                settings_version=1,
                expected_cost_ct=1.0,
                trimmed=False,
                data={"n": pid},
            )
        )


def _settings(engine: Engine, version: int, created: datetime) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(settings_version).values(
                version=version,
                created_at=created,
                actor="admin",
                source="ui",
                comment=None,
                data={"v": version},
            )
        )


def test_rows_inside_window_only(engine: Engine, tmp_path: Path) -> None:
    _audit(engine, VON - S, "davor")
    _audit(engine, VON, "an_von")
    _audit(engine, BIS - S, "vor_bis")
    _audit(engine, BIS, "an_bis")
    z = _package(engine, tmp_path)
    assert [r["action"] for r in _lines(z, "audit.jsonl")] == ["an_von", "vor_bis"]
    assert DB_PARTS <= set(z.namelist())


def test_plan_valid_at_start_is_included(engine: Engine, tmp_path: Path) -> None:
    _plan(engine, 1, VON - 5 * H, VON + 1 * H)  # älter, auch noch gültig
    _plan(engine, 2, VON - 2 * H, VON + 1 * H)
    _plan(engine, 3, VON + 10 * S, VON + 2 * H)
    _plan(engine, 4, BIS, BIS + H)
    with engine.begin() as conn:
        conn.execute(insert(plan_inputs_table).values(plan_id=2, data={"in": 1}))
    plans = _lines(_package(engine, tmp_path), "plaene.jsonl")
    assert [p["id"] for p in plans] == [2, 3]
    assert plans[0]["inputs"] == {"in": 1} and plans[1]["inputs"] is None


def test_expired_plan_before_start_is_not_included(engine: Engine, tmp_path: Path) -> None:
    _plan(engine, 1, VON - 3 * H, VON - H)
    assert _lines(_package(engine, tmp_path), "plaene.jsonl") == []


def test_settings_version_valid_at_start_and_changes(engine: Engine, tmp_path: Path) -> None:
    _settings(engine, 3, VON - 3 * H)
    _settings(engine, 4, VON - H)
    _settings(engine, 5, VON + H / 2)
    _settings(engine, 6, BIS)
    rows = _lines(_package(engine, tmp_path), "einstellungen.jsonl")
    assert [r["version"] for r in rows] == [4, 5]
    assert rows[0]["settings"] == {"v": 4} and rows[0]["actor"] == "admin"


def test_overlapping_sessions_and_findings(engine: Engine, tmp_path: Path) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(charging_session),
            [
                {
                    "id": 1,
                    "wallbox": "a",
                    "vehicle": "v",
                    "start": VON - 2 * H,
                    "end": None,
                    "last_seen": VON,
                },
                {
                    "id": 2,
                    "wallbox": "a",
                    "vehicle": "v",
                    "start": VON - 3 * H,
                    "end": VON - H,
                    "last_seen": VON - H,
                },
                {
                    "id": 3,
                    "wallbox": "a",
                    "vehicle": "v",
                    "start": BIS,
                    "end": None,
                    "last_seen": BIS,
                },
            ],
        )
        conn.execute(
            insert(planned_charge),
            [
                {
                    "id": 1,
                    "session_id": 1,
                    "vehicle": "v",
                    "target_soc_pct": 80.0,
                    "departure_at": BIS + 20 * H,
                    "started_at": VON,
                    "start_soc_pct": 10.0,
                    "start_soc_source": "api",
                    "feasible": True,
                    "outcome": "open",
                },
                {
                    "id": 2,
                    "session_id": 2,
                    "vehicle": "v",
                    "target_soc_pct": 80.0,
                    "departure_at": BIS + 30 * H,
                    "started_at": VON,
                    "start_soc_pct": 10.0,
                    "start_soc_source": "api",
                    "feasible": True,
                    "outcome": "open",
                },
            ],
        )
        conn.execute(
            insert(ops_finding),
            [
                {
                    "id": 1,
                    "day": "2026-12-05",
                    "rule": "r",
                    "level": "warn",
                    "start": VON - 2 * H,
                    "end": None,
                    "text": "offen",
                    "data": {},
                },
                {
                    "id": 2,
                    "day": "2026-12-05",
                    "rule": "r",
                    "level": "warn",
                    "start": VON - 3 * H,
                    "end": VON,
                    "text": "vorbei",
                    "data": {},
                },
            ],
        )
        conn.execute(
            insert(grid_outage),
            [
                {
                    "id": 1,
                    "start": VON - H,
                    "end": VON + H,
                    "end_estimated": False,
                    "load_wh": 1.0,
                    "covered_s": 1.0,
                },
                {
                    "id": 2,
                    "start": VON - 3 * H,
                    "end": VON - H,
                    "end_estimated": False,
                    "load_wh": 1.0,
                    "covered_s": 1.0,
                },
            ],
        )
    z = _package(engine, tmp_path)
    lad = _lines(z, "ladungen.jsonl")
    assert [(r["tabelle"], r["id"]) for r in lad] == [
        ("charging_session", 1),
        ("planned_charge", 1),
    ]
    assert [r["id"] for r in _lines(z, "auffaelligkeiten.jsonl")] == [1]
    assert [r["id"] for r in _lines(z, "netzausfaelle.jsonl")] == [1]


def test_assignment_includes_last_before_window_per_wallbox(engine: Engine, tmp_path: Path) -> None:
    rows = [
        (VON - 3 * H, "a", "old"),
        (VON - H, "a", "last_a"),
        (VON - 2 * H, "b", "last_b"),
        (VON + H / 2, "a", "inside"),
        (BIS, "b", "after"),
    ]
    with engine.begin() as conn:
        for ts, wb, occ in rows:
            conn.execute(
                insert(assignment_log).values(ts=ts, wallbox=wb, occupant=occ, kind="vehicle")
            )
    got = _lines(_package(engine, tmp_path), "zuordnung.jsonl")
    assert sorted(r["occupant"] for r in got) == ["inside", "last_a", "last_b"]
    assert [r["occupant"] for r in got] == ["last_b", "last_a", "inside"]


def test_csv_parts_filter_on_slot_start_and_header(engine: Engine, tmp_path: Path) -> None:
    with engine.begin() as conn:
        for i, ts in enumerate([VON - 15 * 60 * S, VON, BIS - 15 * 60 * S, BIS]):
            conn.execute(
                insert(ledger_slot).values(
                    slot_start=ts,
                    covered_s=900.0,
                    flows_wh={"a": i},
                    counters=None,
                    import_wh=1.0,
                    export_wh=0.0,
                    import_price_ct=None,
                    origin="live",
                    updated_at=NOW,
                )
            )
            conn.execute(
                insert(price_slot).values(
                    slot_start=ts, spot_net_ct=3.0, origin="primary", updated_at=NOW
                )
            )
    z = _package(engine, tmp_path)
    lines = z.read("abrechnung.csv").decode().splitlines()
    assert lines[0] == (
        "slot_start,covered_s,flows_wh,counters,import_wh,export_wh,import_price_ct,origin,"
        "updated_at"
    )
    assert len(lines) == 3
    assert '"{""a"":1}"' in lines[1]  # kompaktes JSON
    assert len(z.read("preise.csv").decode().splitlines()) == 3
    assert len(z.read("prognosen.csv").decode().splitlines()) == 1  # nur Kopfzeile


def test_never_reads_user_tables(engine: Engine, tmp_path: Path) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(user_table).values(
                username="u",
                password_hash="HASH-GEHEIM-123",
                role="admin",
                totp_enabled=False,
                created_at=VON,
                updated_at=VON,
            )
        )
    z = _package(engine, tmp_path)
    for name in z.namelist():
        assert b"HASH-GEHEIM-123" not in z.read(name)


def test_empty_window_still_writes_headers(engine: Engine, tmp_path: Path) -> None:
    z = _package(engine, tmp_path)
    assert z.read("abrechnung.csv").decode().splitlines()[0].startswith("slot_start,")
    manifest = json.loads(z.read("manifest.json"))
    parts = {p["datei"]: p["zeilen"] for p in manifest["teile"]}
    assert parts["abrechnung.csv"] == 0 and DB_PARTS == set(parts)
    assert manifest["fehlend"] == []


def test_decision_records_in_window_ordered(engine: Engine) -> None:
    def row(i: int, ts: datetime) -> dict[str, Any]:
        return {
            "id": f"d{i}", "ts": ts, "actuator": "a", "kind": "k", "requested": None,
            "applied": None, "dry_run": False, "outcome": "o", "result": "ok", "codes": [],
            "text": "t", "inputs": {"x": 1},
        }  # fmt: skip

    with engine.begin() as conn:
        conn.execute(
            insert(decision_table),
            [row(1, BIS - S), row(2, VON - S), row(3, VON), row(4, BIS)],
        )
    got = decision_records(engine, WINDOW)
    assert [r["id"] for r in got] == ["d3", "d1"]
    assert got[0]["inputs"] == {"x": 1} and got[0]["ts"] == VON


def test_works_with_readonly_engine(engine: Engine, tmp_path: Path) -> None:
    _audit(engine, VON, "x")
    ro = open_database_readonly(tmp_path / "bindaems.sqlite3")
    assert [r["action"] for r in _lines(_package(ro, tmp_path), "audit.jsonl")] == ["x"]
    ro.dispose()


def test_db_error_becomes_missing_part(tmp_path: Path) -> None:
    ro = open_database_readonly(tmp_path / "gibt-es-nicht.sqlite3")
    z = _package(ro, tmp_path)
    manifest = json.loads(z.read("manifest.json"))
    assert {m["teil"] for m in manifest["fehlend"]} == DB_PARTS
    assert all("Datenbank" in m["grund"] for m in manifest["fehlend"])
    assert manifest["teile"] == []


def test_slot_tables_include_the_quarter_hour_containing_von(
    engine: Engine, tmp_path: Path
) -> None:
    von = datetime(2026, 12, 5, 17, 7, tzinfo=UTC)
    window = IncidentWindow(von, BIS)
    slots = [datetime(2026, 12, 5, 16, 45, tzinfo=UTC), datetime(2026, 12, 5, 17, 0, tzinfo=UTC)]
    with engine.begin() as conn:
        for ts in slots:
            conn.execute(
                insert(price_slot).values(
                    slot_start=ts, spot_net_ct=3.0, origin="primary", updated_at=NOW
                )
            )
    path = tmp_path / "p.zip"
    with PackageWriter(path, window, Redactor([]), source="cli", note=None, created=NOW) as out:
        write_db_parts(engine, window, out)
    lines = zipfile.ZipFile(path).read("preise.csv").decode().splitlines()
    assert len(lines) == 2  # Kopfzeile + der Slot 17:00, der die Zeit 17:07 enthält
    assert lines[1].startswith("2026-12-05T17:00:00Z")
