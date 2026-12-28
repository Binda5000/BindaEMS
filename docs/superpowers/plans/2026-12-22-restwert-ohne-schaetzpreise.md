# Restwert ohne zu hohe Schätzpreise Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Der Akku wird nicht mehr tagelang gehalten (und nachts dafür aus dem Netz geladen), nur weil die geschätzten Preise nach dem Horizont höher sind als die echten. Der Restwert am Horizontende darf höchstens auf dem Preisniveau liegen, das im Horizont bekannt ist, und der Zeitplan sagt, mit welchem Restwert und welchem angenommenen Preis der Plan rechnet.

**Architecture:** Nur app, Planung. `assemble_inputs` deckelt den Median der Preise nach dem Horizont mit dem Median der bekannten Preise in den letzten 24 h des Horizonts, sobald nach dem Horizont ein Schätzpreis steht (`inputs.py`). Optimierer, Plausibilität, Ersatzplan und „Akku für Sofort“ nehmen `end_value_ct` wie bisher und ändern sich nicht. Die Erklärung (`explain.py`) gibt den Gründen `HALTEN_RESTWERT` und `NETZLADEN_RESTWERT` Restwert und angenommenen Preis mit und nennt `HALTEN_RESTWERT` statt `HALTEN_FUER_SPITZE`, wenn der größte Teil der gehaltenen Energie bis zum Horizontende im Akku bleibt.

**Tech Stack:** Python 3.12, pydantic, pytest. Das UI zeigt den Text des Servers (`slot.text`) und bleibt unverändert.

**Spec:** `docs/superpowers/specs/2026-10-08-bindaems-design.md`, Restwert (Zeile ~398, „Stand Plan Netzladen auf Vorrat“ ab ~400, ~1487, ~1562), Begründungscodes (~1764 f.). Der neue Absatz „Stand Plan Restwert ohne zu hohe Schätzpreise“ kommt mit Task 3.

## Befund (Thread „Klären: Akku entlädt kaum“, 21.12.2026)

- **An der Anlage:** Seit 20.12.2026 steht der Akku bei rund 50 % (96 kWh, Reserve 20 %). Plan vom 21.12., 10:31: „Halten“ 10:30–17:00 („weil 17:00–17:15 Uhr 37,8 ct erwartet werden“), nur 17:00–17:15 Eigenverbrauch (50,0 → 49,6 %), wieder „Halten … für die Zeit nach 00:00 Uhr“, 23:00–23:45 Netzladen 6,4 kW zu 28,2 ct „für die Zeit nach 00:00 Uhr“. Am 20.12. früh lud der Plan rund 29 kWh aus dem Netz (22 → 52 %). Erwartete Kosten 8,25 € gegen 0,00 € für den Victron allein. Der Restwertfaktor stand an der Anlage auf **0,9** (Binda, 21.12.2026, 11:31; am 14.11.2026 war er auf 0,6 gestellt worden).
- **Ursache:** Der Horizont endet um Mitternacht (bis dahin gibt es Börsenpreise). Der Restwert `v_end = Faktor · (η_dis · Median der Preise in [Horizontende, +24 h) − Verschleiß)` rechnet mit **Schätzpreisen** (`prices/estimate.py`: Median derselben Uhrzeit und desselben Tagestyps der letzten 28 Tage). Darin stecken noch die teuren Tage 26.11.–10.12. (Börse im Tagesmedian bis 57 ct am 3.12.). Schätzung für Werktage im Dezember ≈ 28 ct Börse, also ≈ 44 ct brutto; tatsächlich lagen die Werktage seit 11.12. bei 19–27 ct Börse (21.12.: 35–38 ct brutto am Tag, 28 ct in der Nacht). Mit Faktor 0,9 ist `v_end` ≈ 33–35 ct je kWh im Akku. Entladen bringt bei 37,8 ct nur `0,94 · (37,8 − 2)` = 33,6 ct, Netzladen bei 28,2 ct kostet `(28,2 + 2) / 0,94` = 32,2 ct: Der Plan hält und lädt nachts nach. Am nächsten Tag kommen die echten, billigeren Preise, der Horizont rückt bis Mitternacht vor, und dahinter steht wieder ein geschätzter teurer Tag.
- **Nicht die Ursache:** Die Schranken G und P aus „Netzladen auf Vorrat“ greifen im Winter nicht, denn der Bedarf nach dem Horizont (≈ 40 kWh) ist größer als die Energie im Akku. Verschleiß (2 ct) und Marge (2 ct) spielen kaum eine Rolle. „Netzladen erlaubt“ aus verhindert das Halten nicht (`− end_value_ct · s_T` gilt immer).
- **Mit dem Deckel nachgerechnet** (Börsenpreise AT von energy-charts, Aufschläge aus dem Screenshot zurückgerechnet: Tag ≈ 1,2 · Börse + 10,4 ct, Nacht + 7,8 ct): 21.12., 10:31: bekannte Preise 10:30–24:00, Median 36,6 ct → `v_end` 29,1 ct (Faktor 0,9) bzw. 19,4 ct (0,6). Entladen lohnt dann über ≈ 33 ct, Netzladen erst unter ≈ 25 ct: Der Akku deckt das Haus, kein Netzladen um 23:00. Am 19.12. abends (letzte 24 h = Sonntag, Median 32,6 ct) wäre `v_end` 25,8 ct gewesen, das Netzladen von 29 kWh zu ≈ 28 ct hätte sich nicht gerechnet.
- **Text:** Der Satz „weil 17:00–17:15 Uhr 37,8 ct erwartet werden“ ist irreführend. `_spike_block` nimmt jede spätere teurere Entladung ab 100 W, egal wie wenig sie braucht (wie schon am 14.11.2026 bei „um 16:00 Uhr 38,5 ct“).

