# Ersparnis aufteilen (Anlage und Tarif) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Die Statistik zeigt, wie viel PV und Akku gespart haben und wie viel der dynamische Tarif gegenüber dem Fixtarif ausmacht. Heute steht dort nur die Summe aus beidem. In KW 50 (07.–10.12.2026) war sie −14,18 €, obwohl die Anlage Geld gespart hat, weil der Börsenpreis bei 30 bis 44 ct/kWh netto lag.

**Architecture:** Nur app und UI. `summarize_slots` rechnet je Tag zusätzlich die Kosten des Verbrauchs zum dynamischen Tarif ohne Anlage (Verbrauch je Viertelstunde × Bezugspreis der Viertelstunde). Daraus folgen zwei neue Beträge, deren Summe genau die bisherige „Ersparnis ohne Anlage“ ist. `/api/stats`, die Kostenkarte, die Kachel, der Tagesbericht und die Attribute der HA-Sensoren nehmen sie auf. core, Datenbank und Planer bleiben unverändert. Alte Tage bekommen die neuen Werte sofort, weil die Tageswerte bei jeder Abfrage aus den Slots entstehen.

**Tech Stack:** Python 3.12, pytest, Svelte 5, valibot, Vitest.

**Spec:** `docs/superpowers/specs/2026-10-08-bindaems-design.md`, Abschnitt Abrechnung, „Kennzahlen“ → „Ersparnis gegenüber Fixtarif“ (Zeile ~2032), und Statistik-Kacheln (Zeile ~1790 und ~2222).

## Befund (11.12.2026)

- Formeln heute (`ledger/service.py` `summarize_slots`, `stats/service.py` `_sums`): „ohne Anlage“ = Verbrauch × Vergleichspreis − Netto; „bei gleichem Netzbezug“ = Bezug × Vergleichspreis − Bezugskosten. Rechnerisch stimmen beide.
- Aus dem Screenshot zurückgerechnet (KW 50 bis 10.12.): Vergleichspreis 30 ct (Werkswert), Bezug ≈ 194 kWh, Verbrauch ≈ 217 kWh, Bezugskosten 79,28 €, im Schnitt ≈ 40,8 ct/kWh.
- EPEX AT day-ahead 07.–10.12.2026 im Tagesmittel 29,9 bis 43,6 ct/kWh netto (energy-charts und aWATTar stimmen überein). Der dynamische Tarif war teurer als 30 ct all-in. Die Summe „ohne Anlage“ vermischt diesen Tarifeffekt mit dem Nutzen der Anlage.

## Entscheidungen

1. **Kosten ohne Anlage zum dynamischen Tarif** je Tag: `K_dyn = Σ_Slot (Haus + Wallboxen)_Wh × import_price_ct`. Verbrauch je Slot ist dieselbe Größe wie `consumption_kwh` (Flüsse mit Ziel `house` oder `wallbox:*`).
2. **Ersparnis durch PV und Akku** = `K_dyn − Netto` (zu deinem Tarif: was du ohne Anlage für denselben Verbrauch gezahlt hättest, minus was du gezahlt hast; Netzladen und Einspeiseerlös gehören dazu).
3. **Ersparnis durch den Tarif** = `Verbrauch × Vergleichspreis − K_dyn` (dynamischer Tarif gegenüber Fixtarif, beide ohne Anlage).
4. **Summe:** 2 + 3 = „Ersparnis ohne Anlage“, exakt. Die bisherige Formel bleibt unverändert. Grundgebühren und Leistungspreis bleiben wie bisher draußen.
5. **Unbekannt:** Fehlt der Bezugspreis eines Slots mit Verbrauch > 0, ist `K_dyn` unbekannt; beide neuen Beträge sind dann `None` (wie die Tageskosten bei fehlendem Preis). Fehlt nur der Einspeiseerlös, ist „durch PV und Akku“ `None`, „durch den Tarif“ bleibt bekannt. `fill_missing_prices` trägt künftig den Preis für alle Slots ohne Preis nach, nicht nur für solche mit Bezug.
6. **Kostenkarte** (unter „Kosten“): drei Zeilen „Ersparnis gegenüber Fixtarif“ (Summe), „davon durch PV und Akku“, „davon durch den Tarif“. „Ersparnis bei gleichem Netzbezug“ verschwindet aus der UI; das API-Feld `savings_same_import_eur` und das HA-Attribut `same_import_eur` bleiben, damit nichts an der Anlage bricht.
7. **Kachel „Ersparnis*“** (Entscheidung des Betreibers, Karte im Thread; Empfehlung A):
   - A: Die Kachel zeigt „durch PV und Akku“; Fußnote „* durch PV und Akku, zu deinem Tarif. „Erlös“ ist der Einspeiseerlös.“ Der Tagesbericht nennt denselben Wert („Ersparnis durch PV und Akku …“).
   - B: Die Kachel zeigt weiter die Summe; nur die Kostenkarte teilt auf. Tagesbericht unverändert.
