"""Streamender ZIP-Schreiber für das Vorfall-Paket (Manifest, LIESMICH, Schwärzung)."""

import csv
import io
import json
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from types import TracebackType
from typing import IO, Any, Final, Literal, Self

from bindaems.app.incident.redact import Redactor
from bindaems.app.incident.window import IncidentWindow, Resolution
from bindaems.shared.timeutil import LOCAL_TZ

FORMAT_VERSION: Final = 1
_RESOLUTION_LABEL: Final[dict[Resolution, str]] = {
    "roh": "Rohwerte",
    "10s": "10-Sekunden-Mittel",
    "1min": "1-Minuten-Mittel",
}
_SOURCE_LABEL: Final = {"ui": "Oberfläche (Seite „System“)", "cli": "Befehl (vorfall.sh)"}


def _iso(value: datetime) -> str:
    """UTC-ISO-8601 mit ``Z``; Bruchteile von Sekunden nur, wenn nicht null."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    text = value.astimezone(UTC).isoformat()
    return text.removesuffix("+00:00") + "Z"


def _json_default(value: object) -> Any:
    if isinstance(value, datetime):
        return _iso(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"Nicht serialisierbar: {type(value).__name__}")


def _dumps(value: object, **kwargs: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=_json_default, **kwargs)


def _cell(value: object) -> object:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return _iso(value)
    if isinstance(value, Enum):
        return value.value
    return value


class PackageWriter:
    """Schreibt Teile zeilenweise in ein ZIP und ergänzt beim Schließen Manifest und LIESMICH."""

    def __init__(
        self,
        path: Path,
        window: IncidentWindow,
        redactor: Redactor,
        *,
        source: Literal["ui", "cli"],
        note: str | None,
        created: datetime,
    ) -> None:
        self._path = path
        self._window = window
        self._redactor = redactor
        self._source = source
        self._note = note
        self._created = created
        self._zip: zipfile.ZipFile | None = None
        self._parts: list[dict[str, Any]] = []
        self._missing: list[dict[str, str]] = []
        self._versions: Mapping[str, Any] = {}

    def __enter__(self) -> Self:
        self._zip = zipfile.ZipFile(self._path, "w", zipfile.ZIP_DEFLATED)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        zf = self._zf()
        try:
            if exc_type is None:
                self._write_summary()
        finally:
            zf.close()

    def _zf(self) -> zipfile.ZipFile:
        if self._zip is None:
            raise RuntimeError("PackageWriter wird nur als Kontextmanager benutzt.")
        return self._zip

    def _write_line(self, stream: IO[bytes], line: str) -> None:
        stream.write(self._redactor.bytes(line.encode()))

    def text(self, name: str, content: str, rows: int | None = None) -> None:
        """Schreibt einen Textteil; ``rows`` ist sonst die Zeilenzahl von ``content``."""
        with self._zf().open(name, "w") as stream:
            for line in content.splitlines(keepends=True):
                self._write_line(stream, line)
        self._parts.append(
            {"datei": name, "zeilen": len(content.splitlines()) if rows is None else rows}
        )

    def lines(self, name: str, lines: Iterable[str]) -> int:
        """Schreibt fertige Zeilen (ohne Zeilenende) gestreamt; gibt deren Anzahl zurück."""
        count = 0
        with self._zf().open(name, "w") as stream:
            for line in lines:
                self._write_line(stream, line + "\n")
                count += 1
        self._parts.append({"datei": name, "zeilen": count})
        return count

    def jsonl(self, name: str, records: Iterable[Mapping[str, Any]]) -> int:
        """Schreibt je Datensatz eine JSON-Zeile und gibt deren Anzahl zurück."""
        count = 0
        with self._zf().open(name, "w") as stream:
            for record in records:
                self._write_line(stream, _dumps(record) + "\n")
                count += 1
        self._parts.append({"datei": name, "zeilen": count})
        return count

    def csv(self, name: str, header: Sequence[str], rows: Iterable[Sequence[object]]) -> int:
        """Schreibt Kopfzeile und Zeilen als CSV; gibt die Zahl der Datenzeilen zurück."""
        count = 0
        with self._zf().open(name, "w") as stream:
            self._write_line(stream, self._csv_line(header))
            for row in rows:
                self._write_line(stream, self._csv_line([_cell(c) for c in row]))
                count += 1
        self._parts.append({"datei": name, "zeilen": count})
        return count

    @staticmethod
    def _csv_line(values: Sequence[object]) -> str:
        buffer = io.StringIO()
        csv.writer(buffer, lineterminator="\n").writerow(values)
        return buffer.getvalue()

    def missing(self, part: str, reason: str) -> None:
        """Vermerkt einen Teil, der nicht geschrieben werden konnte."""
        self._missing.append({"teil": part, "grund": reason})

    def set_versions(self, versions: Mapping[str, Any]) -> None:
        """Setzt die Versionsangaben für LIESMICH.md."""
        self._versions = versions

    def _write_member(self, name: str, content: str) -> None:
        with self._zf().open(name, "w") as stream:
            for line in content.splitlines(keepends=True):
                self._write_line(stream, line)

    def _write_summary(self) -> None:
        manifest = {
            "format": FORMAT_VERSION,
            "von": _iso(self._window.von),
            "bis": _iso(self._window.bis),
            "erstellt": _iso(self._created),
            "aufloesung": self._window.effective_resolution(self._created),
            "quelle": self._source,
            "teile": self._parts,
            "fehlend": self._missing,
        }
        self._write_member("manifest.json", _dumps(manifest, indent=2) + "\n")
        self._write_member("LIESMICH.md", self._readme())

    def _resolution_text(self) -> str:
        resolution = self._window.effective_resolution(self._created)
        text = _RESOLUTION_LABEL[resolution]
        if self._window.use_long_rp(self._created):
            text += " (aus RP long, die Zeit liegt vor der Aufbewahrung der Messwerte)"
        return text

    def _readme(self) -> str:
        w = self._window
        local = "%d.%m.%Y %H:%M"
        lines = [
            "# BindaEMS Vorfall-Paket",
            "",
            f"**Anlass:** {self._note or '—'}",
            "",
            f"**Zeitraum (lokal):** {w.von.astimezone(LOCAL_TZ):{local}} bis "
            f"{w.bis.astimezone(LOCAL_TZ):{local}} (Europe/Vienna)",
            "",
            f"**Zeitraum (UTC):** {_iso(w.von)} bis {_iso(w.bis)}",
            "",
            f"**Auflösung der Messwerte:** {self._resolution_text()}",
            "",
            f"**Quelle:** {_SOURCE_LABEL[self._source]}",
            "",
            f"**Erstellt:** {_iso(self._created)}",
            "",
        ]
        if self._versions:
            lines += ["## Versionen", ""]
            lines += [f"- {key}: {value}" for key, value in self._versions.items()]
            lines.append("")
        lines += ["## Inhalt", "", "| Datei | Zeilen |", "|---|---|"]
        lines += [f"| {p['datei']} | {p['zeilen']} |" for p in self._parts]
        lines += ["", "## Fehlt", ""]
        if self._missing:
            lines += [f"- {m['teil']}: {m['grund']}" for m in self._missing]
        else:
            lines.append("nichts")
        lines.append("")
        return "\n".join(lines)
