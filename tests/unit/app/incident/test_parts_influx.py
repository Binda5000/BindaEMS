import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from bindaems.app.history.influx import InfluxQueryError, Series
from bindaems.app.incident.package import PackageWriter
from bindaems.app.incident.parts_influx import write_influx_parts
from bindaems.app.incident.redact import Redactor
from bindaems.app.incident.window import IncidentWindow

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


class FakeReader:
    def __init__(self, measurements: list[str], handler: Any = None, show_error: Any = None):
        self.measurements = measurements
        self.handler = handler
        self.show_error = show_error
        self.queries: list[str] = []

    async def query(self, q: str, *, database: str | None = None) -> list[Series]:
        self.queries.append(q)
        if q.startswith("SHOW"):
            if self.show_error:
                raise self.show_error
            return [Series("measurements", {}, ["name"], [[m] for m in self.measurements])]
        return self.handler(q) if self.handler else []


async def _build(
    tmp_path: Path, reader: Any, window: IncidentWindow, name: str = "p.zip"
) -> zipfile.ZipFile:
    path = tmp_path / name
    with PackageWriter(path, window, Redactor([]), source="cli", note=None, created=NOW) as out:
        await write_influx_parts(reader, window, out, NOW)
    return zipfile.ZipFile(path)


def _window(hours: float, end: datetime = NOW - timedelta(hours=1)) -> IncidentWindow:
    return IncidentWindow(von=end - timedelta(hours=hours), bis=end)


async def test_influx_queries_in_hour_chunks(tmp_path: Path) -> None:
    from bindaems.app.incident import parts_influx

    window = _window(2.5, datetime(2026, 12, 5, 19, 30, tzinfo=UTC))
    reader = FakeReader(["a"])
    path = tmp_path / "p.zip"
    with PackageWriter(path, window, Redactor([]), source="cli", note=None, created=NOW) as out:
        await parts_influx.write_influx_parts(reader, window, out, NOW)
    q = reader.queries[1:]
    assert len(q) == 3
    assert q[0] == (
        'SELECT * FROM "raw"."a" WHERE time >= \'2026-12-05T17:00:00Z\' '
        "AND time < '2026-12-05T18:00:00Z' GROUP BY *"
    )
    assert "time >= '2026-12-05T19:00:00Z' AND time < '2026-12-05T19:30:00Z'" in q[2]
    with zipfile.ZipFile(path) as zf:
        assert zf.read("messwerte/a.csv").decode() == "time\n"


async def test_mean_columns_are_renamed_and_sorted(tmp_path: Path) -> None:
    def handler(q: str) -> list[Series]:
        assert "mean(*)" in q and "GROUP BY time(10s), * fill(none)" in q
        return [
            Series("m", {"source": "x", "id": "1"}, ["time", "mean_p_w"], [[1796486400000, 5.0]])
        ]

    window = _window(5)
    reader = FakeReader(["m"], handler)
    zf = await _build(tmp_path, reader, window)
    lines = zf.read("messwerte/m.csv").decode().splitlines()
    assert lines[0] == "time,id,source,p_w"
    assert lines[1] == "2026-12-05T16:00:00Z,1,x,5.0"


async def test_long_rp_for_old_window(tmp_path: Path) -> None:
    window = IncidentWindow(von=NOW - timedelta(days=100, hours=1), bis=NOW - timedelta(days=100))
    reader = FakeReader(["m"])
    await _build(tmp_path, reader, window)
    assert all('"long"."m"' in q for q in reader.queries[1:])
    assert reader.queries[1:]


async def test_influx_timeout_is_part_error(tmp_path: Path) -> None:
    def handler(q: str) -> list[Series]:
        if '"bad"' in q:
            raise httpx.ReadTimeout("zu langsam")
        return [Series("good", {}, ["time", "v"], [[1796486400000, 1]])]

    zf = await _build(tmp_path, FakeReader(["bad", "good"], handler), _window(1))
    names = zf.namelist()
    assert "messwerte/good.csv" in names and "messwerte/bad.csv" not in names
    manifest = zf.read("manifest.json").decode()
    assert "messwerte/bad.csv" in manifest and "zu langsam" in manifest


async def test_show_measurements_failure_marks_whole_part(tmp_path: Path) -> None:
    reader = FakeReader([], show_error=InfluxQueryError("kaputt"))
    zf = await _build(tmp_path, reader, _window(1))
    assert not [n for n in zf.namelist() if n.startswith("messwerte")]
    assert '"teil": "messwerte"' in zf.read("manifest.json").decode()
    reader2 = FakeReader([], show_error=httpx.ConnectError("x"))
    zf2 = await _build(tmp_path, reader2, _window(1), "q.zip")
    assert '"teil": "messwerte"' in zf2.read("manifest.json").decode()


async def test_fields_union_over_chunks(tmp_path: Path) -> None:
    def handler(q: str) -> list[Series]:
        if "2026-12-06T10:00:00Z" in q.split("AND")[0]:
            return [Series("m", {}, ["time", "b", "a"], [[1796551200000, 2, 1]])]
        return [Series("m", {}, ["time", "a"], [[1796547600000, 7]])]

    window = _window(2, datetime(2026, 12, 6, 11, 0, tzinfo=UTC))
    zf = await _build(tmp_path, FakeReader(["m/x"], handler), window)
    assert zf.namelist()[0] == "messwerte/m_x.csv"
    lines = zf.read("messwerte/m_x.csv").decode().splitlines()
    assert lines == ["time,a,b", "2026-12-06T09:00:00Z,7,", "2026-12-06T10:00:00Z,1,2"]


async def test_old_window_queries_one_minute_means(tmp_path: Path) -> None:
    window = IncidentWindow(von=NOW - timedelta(days=100, hours=1), bis=NOW - timedelta(days=100))
    reader = FakeReader(["m"])
    await _build(tmp_path, reader, window)
    assert all("mean(*)" in q and "time(1m)" in q for q in reader.queries[1:])


async def test_csv_is_written_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    seen: list[int] = []
    original = PackageWriter.csv

    def spy(self: PackageWriter, *args: Any, **kwargs: Any) -> int:
        seen.append(threading.get_ident())
        return original(self, *args, **kwargs)

    monkeypatch.setattr(PackageWriter, "csv", spy)
    await _build(tmp_path, FakeReader(["m"]), _window(1))
    assert seen and all(ident != threading.get_ident() for ident in seen)
