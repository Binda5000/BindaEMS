# Vorfall-Paket (Export für die Fehlersuche) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ein Knopf in der UI und ein Werkzeug auf der Kommandozeile schreiben für einen frei wählbaren Zeitraum eine einzige ZIP-Datei mit allem, was eine Fehlersuche braucht (Messwerte, Entscheidungen, Pläne, Absicht, Einstellungen, Konfiguration ohne Secrets, Abrechnung, Auffälligkeiten, Versionen und auf Wunsch die Logs), damit eine Fehlersuche eine Runde braucht statt sechs (Idee 26.1 „Vorfall-Paket“, `ideen/brainstorming-2026-11.md`, Abschnitt 26).

**Architecture:** Ein neues Paket `bindaems.app.incident` sammelt die Teile aus der SQLite-Datenbank der app (nur lesend), aus InfluxDB (`InfluxReader`), aus der internen API des core (`CoreLink.health`, `CoreLink.decisions`) und aus der Laufzeit (Versionen, `config.yaml`). Jeder Teil ist eine Funktion, die Dateien in einen `PackageWriter` schreibt; scheitert ein Teil, steht das in `LIESMICH.md` und das Paket entsteht trotzdem. Ein `Redactor` läuft über jede geschriebene Datei und ersetzt jeden Secret-Wert. Die UI ruft `GET /api/incident` (jeder angemeldete Benutzer) auf; auf der VM ruft `deploy/vorfall.sh` das Werkzeug `bindaems.tools.export_incident` im Container der app auf und reicht die Docker-Logs von core und app über stdin hinein.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy Core, httpx, `zipfile` (Standardbibliothek), Svelte 5 + Vitest, Playwright.

**Spec:** `docs/superpowers/specs/2026-10-08-bindaems-design.md` (Secrets nur über `BINDAEMS_*`, app/core-Trennung, Rollen). Die fachliche Vorlage ist Idee 26.1 in `/mnt/project-files/ideen/brainstorming-2026-11.md`.

## Einordnung

- **Nur app, UI und ein Skript unter `deploy/`.** Der core bleibt unverändert, keine Migration, keine Änderung an `config.yaml`. Ausrollen mit dem nächsten gemeinsamen Pull von core und app (nie nur `ems-app`).
- **Nichts schaltet etwas.** Das Werkzeug liest nur: Datenbank mit `open_database_readonly`, InfluxDB nur `SELECT`/`SHOW` (`check_reading`), core nur `GET /v1/health` und `GET /v1/decisions`.
- **Nicht in diesem Plan:** 26.2 „Aus dem Vorfall wird ein Test“ (Szenario aus dem Paket) kommt später auf Basis des Formats hier; `manifest.json` trägt deshalb eine Formatversion.

## Entscheidungen zur Freigabe

1. **Logs (entschieden 6.12.2026):** per Befehl auf der VM (`deploy/vorfall.sh`); der Knopf in der UI liefert dasselbe Paket ohne Docker-Logs und sagt das in `LIESMICH.md` und auf der Karte.
2. **Zeitraum:** `von` und `bis` frei, höchstens **7 Tage**, `bis` nicht in der Zukunft (wird auf jetzt gekürzt). Voreinstellungen in der UI: „letzte Stunde“ (Standard), „±30 min um Zeitpunkt“, „letzte 24 h“, „frei“.
3. **Auflösung der Messwerte automatisch:** Spanne ≤ 3 h → Rohwerte (jeder Punkt, wie geschrieben); ≤ 24 h → 10-s-Mittel; ≤ 7 Tage → 1-min-Mittel. Liegt `von` älter als 89 Tage (RP `raw` hält 90 Tage), kommen die Werte aus RP `long` (1-min-Mittel), soweit es sie dort gibt. Die Auflösung steht in `LIESMICH.md` und `manifest.json`.
4. **Jeder angemeldete Benutzer** darf ein Paket ziehen, ab Rolle „Lesen“ (`viewer`; Wunsch von Binda 6.12.2026). Höchstens ein Paket gleichzeitig (sonst 409). Damit sieht auch die Rolle „Lesen“ über das Paket `konfiguration.yaml` (ohne Secrets) und `audit.jsonl`, die sie in der UI sonst nicht sieht; Secrets und Benutzertabellen fehlen für alle Rollen gleich.
5. **Was nie ins Paket kommt:** `.env`; Werte aller Umgebungsvariablen `BINDAEMS_*` (einzige Ausnahme: `BINDAEMS_VERSION`, das ist die Image-Version und kein Secret); die Tabellen `user`, `session`, `login_failure` (Passwort-Hashes, TOTP, Sitzungen); Zugangsdaten in URLs (`user:pass@`). Jeder Secret-Wert (`Secrets` aus `load_secrets()` und jeder Wert einer `BINDAEMS_*`-Variablen mit ≥ 6 Zeichen) wird in jeder Datei, auch in den Logs, durch `«geschwärzt»` ersetzt.
6. **Was im Klartext bleibt:** Koordinaten, Fahrzeugnamen, VINs, IP-Adressen und Benutzernamen in Audit-Einträgen. Das Paket ist für dein privates Projekt; ohne diese Werte taugt es für die Fehlersuche nicht.
7. **Teilfehler brechen nicht ab:** Ist InfluxDB oder der core nicht erreichbar, fehlt dieser Teil, `LIESMICH.md` nennt ihn mit Grund, Exitcode des Werkzeugs bleibt 0 (Zeile „unvollständig“ auf stdout). Exitcode 2 nur bei ungültiger Eingabe, fehlender Datenbank oder nicht schreibbarer Zieldatei.
8. **Dateiname:** `bindaems-vorfall-JJJJ-MM-TT-HHMM-bis-HHMM.zip` (lokale Zeit; bei Spannen über Mitternacht `…-bis-JJJJ-MM-TT-HHMM.zip`). Das Werkzeug schreibt ohne `--out` nach `/data/vorfall/`.

