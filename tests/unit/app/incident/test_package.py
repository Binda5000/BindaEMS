"""Tests für den Paketschreiber des Vorfall-Pakets."""

import json
import zipfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import Path

import pytest

from bindaems.app.incident.package import PackageWriter
from bindaems.app.incident.redact import REDACTED, Redactor
from bindaems.app.incident.window import IncidentWindow

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
WINDOW = IncidentWindow(
    datetime(2026, 12, 5, 17, 0, tzinfo=UTC), datetime(2026, 12, 5, 18, 0, tzinfo=UTC)
)


def _writer(path: Path, redactor: Redactor | None = None, note: str | None = None) -> PackageWriter:
    return PackageWriter(
        path, WINDOW, redactor or Redactor([]), source="cli", note=note, created=NOW
    )


def test_manifest_lists_parts_rows_and_missing(tmp_path: Path) -> None:
    path = tmp_path / "p.zip"
    with PackageWriter(
        path, WINDOW, Redactor([]), source="cli", note="e-Golf lädt", created=NOW
    ) as p:
        p.jsonl("audit.jsonl", [{"a": 1}, {"a": 2}])
        p.missing("messwerte", "InfluxDB nicht erreichbar: Timeout")
    m = json.loads(zipfile.ZipFile(path).read("manifest.json"))
    assert m["format"] == 1 and m["teile"] == [{"datei": "audit.jsonl", "zeilen": 2}]
    assert m["fehlend"] == [{"teil": "messwerte", "grund": "InfluxDB nicht erreichbar: Timeout"}]
    assert m["von"] == "2026-12-05T17:00:00Z" and m["erstellt"] == "2026-12-06T12:00:00Z"
    assert m["aufloesung"] == "roh" and m["quelle"] == "cli"
    readme = zipfile.ZipFile(path).read("LIESMICH.md").decode()
    assert "e-Golf lädt" in readme
    assert "InfluxDB nicht erreichbar: Timeout" in readme
    assert "18:00" in readme and "Rohwerte" in readme


def test_readme_without_note_and_missing(tmp_path: Path) -> None:
    path = tmp_path / "p.zip"
    with _writer(path) as p:
        p.set_versions({"app": "0.1.0"})
        p.text("a.txt", "x\ny\n")
    z = zipfile.ZipFile(path)
    readme = z.read("LIESMICH.md").decode()
    assert "**Anlass:** —" in readme and "nichts" in readme and "- app: 0.1.0" in readme
    assert "| a.txt | 2 |" in readme


def test_text_rows_override(tmp_path: Path) -> None:
    path = tmp_path / "p.zip"
    with _writer(path) as p:
        p.text("a.txt", "x\ny", rows=7)
    assert json.loads(zipfile.ZipFile(path).read("manifest.json"))["teile"][0]["zeilen"] == 7


class Color(Enum):
    RED = "rot"


def test_jsonl_serialisation(tmp_path: Path) -> None:
    path = tmp_path / "p.zip"
    rec = {
        "t": datetime(2026, 12, 5, 18, 0, tzinfo=UTC),
        "f": datetime(2026, 12, 5, 18, 0, 0, 500000),
        "d": Decimal("1.50"),
        "e": Color.RED,
        "s": "ä",
    }
    with _writer(path) as p:
        p.jsonl("x.jsonl", [rec])
    line = zipfile.ZipFile(path).read("x.jsonl").decode()
    assert json.loads(line) == {
        "t": "2026-12-05T18:00:00Z",
        "f": "2026-12-05T18:00:00.500000Z",
        "d": "1.50",
        "e": "rot",
        "s": "ä",
    }


def test_unserialisable_value_raises_and_zip_stays_closed(tmp_path: Path) -> None:
    path = tmp_path / "p.zip"
    with pytest.raises(TypeError), _writer(path) as p:
        p.jsonl("x.jsonl", [{"a": object()}])
    assert zipfile.is_zipfile(path)


def test_csv_cells(tmp_path: Path) -> None:
    path = tmp_path / "p.zip"
    with _writer(path) as p:
        n = p.csv(
            "m.csv", ["time", "v", "n"], [[datetime(2026, 12, 5, 18, 0, tzinfo=UTC), 1.5, None]]
        )
    assert n == 1
    assert zipfile.ZipFile(path).read("m.csv").decode() == "time,v,n\n2026-12-05T18:00:00Z,1.5,\n"


def test_csv_without_rows_keeps_header(tmp_path: Path) -> None:
    path = tmp_path / "p.zip"
    with _writer(path) as p:
        assert p.csv("m.csv", ["time", "v"], []) == 0
    z = zipfile.ZipFile(path)
    assert z.read("m.csv") == b"time,v\n"
    assert json.loads(z.read("manifest.json"))["teile"] == [{"datei": "m.csv", "zeilen": 0}]


def test_no_secret_in_any_member(tmp_path: Path) -> None:
    path = tmp_path / "p.zip"
    with _writer(path, Redactor(["geheim-123"]), note="Notiz geheim-123") as p:
        p.csv("m.csv", ["a"], [["x geheim-123 y"]])
        p.jsonl("j.jsonl", [{"k": "geheim-123"}])
        p.text("t.txt", "zeile geheim-123\n")
        p.missing("teil", "Fehler geheim-123")
        p.set_versions({"v": "geheim-123"})
    z = zipfile.ZipFile(path)
    assert z.namelist()
    for name in z.namelist():
        assert b"geheim-123" not in z.read(name), name
    assert REDACTED.encode() in z.read("LIESMICH.md")
    assert REDACTED.encode() in z.read("m.csv")


def test_secret_with_quote_and_backslash_is_redacted_in_jsonl_and_csv(tmp_path: Path) -> None:
    secret = 'ge"heim\\42x'
    path = tmp_path / "p.zip"
    with _writer(path, Redactor([secret])) as p:
        p.jsonl("j.jsonl", [{"k": secret}])
        p.csv("m.csv", ["a"], [[f"vor {secret} nach"]])
    z = zipfile.ZipFile(path)
    forbidden = [secret, json.dumps(secret)[1:-1], secret.replace('"', '""')]
    for name in ("j.jsonl", "m.csv"):
        data = z.read(name).decode()
        for form in forbidden:
            assert form not in data, (name, form)
        assert REDACTED in data


def test_exception_leaves_closed_file_without_summary(tmp_path: Path) -> None:
    path = tmp_path / "p.zip"
    with pytest.raises(RuntimeError, match="boom"), _writer(path) as p:
        p.text("a.txt", "x")
        raise RuntimeError("boom")
    assert "manifest.json" not in zipfile.ZipFile(path).namelist()


def test_use_outside_context_fails(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError):
        _writer(tmp_path / "p.zip").text("a", "b")


def test_old_window_states_effective_resolution_from_long_rp(tmp_path: Path) -> None:
    old = IncidentWindow(NOW - timedelta(days=100, hours=1), NOW - timedelta(days=100))
    path = tmp_path / "p.zip"
    with PackageWriter(path, old, Redactor([]), source="cli", note=None, created=NOW):
        pass
    z = zipfile.ZipFile(path)
    assert json.loads(z.read("manifest.json"))["aufloesung"] == "1min"
    readme = z.read("LIESMICH.md").decode()
    assert "1-Minuten-Mittel" in readme and "RP long" in readme
    assert "Rohwerte" not in readme
