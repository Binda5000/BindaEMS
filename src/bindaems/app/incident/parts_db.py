"""Teile des Vorfall-Pakets aus der Datenbank der app (nur ``SELECT``)."""

import json
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta
from typing import Any, Final

from sqlalchemy import Engine, Select, Table, and_, or_, select
from sqlalchemy.exc import SQLAlchemyError

from bindaems.app.db.schema import (
    assignment_log,
    audit_log,
    charging_session,
    decision_table,
    forecast_record,
    grid_outage,
    ledger_slot,
    ops_finding,
    plan_inputs_table,
    plan_table,
    planned_charge,
    price_slot,
    settings_version,
    weather_slot,
)
from bindaems.app.incident.package import PackageWriter
from bindaems.app.incident.window import IncidentWindow
from bindaems.shared.timeutil import LOCAL_TZ

Record = dict[str, Any]

_CHARGE_MARGIN: Final = timedelta(days=1)


def _rows(engine: Engine, stmt: Select[Any]) -> list[Record]:
    with engine.connect() as conn:
        return [dict(row) for row in conn.execute(stmt).mappings()]


def _overlap(table: Table, w: IncidentWindow) -> Any:
    """Bedingung „überlappt das Fenster“: ``start < bis`` und ``end`` leer oder ``> von``."""
    return and_(
        table.c.start < w.bis,
        or_(table.c["end"].is_(None), table.c["end"] > w.von),
    )


def decision_records(engine: Engine, window: IncidentWindow) -> list[Record]:
    """Zeilen der Tabelle ``decision`` in ``[von, bis)``, nach ``ts`` aufsteigend."""
    stmt = (
        select(decision_table)
        .where(decision_table.c.ts >= window.von, decision_table.c.ts < window.bis)
        .order_by(decision_table.c.ts, decision_table.c.seq)
    )
    return _rows(engine, stmt)


def _settings(engine: Engine, w: IncidentWindow) -> list[Record]:
    t = settings_version
    at_start = (
        select(t.c.version)
        .where(t.c.created_at <= w.von)
        .order_by(t.c.created_at.desc(), t.c.version.desc())
        .limit(1)
        .scalar_subquery()
    )
    stmt = (
        select(t)
        .where(or_(t.c.version == at_start, and_(t.c.created_at >= w.von, t.c.created_at < w.bis)))
        .order_by(t.c.created_at, t.c.version)
    )
    out = _rows(engine, stmt)
    for row in out:
        row["settings"] = row.pop("data")
    return out