## Global Constraints

- Deutsch in Texten, Logs, Commits („feat(app): …“), Anrede „du“ in UI-Texten. Keine Modellbezeichnungen im Repo.
- Prüfen vor jedem Commit: `ruff format --check`, `ruff check`, `mypy --strict src cerbo-watchdog`, `lint-imports`, `pytest` mit Abdeckung ≥ 75 % gesamt; UI: `pnpm check`, `pnpm lint`, `pnpm test`. In der Cloud vor uv: `export UV_SYSTEM_CERTS=1; unset UV_NATIVE_TLS`.
- `bindaems.app` importiert `bindaems.core` nicht (import-linter); das Werkzeug unter `bindaems.tools` darf `bindaems.app` importieren (wie `export_days`).
- Zeiten im Paket: UTC mit `Z` in Dateien (ISO 8601), lokal (Europe/Vienna) nur in `LIESMICH.md` und im Dateinamen.
- Tests, die eine Laufzeit oder Dateien anlegen, schreiben unter `tmp_path` (CI läuft nicht als root).
- Kein Aktor wird angesprochen; das Werkzeug ruft keine schreibende Schnittstelle auf.

## Review Focus

1. **Ein Secret landet doch im Paket** (in einer Log-Zeile, in einer `inputs`-Spalte einer Entscheidung, in `influx.url` mit Benutzer, in einem Fehlertext von httpx). Erwartung: kein Byte eines Secret-Werts in irgendeiner Datei des ZIP. Test `test_no_secret_in_any_member` in Task 1 und als End-zu-Ende-Test in Task 6.
2. **Zeitraum über die Zeitumstellung** (z. B. 25.10.2026 02:00–03:00 lokal doppelt). Erwartung: Fenster wird in UTC gerechnet, Dateiname eindeutig, keine Stunde fehlt. Test `test_window_over_dst_fall_back` in Task 2.
3. **Riesige Datenmenge** (7 Tage, viele Reihen) oder InfluxDB antwortet langsam. Erwartung: Abfrage in Stücken zu 1 h, Paket wird gestreamt geschrieben (kein Aufbau im Speicher), Influx-Timeout ergibt Teilfehler statt Abbruch. Tests `test_influx_queries_in_hour_chunks` und `test_influx_timeout_is_part_error` in Task 4.
4. **Zwei Klicks hintereinander** oder Abbruch des Downloads. Erwartung: zweiter Aufruf 409, temporäre Datei wird nach dem Senden oder bei Fehler gelöscht. Tests `test_second_request_conflicts` und `test_temp_file_removed_after_send` in Task 7.
5. **Zeitraum ohne Daten** (vor der Inbetriebnahme oder app war aus). Erwartung: Paket entsteht, Teile mit 0 Zeilen stehen mit „0 Zeilen“ im Inhaltsverzeichnis, keine leere CSV ohne Kopfzeile. Test `test_empty_window_still_writes_headers` in Task 3.

---

## Dateien

| Datei | Aufgabe |
|---|---|
| `src/bindaems/app/incident/__init__.py` | leer |
| `src/bindaems/app/incident/redact.py` | `Redactor`, `redact_config` |
| `src/bindaems/app/incident/window.py` | `IncidentWindow`, Auflösung, Dateiname |
| `src/bindaems/app/incident/package.py` | `PackageWriter` (ZIP, Manifest, LIESMICH, Teilfehler) |
| `src/bindaems/app/incident/parts_db.py` | Teile aus SQLite |
| `src/bindaems/app/incident/parts_influx.py` | Messwerte aus InfluxDB |
| `src/bindaems/app/incident/parts_runtime.py` | core (Health, Entscheidungen), Versionen, Konfiguration, Betriebscheck, Logs |
| `src/bindaems/app/incident/service.py` | `build_incident_package` setzt alles zusammen |
| `src/bindaems/app/incident/routes.py` | `incident_router` (`GET /api/incident`) |
| `src/bindaems/tools/export_incident.py` | CLI |
| `deploy/vorfall.sh` | Befehl auf der VM inkl. Docker-Logs |
| `ui/src/lib/system/IncidentCard.svelte`, `ui/src/lib/system/incident.ts` | Karte „Vorfall-Paket“ auf der Seite „System“ |
| `docs/betrieb.md`, `docs/uebergabe.md` | Abschnitt „Vorfall-Paket“, Punkt unter „Offen an der Anlage“ |

