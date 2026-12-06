"""Messwerte aus InfluxDB für das Vorfall-Paket: je Measurement eine CSV, in Stunden abgefragt."""

import asyncio
import json
import re
import tempfile
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx

from bindaems.app.history.influx import (
    RP_LONG,
    RP_RAW,
    InfluxQueryError,
    InfluxReader,
    Series,
    quote_ident,
)
from bindaems.app.incident.package import PackageWriter
from bindaems.app.incident.window import IncidentWindow

_CHUNK: Final = timedelta(hours=1)
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_MEAN_PREFIX: Final = "mean_"
_GROUP_STEP: Final = {"10s": "10s", "1min": "1m"}
_UNSAFE_NAME: Final = re.compile(r"[^A-Za-z0-9_.-]")


def _literal(moment: datetime) -> str:
    """Zeitpunkt als RFC-3339-Literal in UTC für InfluxQL."""
    return "'" + moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") + "'"


def chunks(window: IncidentWindow) -> list[tuple[datetime, datetime]]:
    """Teilt ``[von, bis)`` ab ``von`` in Stücke zu einer Stunde; das letzte endet bei ``bis``."""
    result: list[tuple[datetime, datetime]] = []
    start = window.von
    while start < window.bis:
        end = min(start + _CHUNK, window.bis)
        result.append((start, end))
        start = end
    return result


def _query(
    window: IncidentWindow, rp: str, measurement: str, a: datetime, b: datetime, now: datetime
) -> str:
    source = f"{quote_ident(rp)}.{quote_ident(measurement)}"
    span = f"WHERE time >= {_literal(a)} AND time < {_literal(b)}"
    resolution = window.effective_resolution(now)
    if resolution == "roh":
        return f"SELECT * FROM {source} {span} GROUP BY *"  # noqa: S608
    step = _GROUP_STEP[resolution]
    return (
        f"SELECT mean(*) FROM {source} {span} "  # noqa: S608
        f"GROUP BY time({step}), * fill(none)"
    )


def _field_name(column: str, mean: bool) -> str:
    return column.removeprefix(_MEAN_PREFIX) if mean else column


def _flatten(series: list[Series], mean: bool) -> list[tuple[int, dict[str, str], dict[str, Any]]]:
    """Alle Zeilen eines Stücks als (Zeit in ms, Tags, Felder), nach Zeit und Tags sortiert."""
    rows: list[tuple[int, dict[str, str], dict[str, Any]]] = []
    for item in series:
        if "time" not in item.columns:
            continue
        names = [_field_name(c, mean) for c in item.columns]
        t_index = item.columns.index("time")
        tags = dict(item.tags)
        for values in item.values:
            fields = {
                name: value
                for i, (name, value) in enumerate(zip(names, values, strict=False))
                if i != t_index and value is not None
            }
            rows.append((int(values[t_index]), tags, fields))
    rows.sort(key=lambda r: (r[0], sorted(r[1].items())))
    return rows


async def _measurement_csv(
    reader: InfluxReader,
    window: IncidentWindow,
    rp: str,
    measurement: str,
    out: PackageWriter,
    now: datetime,
) -> None:
    """Fragt ein Measurement stundenweise ab, spoolt die Zeilen und schreibt sie einmal als CSV."""
    mean = window.effective_resolution(now) != "roh"
    tag_keys: set[str] = set()
    field_keys: set[str] = set()
    with tempfile.TemporaryFile("w+", encoding="utf-8", newline="") as spool:
        for a, b in chunks(window):
            series = await reader.query(_query(window, rp, measurement, a, b, now))
            for row in _flatten(series, mean):
                tag_keys.update(row[1])
                field_keys.update(row[2])
                spool.write(json.dumps(row, ensure_ascii=False) + "\n")
        tags = sorted(tag_keys)
        fields = sorted(field_keys)

        def rows() -> Any:
            spool.seek(0)
            for line in spool:
                ms, row_tags, row_fields = json.loads(line)
                yield [
                    _EPOCH + timedelta(milliseconds=ms),
                    *(row_tags.get(k, "") for k in tags),
                    *(row_fields.get(k) for k in fields),
                ]

        name = _UNSAFE_NAME.sub("_", measurement)
        # zeilenweise Schwärzung und Deflate sind rechenintensiv: nicht im Ereignisschleifen-Thread
        await asyncio.to_thread(out.csv, f"messwerte/{name}.csv", ["time", *tags, *fields], rows())


async def write_influx_parts(
    reader: InfluxReader, window: IncidentWindow, out: PackageWriter, now: datetime
) -> None:
    """Schreibt je Measurement ``messwerte/<m>.csv``; Fehler werden zu fehlenden Teilen."""
    rp = RP_LONG if window.use_long_rp(now) else RP_RAW
    try:
        listing = await reader.query("SHOW MEASUREMENTS")
    except (InfluxQueryError, httpx.HTTPError) as exc:
        out.missing("messwerte", f"InfluxDB: {exc}")
        return
    measurements = sorted({str(v[0]) for s in listing for v in s.values if v})
    for measurement in measurements:
        try:
            await _measurement_csv(reader, window, rp, measurement, out, now)
        except (InfluxQueryError, httpx.HTTPError) as exc:
            name = _UNSAFE_NAME.sub("_", measurement)
            out.missing(f"messwerte/{name}.csv", f"InfluxDB: {exc}")