def _plans(engine: Engine, w: IncidentWindow) -> list[Record]:
    t = plan_table
    at_start = (
        select(t.c.id)
        .where(t.c.created_at <= w.von, t.c.valid_until > w.von)
        .order_by(t.c.created_at.desc(), t.c.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    stmt = (
        select(t, plan_inputs_table.c.data.label("inputs"))
        .select_from(t.outerjoin(plan_inputs_table, plan_inputs_table.c.plan_id == t.c.id))
        .where(or_(t.c.id == at_start, and_(t.c.created_at >= w.von, t.c.created_at < w.bis)))
        .order_by(t.c.created_at, t.c.id)
    )
    return _rows(engine, stmt)


def _floor_15min(moment: datetime) -> datetime:
    return moment.replace(minute=moment.minute // 15 * 15, second=0, microsecond=0)


def _by_time(table: Table, column: str, w: IncidentWindow, *, slots: bool = False) -> Select[Any]:
    """Zeilen in ``[von, bis)``; bei Slot-Tabellen auch der Slot, der ``von`` enthält."""
    col = table.c[column]
    start = _floor_15min(w.von) if slots else w.von
    return select(table).where(col >= start, col < w.bis).order_by(col, *table.primary_key.columns)


def _charges(engine: Engine, w: IncidentWindow) -> list[Record]:
    sessions = _rows(
        engine,
        select(charging_session)
        .where(_overlap(charging_session, w))
        .order_by(charging_session.c.start, charging_session.c.id),
    )
    planned = _rows(
        engine,
        select(planned_charge)
        .where(
            planned_charge.c.departure_at >= w.von - _CHARGE_MARGIN,
            planned_charge.c.departure_at <= w.bis + _CHARGE_MARGIN,
        )
        .order_by(planned_charge.c.departure_at, planned_charge.c.id),
    )
    return [{"tabelle": "charging_session", **r} for r in sessions] + [
        {"tabelle": "planned_charge", **r} for r in planned
    ]


def _assignments(engine: Engine, w: IncidentWindow) -> list[Record]:
    t = assignment_log
    with engine.connect() as conn:
        wallboxes = conn.execute(select(t.c.wallbox).distinct().order_by(t.c.wallbox)).scalars()
        before = [
            row
            for wallbox in list(wallboxes)
            for row in conn.execute(
                select(t)
                .where(t.c.wallbox == wallbox, t.c.ts < w.von)
                .order_by(t.c.ts.desc(), t.c.id.desc())
                .limit(1)
            ).mappings()
        ]
        inside = conn.execute(_by_time(t, "ts", w))
        rows = [dict(r) for r in before] + [dict(r) for r in inside.mappings()]
    return sorted(rows, key=lambda r: (r["ts"], r["id"]))


def _findings(engine: Engine, w: IncidentWindow) -> list[Record]:
    t = ops_finding
    local_from = w.von.astimezone(LOCAL_TZ).date().isoformat()
    local_to = w.bis.astimezone(LOCAL_TZ).date().isoformat()
    # Ohne Zeitangabe (``start`` leer) zählt der lokale Tag
    cond = or_(
        _overlap(t, w),
        and_(t.c.start.is_(None), t.c.day >= local_from, t.c.day <= local_to),
    )
    return _rows(engine, select(t).where(cond).order_by(t.c.start, t.c.id))


def _outages(engine: Engine, w: IncidentWindow) -> list[Record]:
    t = grid_outage
    return _rows(engine, select(t).where(_overlap(t, w)).order_by(t.c.start, t.c.id))


def _csv_cell(value: Any) -> Any:
    if isinstance(value, dict | list):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return value


def _csv_rows(columns: Sequence[str], records: Iterable[Record]) -> Iterable[list[Any]]:
    return ([_csv_cell(r[c]) for c in columns] for r in records)


def write_db_parts(engine: Engine, window: IncidentWindow, out: PackageWriter) -> None:
    """Schreibt die Teile aus der Datenbank; ein Fehler fehlt nur seinen Teil.

    ``entscheidungen.jsonl`` schreibt der Aufrufer (Datenbank und core zusammen), siehe
    ``decision_records``. Gelesen werden nie ``user``, ``session`` und ``login_failure``.
    """

    def jsonl(
        name: str, fetch: Callable[[Engine, IncidentWindow], list[Record]]
    ) -> Callable[[], None]:
        def run() -> None:
            out.jsonl(name, fetch(engine, window))

        return run

    def csv(name: str, table: Table, column: str = "slot_start") -> Callable[[], None]:
        def run() -> None:
            columns = [c.name for c in table.columns]
            records = _rows(engine, _by_time(table, column, window, slots=True))
            out.csv(name, columns, _csv_rows(columns, records))

        return run

    parts: list[tuple[str, Callable[[], None]]] = [
        ("einstellungen.jsonl", jsonl("einstellungen.jsonl", _settings)),
        ("plaene.jsonl", jsonl("plaene.jsonl", _plans)),
        ("audit.jsonl", jsonl("audit.jsonl", lambda e, w: _rows(e, _by_time(audit_log, "ts", w)))),
        ("abrechnung.csv", csv("abrechnung.csv", ledger_slot)),
        ("preise.csv", csv("preise.csv", price_slot)),
        ("prognosen.csv", csv("prognosen.csv", forecast_record)),
        ("wetter.csv", csv("wetter.csv", weather_slot)),
        ("ladungen.jsonl", jsonl("ladungen.jsonl", _charges)),
        ("zuordnung.jsonl", jsonl("zuordnung.jsonl", _assignments)),
        ("auffaelligkeiten.jsonl", jsonl("auffaelligkeiten.jsonl", _findings)),
        ("netzausfaelle.jsonl", jsonl("netzausfaelle.jsonl", _outages)),
    ]
    for name, run in parts:
        try:
            run()
        except SQLAlchemyError as exc:
            out.missing(name, f"Datenbankfehler: {exc}")