Tests liegen spiegelbildlich unter `tests/unit/app/incident/`, `tests/unit/tools/test_export_incident.py`, `ui/src/lib/system/*.test.ts` und `tests/e2e/`.

## Inhalt des Pakets (verbindlich für alle Tasks)

```
LIESMICH.md              Anlass (Notiz), Zeitraum lokal+UTC, Auflösung, Versionen, Inhalt mit Zeilenzahlen, fehlende Teile mit Grund
manifest.json            {"format": 1, "von", "bis", "erstellt", "aufloesung", "quelle": "ui"|"cli", "teile": [{"datei","zeilen"}], "fehlend": [{"teil","grund"}]}
versionen.json           app (__version__), image (BINDAEMS_VERSION oder null), db_revision (Alembic), python, core_health_version-Felder falls vorhanden, watchdog version/expected_version
konfiguration.yaml       config.yaml nach redact_config
einstellungen.jsonl      die beim „von“ gültige Version und alle bis „bis“ angelegten (version, created_at, actor, comment, settings)
messwerte/<measurement>.csv   time,<tags…>,<fields…>  (eine Datei je Measurement)
entscheidungen.jsonl     Tabelle decision im Fenster, ergänzt um /v1/decisions des core (dedupliziert nach id), sortiert nach ts
plaene.jsonl             der beim „von“ gültige Plan und alle im Fenster erstellten, je mit plan_inputs falls noch vorhanden
audit.jsonl              audit_log im Fenster (enthält Absicht, Bedienung, Einstellungsänderungen)
core_health.json         /v1/health zum Zeitpunkt des Exports (nur wenn „bis“ ≤ 10 min vor jetzt; sonst weggelassen mit Grund „Zeitraum liegt zurück“)
absicht.json             /v1/intent, gleiche Regel wie core_health.json
betriebscheck.json       aktueller Betriebscheck (gleiche Regel)
abrechnung.csv           ledger_slot im Fenster (auf Viertelstunden erweitert)
preise.csv, prognosen.csv, wetter.csv   price_slot, forecast_record, weather_slot mit slot_start im Fenster
ladungen.jsonl           charging_session, die das Fenster überlappen; planned_charge mit departure_at im Fenster ±1 Tag
zuordnung.jsonl          assignment_log im Fenster plus letzter Eintrag davor je Wallbox
auffaelligkeiten.jsonl   ops_finding, die das Fenster überlappen
netzausfaelle.jsonl      grid_outage, die das Fenster überlappen
logs/ems-core.log, logs/ems-app.log   nur mit --logs (aus vorfall.sh)
```

Bei Tabellen-Teilen gelten die Fenstergrenzen halboffen `[von, bis)`; „überlappen“ heißt `start < bis and (end is null or end > von)`.

---

### Task 1: Schwärzen von Secrets und Konfiguration

**Files:**
- Create: `src/bindaems/app/incident/__init__.py`, `src/bindaems/app/incident/redact.py`
- Test: `tests/unit/app/incident/test_redact.py`

**Interfaces:**
- Produces:
  - `REDACTED: Final = "«geschwärzt»"`
  - `class Redactor: def __init__(self, values: Iterable[str]) -> None`; `def text(self, value: str) -> str`; `def bytes(self, data: bytes) -> bytes`
  - `def redactor_from_env(secrets: Secrets | None, environ: Mapping[str, str]) -> Redactor` — sammelt alle `SecretStr`-Werte aus `secrets` und alle Werte von `environ` mit Präfix `BINDAEMS_` außer `BINDAEMS_VERSION`; Werte unter 6 Zeichen werden nicht gesucht (sonst schwärzt `"1"` jede Zahl). Längere Werte zuerst ersetzen.
  - `def redact_config(text: str) -> str` — YAML laden, jeden Schlüssel, dessen Name `password`, `token`, `secret`, `api_key` oder `key` enthält, auf `REDACTED` setzen; bei Strings, die wie URLs aussehen, `user:pass@` entfernen; Ergebnis als YAML mit erhaltener Reihenfolge.

- [ ] **Step 1: Tests schreiben**