## Entscheidungen

1. **Deckel aus den bekannten Preisen des Horizonts.** `Referenz` = Median der Bezugspreise der Horizont-Slots mit Herkunft `primary` oder `fallback`, deren Beginn in `[Horizontende − 24 h, Horizontende)` liegt. Die Preisbasis des Restwerts ist `min(Median nach dem Horizont, Referenz)`. Begründung: Die bekannten Preise sind das beste Maß für das aktuelle Niveau; die Form der Schätzung (Tagestyp, Uhrzeit) bleibt erhalten, ihr Niveau kann aber nicht mehr über dem bekannten liegen.
2. **Der Deckel gilt nur, wenn nach dem Horizont mindestens ein Schätzpreis steht.** Sind alle Preise der 24 h nach dem Horizont bekannt (der Horizont endet z. B. vor dem Ende der Prognosen), bleibt der Median wie heute, denn dann ist er kein geschätztes Niveau.
3. **Mindestens 16 bekannte Slots (4 h, `MIN_KNOWN_SLOTS`) für die Referenz.** Mit weniger (Horizont mit Schätzpreisen verlängert, weil die Preise ausblieben) bleibt der Median ohne Deckel. Schätzpreise im Horizont zählen nie zur Referenz.
4. **Nur nach unten.** Liegt die Schätzung unter der Referenz, gilt die Schätzung. Bewusst asymmetrisch: Wird morgen wirklich teurer (Samstag abends vor einem Werktag), verschenkt der Plan höchstens den Unterschied einer Nacht; zu hohes Halten kostet dagegen jeden Tag wieder (Befund). Eine bessere Schätzung (Niveau der letzten Tage, kürzeres Fenster) ist nicht Teil dieses Plans; sie ändert alle Schätzpreise, auch die im Horizont und in den Szenarien.
5. **Keine neue Einstellung, kein neues Feld in den Eingangsdaten.** `PlanInputs.end_value_ct` trägt wie bisher den Restwert. Der angenommene Preis wird für den Text aus `end_value_ct` und den Einstellungen zurückgerechnet (`end_price_of_value`, Task 1). Damit liest eine ältere app neue Eingangsdaten wie bisher, und ein Rückgang ist harmlos.
6. **Text nennt Restwert und Preis.** Mit `end_value_ct > 0` bekommen `HALTEN_RESTWERT` und `NETZLADEN_RESTWERT` die Parameter `restwert` (ct je kWh im Akku, eine Nachkommastelle) und `ct_danach` (angenommener Bezugspreis nach dem Horizont, brutto) und die Sätze:
   - „Akku hält 50 % für die Zeit nach 00:00 Uhr (Restwert 21,4 ct je kWh, Preis danach angenommen 27,5 ct).“
   - „Akku lädt 6,4 kW aus dem Netz: jetzt 28,2 ct, für die Zeit nach 00:00 Uhr (Restwert 33,4 ct je kWh, Preis danach angenommen 41,7 ct).“
   Ohne die Parameter (Pläne vor dem Update, `end_value_ct` = 0, Faktor 0) bleibt der bisherige Satz wörtlich. Neue Parameter in `Reason.params` liest eine ältere app ohne Fehler (freies Wörterbuch).