8. **Home Assistant:** Zustand von `savings_today` und `savings_month` bleibt die Summe (Dashboards und Automationen bleiben gültig). Neue Attribute `plant_eur` und `tariff_eur` neben `same_import_eur`.
9. **Ausrollen:** nur ems-app, keine Migration, mit dem nächsten Sammel-Pull (nie ems-app allein ohne Prüfung der Versionen, siehe `sammel-pull.md`). Nichts an der Anlage zu schalten.

## Global Constraints

- Deutsch in Texten, Commits im Stil `feat(app): …`, `feat(ui): …`; keine Modellbezeichnungen im Repo.
- Prüfkette vor jedem Commit: ruff format/check, mypy strict (src + cerbo-watchdog), lint-imports, pytest mit Abdeckung (≥ 75 % gesamt, ≥ 90 % safety/control/actuators), UI `pnpm check`, `lint`, `test`. In der Cloud vor uv: `export UV_SYSTEM_CERTS=1; unset UV_NATIVE_TLS`.
- Euro-Beträge in der UI immer über `formatEur`.

## Review Focus

- Slot ohne Bezug, aber mit Verbrauch aus dem Akku und ohne Preis → `K_dyn` `None`, nicht stillschweigend 0 € (sonst wäre „durch PV und Akku“ zu klein).
- Summe der beiden neuen Beträge = `savings_no_plant_eur` je Tag und über Woche, Monat, Jahr (Summen der Tage, `_sum_known`).
- Tag mit Netzladung des Akkus (Bezug > Verbrauch): „durch PV und Akku“ darf negativ sein, wenn das Netzladen teurer war als der spätere Verbrauch; kein Begrenzen.
- Zeitraum in der Zukunft oder ohne Slots: beide 0,00 € bzw. `None` wie die Summe heute, keine Division.
- HA-Sensorzustand bleibt die Summe; nur Attribute kommen dazu.

---

### Task 1: Tageswerte rechnen (ledger)

**Files:**
- Modify: `src/bindaems/app/ledger/service.py` (`DaySummary`, `summarize_slots`, `fill_missing_prices`)
- Modify: alle Stellen, die `DaySummary(` bauen (`tests/app_helpers.py` und die Tests, `grep -rn "DaySummary(" src tests`)
- Test: `tests/unit/app/ledger/test_service.py`

**Interfaces:**
- Produces: neue Felder in `DaySummary` nach `savings_same_import_eur`: `cost_no_plant_eur: float | None`, `savings_plant_eur: float | None`, `savings_tariff_eur: float | None`.

- [ ] **Step 1: Failing tests** (neben `test_savings_follow_spec_formulas`, gleiche Fixtures)
  - `test_savings_split_adds_up_to_no_plant`: Tag mit zwei Slots, Preis 10 ct und 40 ct, Verbrauch 1 kWh je Slot, im 40-ct-Slot aus dem Akku → `cost_no_plant_eur == approx(0.10 + 0.40)`, `savings_plant_eur == approx(0.50 − net_cost)`, `savings_tariff_eur == approx(2 × 0.30 − 0.50)`, `savings_plant_eur + savings_tariff_eur == approx(savings_no_plant_eur)`.
  - `test_savings_split_unknown_without_price_on_consumption_slot`: Slot mit `battery>house` 500 Wh und `import_price_ct=None` → `cost_no_plant_eur is None`, `savings_plant_eur is None`, `savings_tariff_eur is None`, `savings_no_plant_eur` unverändert bekannt.
  - `test_savings_plant_unknown_without_feed_in_price`: Einspeisung ohne OeMAG-Preis → `savings_plant_eur is None`, `savings_tariff_eur` bekannt.
  - `test_fill_missing_prices_fills_slots_without_import`: Slot ohne Bezug und ohne Preis, Preis wird bekannt → `fill_missing_prices() == 1`, Slot hat den Preis.
- [ ] **Step 2:** `uv run pytest tests/unit/app/ledger/test_service.py` → die neuen Tests scheitern.
- [ ] **Step 3:** Felder ergänzen; in `summarize_slots` je Slot `house + wallbox` Wh × Preis aufsummieren (`math.fsum`), `None`, sobald ein Slot mit Verbrauch > 0 keinen Preis hat; Formeln aus Entscheidungen 2 und 3. In `fill_missing_prices` die Bedingung `import_wh > 0` entfernen. Docstrings nennen die Aufteilung.
- [ ] **Step 4:** Tests grün; `DaySummary(`-Aufrufe in Tests und Helfern ergänzt; ganze Python-Kette.
- [ ] **Step 5:** Commit `feat(app): Ersparnis je Tag in Anlage und Tarif aufteilen`.