```python
def test_replaces_every_secret_value_longest_first():
    r = Redactor(["abcdef", "abcdefgh12"])
    assert r.text("x abcdefgh12 y abcdef") == f"x {REDACTED} y {REDACTED}"

def test_short_values_are_ignored():
    assert redactor_from_env(None, {"BINDAEMS_X": "1"}).text("1 2") == "1 2"

def test_version_is_not_a_secret():
    r = redactor_from_env(None, {"BINDAEMS_VERSION": "sha-5c35edb", "BINDAEMS_PING_URL": "https://hc-ping.com/uuid-123"})
    assert r.text("sha-5c35edb https://hc-ping.com/uuid-123") == f"sha-5c35edb {REDACTED}"

def test_secrets_object_values_are_collected():  # Secrets(internal_token=SecretStr("t"*32), ha_token=SecretStr("ha-geheim"))
    ...assert "ha-geheim" not in r.text("ha-geheim") and ("t"*32) not in r.text("t"*32)

def test_redact_config_keys_and_url_userinfo():
    out = yaml.safe_load(redact_config("influx:\n  url: http://u:p@influx:8086\n  username: ems\nha:\n  token: x\n"))
    assert out["influx"]["url"] == "http://influx:8086"
    assert out["influx"]["username"] == "ems"
    assert out["ha"]["token"] == REDACTED

def test_bytes_redacts_utf8():
    assert Redactor(["geheim1"]).bytes("ä geheim1".encode()) == f"ä {REDACTED}".encode()
```

- [ ] **Step 2: Laufen lassen, scheitert** — `pytest tests/unit/app/incident/test_redact.py -v` → FAIL (Modul fehlt)
- [ ] **Step 3: `redact.py` umsetzen** (Signaturen oben; `str.replace` je Wert, Werte nach Länge absteigend).
- [ ] **Step 4: Laufen lassen, grün**
- [ ] **Step 5: Commit** `feat(app): Secrets im Vorfall-Paket schwärzen`

---

### Task 2: Zeitfenster, Auflösung und Paketschreiber

**Files:**
- Create: `src/bindaems/app/incident/window.py`, `src/bindaems/app/incident/package.py`
- Test: `tests/unit/app/incident/test_window.py`, `tests/unit/app/incident/test_package.py`

**Interfaces:**
- Consumes: `Redactor`, `REDACTED` (Task 1)
- Produces:
  - `MAX_SPAN: Final = timedelta(days=7)`; `class WindowError(ValueError)`
  - `Resolution = Literal["roh", "10s", "1min"]`
  - `@dataclass(frozen=True) class IncidentWindow: von: datetime; bis: datetime` (beide UTC) mit `@classmethod def build(cls, von: datetime, bis: datetime, now: datetime) -> IncidentWindow` (naive Zeiten = lokal; `bis > now` → `now`; `von >= bis` oder Spanne > `MAX_SPAN` → `WindowError` mit deutschem Text), `def resolution(self) -> Resolution` (≤ 3 h roh, ≤ 24 h 10s, sonst 1min), `def use_long_rp(self, now: datetime) -> bool` (`von < now - RAW_RETENTION` aus `history/series.py`), `def file_name(self) -> str` (Entscheidung 8), `def is_recent(self, now: datetime) -> bool` (`bis >= now - 10 min`).
  - `class PackageWriter` (Kontextmanager über `zipfile.ZipFile(path, "w", ZIP_DEFLATED)`): `def __init__(self, path: Path, window: IncidentWindow, redactor: Redactor, *, source: Literal["ui", "cli"], note: str | None, created: datetime) -> None`; `def text(self, name: str, content: str, rows: int | None = None) -> None`; `def jsonl(self, name: str, records: Iterable[Mapping[str, Any]]) -> int`; `def csv(self, name: str, header: Sequence[str], rows: Iterable[Sequence[object]]) -> int` (schreibt über `ZipFile.open(name, "w")` zeilenweise, schwärzt jede Zeile); `def missing(self, part: str, reason: str) -> None`; `def set_versions(self, versions: Mapping[str, Any]) -> None`; beim Schließen `manifest.json` und `LIESMICH.md` (Notiz ebenfalls geschwärzt).
  - JSON-Serialisierung: `datetime` als UTC-ISO mit `Z`, `Decimal`/`Enum` als `str`.

- [ ] **Step 1: Tests schreiben** — u. a.:

```python
def test_naive_times_are_local_and_converted_to_utc():
    w = IncidentWindow.build(datetime(2026, 12, 5, 18, 0), datetime(2026, 12, 5, 19, 0), now=NOW)
    assert w.von == datetime(2026, 12, 5, 17, 0, tzinfo=UTC)

def test_span_over_seven_days_is_rejected(): ...pytest.raises(WindowError, match="höchstens 7 Tage")
def test_bis_in_future_is_cut_to_now(): ...
@pytest.mark.parametrize(("hours", "res"), [(3, "roh"), (3.01, "10s"), (24, "10s"), (25, "1min")])
def test_resolution(hours, res): ...
def test_window_over_dst_fall_back():
    w = IncidentWindow.build(datetime(2026, 10, 25, 1, 30), datetime(2026, 10, 25, 3, 30), now=LATER)
    assert w.bis - w.von == timedelta(hours=3)
    assert w.file_name() == "bindaems-vorfall-2026-10-25-0130-bis-0330.zip"
def test_file_name_over_midnight(): ... "bindaems-vorfall-2026-12-05-2330-bis-2026-12-06-0030.zip"

def test_manifest_lists_parts_rows_and_missing(tmp_path):
    with PackageWriter(path, WINDOW, Redactor([]), source="cli", note="e-Golf lädt", created=NOW) as p:
        p.jsonl("audit.jsonl", [{"a": 1}, {"a": 2}])
        p.missing("messwerte", "InfluxDB nicht erreichbar: Timeout")
    m = json.loads(zipfile.ZipFile(path).read("manifest.json"))
    assert m["format"] == 1 and m["teile"] == [{"datei": "audit.jsonl", "zeilen": 2}]
    assert m["fehlend"] == [{"teil": "messwerte", "grund": "InfluxDB nicht erreichbar: Timeout"}]
    assert "e-Golf lädt" in zipfile.ZipFile(path).read("LIESMICH.md").decode()

def test_no_secret_in_any_member(tmp_path):  # Secret in note, csv-Zelle, jsonl-Wert, text
    ...for name in z.namelist(): assert b"geheim-123" not in z.read(name)

def test_csv_without_rows_keeps_header(tmp_path): ...
```