7. **`HALTEN_RESTWERT` statt `HALTEN_FUER_SPITZE`, wenn das meiste bleibt.** Bei Absicht `HALTEN` mit `end_value_ct > 0` und gefundenem teurerem Block: Mit `s` = SOC am Ende des Slots, `m` = kleinster SOC am Ende eines späteren Slots, `lo` = `params_of(inputs).lo_kwh` gilt `HALTEN_RESTWERT`, wenn `m − lo > s − m + SOC_TOL_KWH` (es bleibt mehr Energie bis zum Horizontende, als später entladen wird). Sonst wie heute `HALTEN_FUER_SPITZE`. `BUDGET_SPITZE` bleibt unberührt. Ohne Restwert (`end_value_ct` = 0) ändert sich nichts.
8. **Restwertfaktor nach dem Ausrollen.** Bis zum Update stellt Binda den Faktor auf 0,6 (Übergang, seit 21.12.2026 empfohlen). Nach dem Update bleibt er auf 0,6, bis die erste Woche im Zeitplan beobachtet ist; danach entscheidet Binda, ob er auf 0,9 zurückgeht (mit Deckel 21.12.: 29,1 ct, der Akku würde trotzdem entladen).
9. **Ausrollen:** nur `ems-app`-Code, keine Migration, keine Änderung an `config.yaml`, der core bleibt unverändert; mit dem nächsten gemeinsamen Pull von core und app (nie `ems-app` allein), neuer Punkt 33 unter „Offen an der Anlage“.

## Global Constraints

- Deutsch, Commits im Stil `fix(app): …` / `docs: …`, keine Modellbezeichnungen im Repo.
- Prüfkette vor jedem Commit: `ruff format --check`, `ruff check`, `mypy --strict` (src + cerbo-watchdog), `lint-imports`, `pytest` mit Abdeckung (≥ 75 % gesamt, ≥ 90 % safety/control/actuators); UI: `pnpm check`, `pnpm lint`, `pnpm test`. In der Cloud vor uv: `export UV_SYSTEM_CERTS=1; unset UV_NATIVE_TLS`.
- Der core bleibt unverändert. Kein Aktor wird geschaltet. `PlanInputs` bekommt kein neues Feld.
- Zahlen in Sätzen über `_de` (Dezimalkomma, Hälften aufrunden).

## Review Focus

- **Alle Preise nach dem Horizont bekannt** (Horizont endet am Ende der PV-Prognose, danach bekannte Preise): kein Deckel, Restwert wie heute. Test in Task 1 (`test_end_value_uses_prices_after_the_actual_horizon` bleibt grün, dazu der neue Test mit höherer Referenz).
- **Preise blieben aus, Horizont mit Schätzpreisen auf 4 h verlängert** (weniger als 16 bekannte Slots): kein Deckel, Schätzpreise im Horizont zählen nicht. Test in Task 1.
- **Langer Horizont (35 h) mit teurem Vortag:** Nur die letzten 24 h zählen zur Referenz. Test in Task 1.
- **Alter Plan aus der Datenbank** (Gründe ohne `restwert`/`ct_danach`) und Plan mit `end_value_ct` = 0: bisheriger Satz wörtlich, kein `KeyError`. Test in Task 2.
- **Halten vor einer echten Abendspitze, die den Akku bis zur Untergrenze braucht:** bleibt `HALTEN_FUER_SPITZE`, auch mit Restwert. Test in Task 2.

---

### Task 1: Restwert höchstens auf dem bekannten Preisniveau