### Task 2: Zeitraum, API, Home Assistant, Tagesbericht

**Files:**
- Modify: `src/bindaems/app/stats/service.py` (`_Sums`, `_sums`, `TodayStats`, `today`, `period` → `money`, Moduldocstring)
- Modify: `src/bindaems/app/ha/entities.py` (`_savings_attributes`)
- Modify: `src/bindaems/app/ops/service.py` (Tagesbericht, nur bei Entscheidung 7 A) und `src/bindaems/app/ops/report.py` (Text)
- Modify: `docs/betrieb.md` (Attribute der Sensoren „Ersparnis heute/Monat“) und die Erwartung in `tests/unit/test_docs.py` (Zeile ~369: `("same_import_eur", "plant_eur", "tariff_eur")`)
- Modify: `ui/src/lib/api/contract/*.json` über `UPDATE_UI_CONTRACT=1 uv run pytest tests/integration/test_ui_contract.py`
- Test: `tests/unit/app/stats/test_service.py`, `tests/unit/app/ha/…` (bestehende Tests der Ersparnis-Sensoren), `tests/unit/app/ops/test_service.py`, `tests/unit/app/ops/test_report.py`

**Interfaces:**
- Consumes: die drei `DaySummary`-Felder aus Task 1.
- Produces: `money.savings_plant_eur`, `money.savings_tariff_eur` in `GET /api/stats` (je `float | None`); `TodayStats.savings_plant_today_eur`, `savings_tariff_today_eur`, `savings_plant_month_eur`, `savings_tariff_month_eur`; HA-Attribute `plant_eur`, `tariff_eur` (gerundet wie `same_import_eur` über `_eur`).

- [ ] **Step 1: Failing tests**
  - `test_savings_split_over_the_period`: Woche aus zwei Tagen → `money["savings_plant_eur"] + money["savings_tariff_eur"] == approx(money["savings_no_plant_eur"])` und jeweils gleich der Summe der Tageswerte; ein Tag mit `None` macht den Zeitraumswert `None` (`_sum_known`).
  - HA: `savings_today`-Attribute enthalten `plant_eur` und `tariff_eur`; Zustand weiterhin die Summe.
  - Bei 7 A: Tagesbericht-Text enthält „Ersparnis durch PV und Akku 1,23 €“ statt „Ersparnis 1,23 €“, Wert aus `savings_plant_eur`.
- [ ] **Step 2:** Tests scheitern.
- [ ] **Step 3:** Umsetzen wie in Interfaces; Contract-JSON neu schreiben und im Diff prüfen, dass nur die neuen Felder dazukommen.
- [ ] **Step 4:** Tests grün; ganze Python-Kette.
- [ ] **Step 5:** Commit `feat(app): aufgeteilte Ersparnis in Statistik, Home Assistant und Tagesbericht`.

### Task 3: UI

**Files:**
- Modify: `ui/src/lib/api/schemas.ts` (beide `money`-Objekte: `savings_plant_eur`, `savings_tariff_eur` als `NullableNumber`)
- Modify: `ui/src/lib/stats/view.ts` (`savingsRows`, bei 7 A auch `tiles`)
- Modify: `ui/src/lib/stats/StatTiles.svelte` (Fußnote, nur bei 7 A)
- Test: `ui/src/lib/stats/view.test.ts`, bestehende E2E der Statistik (nur Texte anpassen, falls sie „bei gleichem Netzbezug“ prüfen)

- [ ] **Step 1: Failing tests** in `view.test.ts`
  - `savingsRows` liefert die IDs `['total', 'plant', 'tariff']` mit den Labels „Ersparnis gegenüber Fixtarif“, „davon durch PV und Akku“, „davon durch den Tarif“ und den Werten aus `savings_no_plant_eur`, `savings_plant_eur`, `savings_tariff_eur`; `null` → „–“ wie bisher.
  - Bei 7 A: Kachel `savings` zeigt `formatEur(savings_plant_eur)`.
- [ ] **Step 2:** `pnpm test` → scheitert.
- [ ] **Step 3:** Schema, `savingsRows`, Kachel und Fußnote umsetzen.
- [ ] **Step 4:** `pnpm check`, `lint`, `test` grün; Screenshot der Statistik (390 px, hell und dunkel) nach `/mnt/project-files/plaene/ersparnis-aufteilen/`.
- [ ] **Step 5:** Spec-Nachtrag „Stand Plan Ersparnis aufteilen“ unter „Ersparnis gegenüber Fixtarif“ und bei den Statistik-Kacheln; `docs/uebergabe.md` (Stand, neuer Punkt unter „Offen an der Anlage“: kommt mit dem nächsten Sammel-Pull, nur ems-app, keine Migration). Commit `feat(ui): Ersparnis nach Anlage und Tarif zeigen`.