- [ ] **Step 2: scheitern lassen** · **Step 3: umsetzen** · **Step 4: grün**
- [ ] **Step 5: Commit** `feat(app): Zeitfenster und Paketschreiber für das Vorfall-Paket`

---

### Task 3: Teile aus der Datenbank der app

**Files:**
- Create: `src/bindaems/app/incident/parts_db.py`
- Test: `tests/unit/app/incident/test_parts_db.py`

**Interfaces:**
- Consumes: `IncidentWindow`, `PackageWriter` (Task 2); Tabellen aus `bindaems.app.db.schema`
- Produces: `def write_db_parts(engine: Engine, window: IncidentWindow, out: PackageWriter) -> None` — schreibt die Dateien `einstellungen.jsonl`, `entscheidungen.jsonl` (nur DB-Teil; Task 5 ergänzt), `plaene.jsonl`, `audit.jsonl`, `abrechnung.csv`, `preise.csv`, `prognosen.csv`, `wetter.csv`, `ladungen.jsonl`, `zuordnung.jsonl`, `auffaelligkeiten.jsonl`, `netzausfaelle.jsonl` nach den Regeln unter „Inhalt des Pakets“. Je Datei ein eigener `try`; ein `SQLAlchemyError` ergibt `out.missing(<datei>, <Fehlertext>)`. `def decision_records(engine: Engine, window: IncidentWindow) -> list[dict[str, Any]]` (von Task 5 genutzt).
- Gelesen werden nie `user`, `session`, `login_failure`. CSV-Spalten = Tabellenspalten in Schema-Reihenfolge; JSON-Spalten in CSV als kompaktes JSON.

- [ ] **Step 1: Tests schreiben** (Datenbank per `open_database` + `migrate` unter `tmp_path`, Zeilen mit `insert`):
  - `test_rows_inside_window_only` (audit_log-Zeile 1 s vor `von`, an `von`, 1 s vor `bis`, an `bis` → genau die mittleren zwei)
  - `test_plan_valid_at_start_is_included` (Plan 2 h vor `von` erstellt, `valid_until` nach `von` → drin; älterer nicht)
  - `test_settings_version_valid_at_start_and_changes` (Versionen 3, 4 vor `von`, 5 im Fenster → 4 und 5)
  - `test_overlapping_sessions_and_findings` (Ladung von −2 h bis offen → drin; endete vor `von` → nicht)
  - `test_assignment_includes_last_before_window_per_wallbox`
  - `test_never_reads_user_tables` (Benutzer mit Passwort-Hash anlegen; kein Member enthält den Hash)
  - `test_empty_window_still_writes_headers` (Review Focus 5: `abrechnung.csv` hat Kopfzeile, Manifest „zeilen: 0“)
  - `test_db_error_becomes_missing_part` (Engine auf gelöschte Datei → alle Teile in `fehlend`, kein Abbruch)
- [ ] **Step 2–4:** scheitern, umsetzen, grün
- [ ] **Step 5: Commit** `feat(app): Datenbankteile des Vorfall-Pakets`

---

### Task 4: Messwerte aus InfluxDB

**Files:**
- Create: `src/bindaems/app/incident/parts_influx.py`
- Test: `tests/unit/app/incident/test_parts_influx.py`

**Interfaces:**
- Consumes: `InfluxReader.query(q, database=None) -> list[Series]`, `quote_ident`, `RP_RAW`, `RP_LONG` aus `bindaems.app.history.influx`; `IncidentWindow`, `PackageWriter`
- Produces: `async def write_influx_parts(reader: InfluxReader, window: IncidentWindow, out: PackageWriter, now: datetime) -> None`
- Ablauf: `SHOW MEASUREMENTS` (auf RP `raw`, bei `window.use_long_rp(now)` auf `long`), dann je Measurement und je Stunde des Fensters eine Abfrage:
  - `roh`: `SELECT * FROM "<rp>"."<m>" WHERE time >= '<a>' AND time < '<b>' GROUP BY *`
  - `10s`/`1min`: `SELECT mean(*) FROM … GROUP BY time(10s|1m), * fill(none)`; Spalten `mean_<feld>` heißen in der CSV wieder `<feld>`
  - CSV `messwerte/<m>.csv`, Kopf `time` + alle Tag-Schlüssel (sortiert) + alle Felder (sortiert, über alle Stücke vereinigt; da die Felder erst nach allen Stücken feststehen, werden die Stücke zuerst in eine temporäre Datei unter `tempfile` gespult und dann in einem Durchgang geschrieben).
  - `InfluxQueryError` oder `httpx.HTTPError` bei einem Measurement → `out.missing("messwerte/<m>.csv", grund)`, die anderen laufen weiter; scheitert schon `SHOW MEASUREMENTS` → `out.missing("messwerte", grund)`.
  - Measurement-Namen werden für den Dateinamen auf `[A-Za-z0-9_.-]` gekürzt.