**Files:**
- Modify: `src/bindaems/app/planning/inputs.py` (`end_value_ct`, neu `end_price_ct`, `end_price_of_value`, `assemble_inputs`, Modul-Docstring neuer Absatz „Restwert ohne zu hohe Schätzpreise“)
- Test: `tests/unit/app/planning/test_inputs.py`

**Interfaces:**
- Produces:
  - `end_price_ct(after: Sequence[PriceInput], known_ct: Sequence[float]) -> float | None` – Preisbasis nach Entscheidungen 1 bis 4; `None` ohne Preise nach dem Horizont. `known_ct` sind die Bezugspreise der bekannten Horizont-Slots aus Entscheidung 1 (der Aufrufer filtert).
  - `end_value_ct(after: Sequence[PriceInput], planning: PlanningSettings, known_ct: Sequence[float] = ()) -> float` – wie bisher `max(0, (η · Basis − wear) · Faktor)` mit `Basis = end_price_ct(...)`; ohne Preise 0. Ohne `known_ct` unverändert (bestehende Aufrufe und Tests).
  - `end_price_of_value(value_ct: float, planning: PlanningSettings) -> float | None` – Umkehrung für den Text: `(value_ct / end_value_factor + wear_ct) / eta(roundtrip_pct)`; `None`, wenn `value_ct <= 0` oder `end_value_factor == 0`.

- [ ] **Step 1: Failing tests** in `test_inputs.py` (`E = math.sqrt(0.88)`):
  - `test_end_value_capped_by_known_horizon_prices`: `assemble(prices=known(NOW, slots=40, ct=30.0) + estimated(NOW + 40 * SLOT, slots=96, ct=44.0))` → `inputs.end_value_ct == pytest.approx((E * 30 - 2) * 0.9)`.
  - `test_end_value_keeps_a_lower_estimate`: wie oben, Schätzpreise 25 ct → `(E * 25 - 2) * 0.9`.
  - `test_end_value_not_capped_when_prices_after_are_known`: `known(NOW, slots=20, ct=30.0) + known(NOW + 20 * SLOT, slots=96, ct=50.0)`, `pv=flat(NOW, 20, 0.0)` → Horizont 20 Slots (Ende der PV-Prognose), alle Preise danach bekannt, Median 50 über der Referenz 30 → kein Deckel: `(E * 50 - 2) * 0.9`.
  - `test_end_value_not_capped_with_few_known_slots`: `known(NOW, slots=10, ct=30.0) + estimated(NOW + 10 * SLOT, slots=120, ct=44.0)` → Horizont 16 Slots (10 bekannt, 6 geschätzt), Referenz hätte nur 10 Werte → `(E * 44 - 2) * 0.9`.
  - `test_end_value_reference_uses_last_24h_of_horizon`: `known(NOW, slots=48, ct=20.0) + known(NOW + 48 * SLOT, slots=48, ct=40.0) + known(NOW + 96 * SLOT, slots=48, ct=42.0) + estimated(NOW + 144 * SLOT, slots=96, ct=44.0)` → Horizont 144 Slots, Referenz der letzten 96 = 41 (über alle 144 wären es 40) → `(E * 41 - 2) * 0.9`.
  - `test_end_price_of_value_inverts_end_value`: `after = [price(c) for c in (30.0, 36.0, 40.0)]`, `v = end_value_ct(after, PlanningSettings())` → `end_price_of_value(v, PlanningSettings()) == pytest.approx(36.0)`; `end_price_of_value(0.0, PlanningSettings()) is None`; `end_price_of_value(10.0, PlanningSettings(end_value_factor=0.0)) is None`.
- [ ] **Step 2:** `pytest tests/unit/app/planning/test_inputs.py -q` → FAIL (Funktionen fehlen, Restwert ohne Deckel).
- [ ] **Step 3:** Funktionen nach den Interfaces. In `assemble_inputs`: `known_ct = [s.import_ct for s in slots if s.origin != "estimated" and s.start >= horizon_end - END_WINDOW]`, an `end_value_ct(..., known_ct)` übergeben; die Mindestzahl 16 (`MIN_KNOWN_SLOTS`) prüft `end_price_ct`. Docstring von `end_value_ct` nennt den Deckel.
- [ ] **Step 4:** Tests grün; dann `pytest tests/unit/app/planning tests/unit/tools -q`. Kippt ein bestehender Test, weil sein Restwert jetzt gedeckelt wird, im Ledger festhalten und den Test nur anpassen, wenn er Schätzpreise nach dem Horizont über dem bekannten Niveau hat (dann mit Begründung im Kommentar); ein Szenario, das scheitert, zuerst als Fehler der Regelung ansehen.
- [ ] **Step 5: Commit** `fix(app): Restwert am Planende höchstens auf dem bekannten Preisniveau`

