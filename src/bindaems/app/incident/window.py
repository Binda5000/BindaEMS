"""Zeitfenster des Vorfall-Pakets: Grenzen, Auflösung der Messwerte, Dateiname."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, Literal, Self

from bindaems.app.history.series import RAW_RETENTION
from bindaems.shared.timeutil import LOCAL_TZ

MAX_SPAN: Final = timedelta(days=7)
_RAW_MAX: Final = timedelta(hours=3)
_TEN_SECONDS_MAX: Final = timedelta(hours=24)
_RECENT: Final = timedelta(minutes=10)

Resolution = Literal["roh", "10s", "1min"]


class WindowError(ValueError):
    """Ungültiger Zeitraum für das Vorfall-Paket."""


def _to_utc(value: datetime) -> datetime:
    """Naive Zeiten gelten als lokal (Europe/Vienna), aware werden umgerechnet."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=LOCAL_TZ)
    return value.astimezone(UTC)


@dataclass(frozen=True)
class IncidentWindow:
    """Halboffenes Fenster ``[von, bis)``, beide Grenzen in UTC."""

    von: datetime
    bis: datetime

    @classmethod
    def build(cls, von: datetime, bis: datetime, now: datetime) -> Self:
        """Prüft die Eingabe; ``bis`` in der Zukunft wird auf ``now`` gekürzt."""
        von_utc = _to_utc(von)
        bis_utc = min(_to_utc(bis), _to_utc(now))
        if von_utc >= bis_utc:
            raise WindowError("Der Beginn muss vor dem Ende liegen.")
        if bis_utc - von_utc > MAX_SPAN:
            raise WindowError("Der Zeitraum darf höchstens 7 Tage umfassen.")
        return cls(von=von_utc, bis=bis_utc)

    def resolution(self) -> Resolution:
        """Auflösung der Messwerte, abhängig von der Länge des Fensters."""
        span = self.bis - self.von
        if span <= _RAW_MAX:
            return "roh"
        if span <= _TEN_SECONDS_MAX:
            return "10s"
        return "1min"

    def effective_resolution(self, now: datetime) -> Resolution:
        """Tatsächliche Auflösung: aus RP long kommen nur 1-Minuten-Mittel."""
        return "1min" if self.use_long_rp(now) else self.resolution()

    def use_long_rp(self, now: datetime) -> bool:
        """True, wenn ``von`` älter ist als die Aufbewahrung der Rohwerte."""
        return self.von < now - RAW_RETENTION

    def is_recent(self, now: datetime) -> bool:
        """True, wenn das Ende höchstens 10 Minuten zurückliegt."""
        return self.bis >= now - _RECENT

    def file_name(self) -> str:
        """Dateiname in lokaler Zeit, bei Mitternachtsspanne mit zweitem Datum."""
        von = self.von.astimezone(LOCAL_TZ)
        bis = self.bis.astimezone(LOCAL_TZ)
        start = von.strftime("%Y-%m-%d-%H%M")
        if von.date() == bis.date():
            return f"bindaems-vorfall-{start}-bis-{bis:%H%M}.zip"
        return f"bindaems-vorfall-{start}-bis-{bis:%Y-%m-%d-%H%M}.zip"