- [ ] **Step 1: Tests schreiben** (Fake-Reader mit aufgezeichneten Abfragen):
  - `test_influx_queries_in_hour_chunks` (Fenster 2,5 h roh → 3 Abfragen je Measurement, Grenzen exakt)
  - `test_mean_columns_are_renamed` (10s → Kopf `time,id,source,p_w`)
  - `test_long_rp_for_old_window` (`von` 100 Tage zurück → Abfragen auf `"long"`)
  - `test_influx_timeout_is_part_error` (ein Measurement wirft `httpx.ReadTimeout` → in `fehlend`, das andere als CSV)
  - `test_show_measurements_failure_marks_whole_part`
  - `test_fields_union_over_chunks` (Feld nur im zweiten Stück → Spalte vorhanden, leer im ersten)
- [ ] **Step 2–4**
- [ ] **Step 5: Commit** `feat(app): Messwerte aus InfluxDB im Vorfall-Paket`

---

### Task 5: core, Versionen, Konfiguration, Betriebscheck, Logs und Zusammenbau

**Files:**
- Create: `src/bindaems/app/incident/parts_runtime.py`, `src/bindaems/app/incident/service.py`
- Test: `tests/unit/app/incident/test_parts_runtime.py`, `tests/unit/app/incident/test_service.py`

**Interfaces:**
- Consumes: Tasks 1–4; `CoreLink.health() -> dict`, `CoreLink.intent() -> Intent | None`, `CoreLink.decisions(since, limit) -> tuple[list[Decision], bool]`, `decision_to_json` aus `bindaems.shared.decisions`; `current_check(live, sources, decisions, clock)` aus `bindaems.app.ops.routes` (braucht den Live-Zustand der laufenden app: nur die Route in Task 7 reicht ihn als `ops_check` herein, im Werkzeug ist `ops_check=None` und `betriebscheck.json` fehlt mit Grund „nur im Paket aus der UI“); Alembic-Revision über `SELECT version_num FROM alembic_version`.
- Produces:
  - `class CoreSource(Protocol)`: `async def health(self) -> dict[str, Any]`; `async def intent(self) -> Intent | None`; `async def decisions(self, since: datetime, limit: int) -> tuple[list[Decision], bool]` (CoreLink erfüllt es)
  - `@dataclass(frozen=True) class IncidentSources: engine: Engine; influx: InfluxReader | None; core: CoreSource | None; config_path: Path; ops_check: Callable[[], Mapping[str, Any]] | None; environ: Mapping[str, str]; secrets: Secrets | None`
  - `async def build_incident_package(sources: IncidentSources, window: IncidentWindow, target: Path, *, source: Literal["ui", "cli"], note: str | None, logs: Mapping[str, Path] | None, now: datetime) -> Path` — öffnet `PackageWriter`, ruft `write_db_parts`, `write_influx_parts` (wenn `influx`), `write_core_parts` (Health/Absicht/Betriebscheck nur bei `window.is_recent(now)`; Entscheidungen: DB-Teil aus `decision_records` plus `core.decisions(window.von, 5000)` gefiltert auf `< bis`, dedupliziert nach `id`, sortiert nach `ts`), `konfiguration.yaml` per `redact_config`, `versionen.json`, Logs (jede Zeile, deren JSON-`timestamp` außerhalb des Fensters liegt, fällt weg; nicht-JSON-Zeilen bleiben), gibt `target` zurück.
  - Versionen: `{"app": __version__, "image": environ.get("BINDAEMS_VERSION"), "db_revision": …, "python": platform.python_version(), "core": <Versionsfelder aus health, falls vorhanden>, "watchdog": {"version", "expected_version"}}`.

- [ ] **Step 1: Tests schreiben**
  - `test_decisions_merge_db_and_core_dedup_by_id`
  - `test_core_unreachable_is_part_error` (`core.health` wirft `httpx.ConnectError` → `core_health.json` in `fehlend`, Rest da)
  - `test_live_parts_only_for_recent_window` (bis 2 h zurück → `core_health.json` fehlt mit Grund „Zeitraum liegt zurück“)
  - `test_versions_contains_image_but_no_other_env` (`BINDAEMS_VERSION` drin, `BINDAEMS_INTERNAL_TOKEN`-Wert nirgends)
  - `test_logs_filtered_to_window_and_redacted` (Logzeile mit `timestamp` im Fenster und dem Token im Text → drin, Token geschwärzt; Zeile davor fehlt)
  - `test_config_is_redacted` (Konfiguration mit `influx.url: http://u:p@h:8086` → ohne `u:p@`)