### Task 2: Zeitplan nennt Restwert und angenommenen Preis

**Files:**
- Modify: `src/bindaems/app/planning/explain.py` (`_SENTENCES` für `HALTEN_RESTWERT` und `NETZLADEN_RESTWERT`, `_main_reason`, Docstring von `_main_reason` Regel 3 und 4)
- Modify: `docs/betrieb.md` (Tabelle der Grundcodes im Abschnitt „Planung“: Beispiele von `NETZLADEN_RESTWERT` und `HALTEN_RESTWERT` mit den neuen Sätzen, „Wann“ von `HALTEN_FUER_SPITZE` und `HALTEN_RESTWERT` nach Entscheidung 7)
- Test: `tests/unit/app/planning/test_explain.py`, `tests/unit/test_docs.py` (`test_plan_reasons_in_the_guide_match_the_code`: Beispiele der beiden Codes mit `restwert` und `ct_danach`)

**Interfaces:**
- Consumes: `end_price_of_value(value_ct, planning)` aus Task 1.
- Produces: `Reason.params` von `HALTEN_RESTWERT` = `{"soc", "um"}` plus, wenn `end_price_of_value(...)` nicht `None` ist, `"restwert": inputs.end_value_ct, "ct_danach": <Preis>`; dasselbe für `NETZLADEN_RESTWERT` zu `{"kw", "ct", "um"}`.

- [ ] **Step 1: Failing tests** in `test_explain.py`:
  - `test_hold_for_remaining_value_names_value_and_price`: `scenario(prices=[20.0] * 6, pv=[0.0] * 6, load=[500.0] * 6, soc_pct=60.0, end_value_ct=21.4)`, alle `HOLD` → `params == {"soc": 60.0, "um": "03:30", "restwert": 21.4, "ct_danach": pytest.approx((21.4 / 0.9 + 2) / math.sqrt(0.88))}`; `sentence(...) == "Akku hält 60 % für die Zeit nach 03:30 Uhr (Restwert 21,4 ct je kWh, Preis danach angenommen 27,5 ct)."`
  - `test_grid_charge_kept_to_end_names_value_and_price`: `_restwert_plan` bekommt den Parameter `end_value_ct: float = 0.0`; mit 33,4 → `sentence(main[3]) == "Akku lädt 2,0 kW aus dem Netz: jetzt 10,0 ct, für die Zeit nach 04:00 Uhr (Restwert 33,4 ct je kWh, Preis danach angenommen 41,7 ct)."` (der bestehende Test ohne Restwert bleibt mit `params == {"kw": 2.0, "ct": 10.0, "um": "04:00"}` grün).
  - `test_restwert_sentences_without_value_stay_as_before`: `sentence(Reason(code="HALTEN_RESTWERT", params={"soc": 40.0, "um": "10:00"})) == "Akku hält 40 % für die Zeit nach 10:00 Uhr."` und ebenso `NETZLADEN_RESTWERT` mit `{"kw": 6.6, "ct": 25.5, "um": "00:00"}`.
  - `test_hold_mostly_kept_to_end_is_remaining_value`: Standardakku (30 kWh, SOC 50 %, `lo` 6 kWh), `prices=[20.0] * 4 + [38.0] + [20.0] * 3`, `load=[1000.0] * 8`, `pv=[0.0] * 8`, Absichten `[HOLD] * 4 + [EV] + [HOLD] * 3`, `end_value_ct=30.0` → Slot 0 `HALTEN_RESTWERT`; derselbe Fall mit `end_value_ct=0.0` → `HALTEN_FUER_SPITZE` (Regel wie heute).
  - `test_hold_for_spike_that_empties_the_battery_stays_spike`: `small_battery()` (10 kWh, `lo` 2 kWh), `soc_pct=40.0`, `prices=[20.0] * 2 + [38.0] * 4`, `load=[0.0] * 2 + [4000.0] * 4`, Absichten `[HOLD] * 2 + [EV] * 4`, `end_value_ct=30.0` → Slot 0 `HALTEN_FUER_SPITZE` (der Block entlädt bis `lo`, es bleibt nichts).
- [ ] **Step 2:** `pytest tests/unit/app/planning/test_explain.py -q` → FAIL.
- [ ] **Step 3:** Sätze: mit `restwert` in den Parametern hängt der Satz vor dem Schlusspunkt ` (Restwert … ct je kWh, Preis danach angenommen … ct)` mit `_de(restwert, 1)` und `_de(ct_danach, 1)` an (Muster wie `_auto_wartet`: Schlüssel fehlt → alter Satz). In `_main_reason` die Parameter nach Interfaces setzen; Regel aus Entscheidung 7 als private Funktion `_mostly_kept(inputs, steps, index) -> bool` vor `_spike_block` prüfen. `docs/betrieb.md` und `test_docs.py` nachziehen (die Tabelle ist die wörtliche Vorlage, `test_plan_reasons_in_the_guide_match_the_code` vergleicht sie mit `sentence`).
- [ ] **Step 4:** `pytest tests/unit/app/planning tests/unit/test_docs.py -q` grün.
- [ ] **Step 5: Commit** `fix(app): Zeitplan nennt Restwert und angenommenen Preis`

### Task 3: Spec, Betriebshandbuch und Übergabe

**Files:**
- Modify: `docs/superpowers/specs/2026-10-08-bindaems-design.md` (neuer Absatz „Stand Plan Restwert ohne zu hohe Schätzpreise (22.12.2026)“ nach „Stand Plan Netzladen auf Vorrat“: Entscheidungen 1 bis 7 knapp, mit Verweis auf diesen Plan; Zeile ~1562 `v_end` um „gedeckelt durch den Median der bekannten Preise der letzten 24 h des Horizonts“ ergänzen)
- Modify: `docs/betrieb.md` (Abschnitt „Planung“, Absatz zum **Restwert** (~6557): Deckel und Beispiel 21.12.2026; neuer Eintrag „Update mit Restwert ohne zu hohe Schätzpreise“ bei den Updates: nur app, keine Migration, keine Einstellung, Rückgang harmlos (ältere app ignoriert die neuen Parameter), Restwertfaktor nach Entscheidung 8)
- Modify: `docs/uebergabe.md` (Kopfblock: Plan-Zeile wie bei den anderen Plänen; Satz „Der Restwertfaktor steht an der Anlage seit 14.11.2026, 19:31 auf 0,6“ durch den Stand vom 21.12.2026 ersetzen (stand auf 0,9, Empfehlung 0,6); neuer Punkt 33 unter „Offen an der Anlage“: ausrollen mit dem nächsten gemeinsamen Pull, danach eine Woche im Zeitplan prüfen, dass tagsüber bei 35–38 ct nicht mehr „Halten … für die Zeit nach 00:00 Uhr“ steht und nachts nicht für die Zeit danach geladen wird, dann Entscheidung 8)
- Test: `tests/unit/test_docs.py` (bestehende Prüfungen)

- [ ] **Step 1:** Texte schreiben.
- [ ] **Step 2:** `pytest tests/unit/test_docs.py -q` grün; volle Prüfkette (Global Constraints).
- [ ] **Step 3: Commit** `docs: Restwert ohne zu hohe Schätzpreise in Spec, Betrieb und Übergabe`

## Nach dem Ausrollen

- Eine Woche Zeitplan und Verlauf ansehen: Tagsüber deckt der Akku das Haus, bei einem Preisniveau wie am 21.12.2026 solange der Preis über ≈ 33 ct (Faktor 0,9) bzw. ≈ 23 ct (0,6) liegt (der Restwert folgt den bekannten Preisen); Netzladen „für die Zeit nach 00:00 Uhr“ nur noch, wenn die bekannten Preise das tragen. Der Text nennt den Restwert und den angenommenen Preis.
- Danach Entscheidung 8 (Faktor bleibt 0,6 oder zurück auf 0,9).