- [ ] **Step 2–4**
- [ ] **Step 5: Commit** `feat(app): Vorfall-Paket zusammensetzen (core, Versionen, Logs)`

---

### Task 6: Werkzeug `export_incident` und `deploy/vorfall.sh`

**Files:**
- Create: `src/bindaems/tools/export_incident.py`, `deploy/vorfall.sh`
- Modify: `tests/unit/test_deploy_files.py` (falls es die Dateien unter `deploy/` aufzählt)
- Test: `tests/unit/tools/test_export_incident.py`

**Interfaces:**
- Consumes: `build_incident_package`, `IncidentSources`, `IncidentWindow` (Task 5, 2); `load_config`, `load_secrets`, `open_database_readonly`, `DB_FILENAME`, `InfluxReader`, `CoreLink`, `configure_logging(stream=sys.stderr)`
- Produces: `def main(argv: list[str] | None = None) -> int`
- Aufruf (im Container der app):

```
python -m bindaems.tools.export_incident --config /config/config.yaml \
    --von "2026-12-05 18:00" --bis "2026-12-05 19:00" [--um "2026-12-05 18:30" --spanne 30]
    [--notiz "e-Golf lädt ohne Überschuss"] [--logs-core DATEI|-] [--logs-app DATEI] [--out DATEI]
```

  - `--um` + `--spanne MIN` ist die Kurzform für ±MIN um einen Zeitpunkt (statt `--von/--bis`); ohne beides: letzte Stunde.
  - `--logs-core -` liest stdin (für `vorfall.sh`).
  - stdout: eine Zeile `Paket: <pfad> (<n> Teile, <m> fehlend)`; `unvollständig: …` je fehlendem Teil. Exitcodes nach Entscheidung 7.
- `deploy/vorfall.sh VON BIS [NOTIZ]` (im Ordner `/opt/bindaems`, `set -euo pipefail`): `docker compose logs --no-color --timestamps --since VON --until BIS ems-core` in eine temporäre Datei, dasselbe für `ems-app`, beide per `docker compose cp` nach `/tmp` im Container der app, Werkzeug aufrufen mit `--out /data/vorfall/<name>`, Paket per `docker compose cp ems-app:/data/vorfall/<name> .` in den aktuellen Ordner holen, temporäre Dateien im Container und auf der VM löschen, Pfad ausgeben. Docker-Präfix `ems-core-1  | ` wird im Werkzeug vor dem JSON-Parsen abgeschnitten.

- [ ] **Step 1: Tests schreiben**
  - `test_cli_writes_package_end_to_end` (Konfiguration + DB unter `tmp_path`, Influx und core per `respx` gemockt, Secrets per `monkeypatch.setenv("BINDAEMS_INTERNAL_TOKEN", "x"*32)` und `BINDAEMS_HA_TOKEN="ha-geheim-42"`; ZIP enthält `manifest.json`, `messwerte/power.csv`, und **kein Member enthält `ha-geheim-42` oder das Token**)
  - `test_um_and_spanne` (±30 min)
  - `test_invalid_window_exit_2` (Spanne 8 Tage → Exitcode 2, Text auf stderr)
  - `test_missing_database_exit_2`
  - `test_influx_down_still_exit_0_and_reports_incomplete`
  - `test_docker_log_prefix_is_stripped` (`ems-core-1  | {"timestamp": …}`)
  - `test_vorfall_sh_is_executable_and_strict` (Datei hat `+x` und `set -euo pipefail`)
- [ ] **Step 2–4**
- [ ] **Step 5: Commit** `feat(tools): Werkzeug export_incident und vorfall.sh`

---

### Task 7: Schnittstelle `GET /api/incident`

**Files:**
- Create: `src/bindaems/app/incident/routes.py`
- Modify: `src/bindaems/app/runtime.py` (Router einhängen, neben `backup_router`; `ops_check` ist ein Lambda über `current_check(...)` mit den Objekten der Laufzeit, `.model_dump(mode="json")` bzw. wie `ops_router` es serialisiert)
- Test: `tests/unit/app/incident/test_routes.py`

**Interfaces:**
- Consumes: `build_incident_package`, `IncidentSources`, `IncidentWindow`, `WindowError`; `Guard.require("viewer")`
- Produces: `def incident_router(sources: IncidentSources, guard: Guard, clock: Clock, work_dir: Path) -> APIRouter`
- `GET /api/incident?von=<ISO>&bis=<ISO>&notiz=<text≤500>`: jeder angemeldete Benutzer (`viewer`), ohne Anmeldung 401; ungültiges Fenster → 422 mit Text aus `WindowError`; läuft schon ein Paket → 409 „Es entsteht gerade ein Paket.“; sonst Paket nach `work_dir/<tmp>` (`work_dir` = `<app.data_dir>/vorfall`), Antwort `FileResponse(media_type="application/zip", filename=window.file_name())` mit `BackgroundTask`, der die Datei löscht. `source="ui"`, `logs=None`. Audit-Eintrag `action="incident.export"` mit Benutzer, `von`, `bis`.

- [ ] **Step 1: Tests schreiben**
  - `test_anonymous_is_rejected` (401), `test_viewer_gets_zip` (Content-Type, Content-Disposition mit Dateiname, ZIP lesbar)
  - `test_invalid_window_422`
  - `test_second_request_conflicts` (Sperre gehalten → 409)
  - `test_temp_file_removed_after_send` (nach der Antwort ist `work_dir` leer, auch wenn `build_incident_package` wirft)
  - `test_export_is_audited`
- [ ] **Step 2–4**
- [ ] **Step 5: Commit** `feat(app): Vorfall-Paket über die API herunterladen`

---

### Task 8: Karte „Vorfall-Paket“ auf der Seite „System“

**Files:**
- Create: `ui/src/lib/system/IncidentCard.svelte`, `ui/src/lib/system/incident.ts`, `ui/src/lib/system/incident.test.ts`, `ui/src/lib/system/IncidentCard.test.ts`
- Modify: `ui/src/routes/system/+page.svelte` (Karte unter `BackupCard`, für jede Rolle sichtbar)
- Test: `tests/e2e/` (ein Fall, im Stil der vorhandenen System-Tests)

**Interfaces:**
- Consumes: `GET /api/incident`
- Produces: `type Preset = 'stunde' | 'um' | 'tag' | 'frei'`; `function incidentRange(preset: Preset, now: Date, at?: Date, from?: Date, to?: Date): { von: Date; bis: Date }`; `function incidentUrl(range, note?: string): string`; `function rangeError(range): string | null` (über 7 Tage → „Höchstens 7 Tage.“; `von ≥ bis` → „Das Ende muss nach dem Anfang liegen.“)
- Karte: Titel „Vorfall-Paket“, Text „Lädt alle Werte eines Zeitraums als eine Datei herunter, für die Fehlersuche mit Claude. Ohne Passwörter und Tokens.“; Auswahl Zeitraum (Voreinstellungen aus Entscheidung 2; „±30 min um“ mit Uhrzeitfeld, „frei“ mit zwei Feldern), Feld „Was ist passiert? (optional)“, Knopf „Paket herunterladen“ (Download per `<a href download>`, während des Ladens deaktiviert mit „Paket entsteht …“). Hinweis darunter: „Die Logs von core und app sind nur im Paket aus dem Befehl auf der VM: `./vorfall.sh "VON" "BIS"`“ mit den eingesetzten Zeiten zum Kopieren. Bei 409/422 der Text aus der Antwort.

- [ ] **Step 1: Tests schreiben** (Vitest)
  - `incidentRange('um', now, at)` ergibt ±30 min; `'stunde'` ergibt `[now−1h, now]`; `rangeError` für 7 Tage + 1 min
  - Karte: auch die Rolle „Lesen“ sieht den Knopf; der Link enthält `von`/`bis` als ISO mit `Z` und die Notiz URL-kodiert; der VM-Befehl zeigt die lokalen Zeiten
  - e2e: Benutzer mit Rolle „Lesen“ klickt „Paket herunterladen“, Download heißt `bindaems-vorfall-*.zip`
- [ ] **Step 2–4**, dazu `pnpm check`, `pnpm lint`, `pnpm test`
- [ ] **Step 5: Commit** `feat(ui): Karte Vorfall-Paket auf der Seite System`

---

### Task 9: Doku

**Files:**
- Modify: `docs/betrieb.md` (neuer Abschnitt „Vorfall-Paket“: Knopf, `vorfall.sh` mit Beispiel, Inhalt der Datei, was nie drin ist, Auflösung, Grenzen), `docs/uebergabe.md` (Kopfblock und neuer Punkt unter „Offen an der Anlage“: mit dem nächsten gemeinsamen Pull ausrollen, `vorfall.sh` nach `/opt/bindaems` kopieren und `chmod +x`, einmal ein Paket der letzten Stunde ziehen und hier hochladen)
- Test: `tests/unit/test_docs.py` (falls es Abschnitte/Verweise prüft)

- [ ] **Step 1:** Abschnitte schreiben; `pytest tests/unit/test_docs.py` grün
- [ ] **Step 2: Commit** `docs: Vorfall-Paket in Betrieb und Übergabe`

---

## Abnahme

1. In der Cloud: komplette Prüfkette grün, GitHub-CI des Branch-Kopfs grün.
2. An der Anlage (nach dem Pull, dein Schritt): Paket der letzten Stunde über den Knopf ziehen und hier hochladen; einmal `./vorfall.sh` mit einem Zeitraum von 30 min; im Thread prüfe ich, dass Messwerte, Entscheidungen, Plan, Einstellungen und Logs da sind und kein Secret drinsteht (Suche nach den Werten aus deiner `.env` machst du lokal: `unzip -p paket.zip | grep -F -f <(cut -d= -f2- .env | grep -E '.{6,}')` muss leer bleiben).
