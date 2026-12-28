"""Tests der Eingangsdaten: Horizont, Restwert und Leistungspreis je Monat (Plan 3b, Task 3);
P25, voriger Plan der Autos und geplante Autos (Plan 4b, Task 9)."""

from __future__ import annotations

import math

import pytest
from sqlalchemy import Engine, update
from tests.plan_helpers import (
    NOW,
    assemble,
    at,
    estimated,
    flat,
    known,
    planned_car,
    previous_plan,
    price,
    sample_inputs,
    sample_plan,
    state,
    with_power_price,
)

from bindaems.app.db.schema import plan_inputs_table
from bindaems.app.planning.battery_model import params_of, sim_slots
from bindaems.app.planning.inputs import (
    END_WINDOW,
    MAX_SLOTS,
    PeakMonth,
    PlanInputs,
    PlanningUnavailable,
    SlotInput,
    end_price_of_value,
    end_value_ct,
    horizon_prices,
    peak_months,
)
from bindaems.app.planning.store import PlanStore
from bindaems.shared.plan import StormWarning
from bindaems.shared.settings import PlanningSettings, StormSettings, TariffSettings
from bindaems.shared.timeutil import SLOT, slot_start


def test_horizon_runs_to_last_known_price_max_36h():
    prices = known(NOW, slots=200)
    horizon, after = horizon_prices(prices, NOW)
    assert len(horizon) == MAX_SLOTS == 144 and horizon[0].start == at("2026-10-16T10:00:00+00:00")
    assert after[0].start == horizon[-1].start + SLOT
    assert after[-1].start < horizon[-1].start + SLOT + END_WINDOW


def test_horizon_ends_at_last_known_price():
    horizon, after = horizon_prices(known(NOW, slots=40), NOW)
    assert len(horizon) == 40 and after == []


def test_short_prices_extend_to_4h_with_estimates():
    prices = known(NOW, slots=8) + estimated(NOW + 8 * SLOT, slots=40)
    horizon, _ = horizon_prices(prices, NOW)
    assert len(horizon) == 16 and [p.origin for p in horizon[8:]] == ["estimated"] * 8


def test_estimates_do_not_extend_a_long_horizon():
    prices = known(NOW, slots=20) + estimated(NOW + 20 * SLOT, slots=40)
    horizon, after = horizon_prices(prices, NOW)
    assert len(horizon) == 20 and after[0].origin == "estimated"


def test_estimates_stop_at_a_gap():
    prices = known(NOW, slots=8) + estimated(NOW + 10 * SLOT, slots=40)
    horizon, _ = horizon_prices(prices, NOW)
    assert len(horizon) == 8


def test_prices_before_the_current_slot_are_ignored():
    horizon, _ = horizon_prices(known(NOW - 4 * SLOT, slots=30), NOW)
    assert horizon[0].start == at("2026-10-16T10:00:00+00:00") and len(horizon) == 26


def test_no_price_for_current_slot_is_unavailable():
    with pytest.raises(PlanningUnavailable, match="kein Preis für den aktuellen Slot"):
        assemble(prices=known(NOW + SLOT, slots=20))


def test_unavailable_carries_reason_without_prefix():
    with pytest.raises(PlanningUnavailable) as caught:
        assemble(battery=None)
    assert caught.value.reason == "kein SOC vom core" and str(caught.value) == "kein SOC vom core"


def test_horizon_stops_at_missing_forecast():
    inputs = assemble(prices=known(NOW, slots=40), pv=flat(NOW, 10, 0.0))
    assert len(inputs.slots) == 10


def test_horizon_stops_at_missing_load_forecast():
    inputs = assemble(prices=known(NOW, slots=40), load=flat(NOW, 7, 500.0))
    assert len(inputs.slots) == 7


def test_too_short_horizon_is_unavailable():
    with pytest.raises(PlanningUnavailable, match="zu wenig Daten für einen Plan"):
        assemble(prices=known(NOW, slots=40), load=flat(NOW, 3, 500.0))


def test_four_slots_are_enough():
    assert len(assemble(load=flat(NOW, 4, 500.0)).slots) == 4


@pytest.mark.parametrize(
    "field,reason",
    [
        ("battery", "kein SOC vom core"),
        ("pv", "keine PV-Prognose"),
        ("load", "keine Lastprognose"),
    ],
)
def test_missing_inputs_are_unavailable(field, reason):
    with pytest.raises(PlanningUnavailable, match=reason):
        assemble(**{field: None})


def test_check_order_is_battery_price_pv_load():
    with pytest.raises(PlanningUnavailable, match="kein SOC"):
        assemble(battery=None, prices=[], pv=None, load=None)
    with pytest.raises(PlanningUnavailable, match="kein Preis"):
        assemble(prices=[], pv=None, load=None)
    with pytest.raises(PlanningUnavailable, match="keine PV-Prognose"):
        assemble(pv=None, load=None)


def test_horizon_over_dst_day():
    now = at("2026-10-24T22:00:00+00:00")  # 25. 10. 00:00 lokal
    inputs = assemble(now=now, prices=known(now, slots=100))
    assert len(inputs.slots) == 100 and inputs.slots[-1].start == at("2026-10-25T22:45:00+00:00")


def test_slots_carry_forecasts_and_prices():
    inputs = assemble(
        prices=known(NOW, slots=20, ct=12.5, feed_in=4.0) + estimated(NOW + 20 * SLOT, slots=3),
        pv=flat(NOW, 200, 700.0),
        load=flat(NOW, 200, 300.0),
    )
    first = inputs.slots[0]
    assert (first.pv_w, first.load_w, first.import_ct, first.feed_in_ct) == (
        700.0,
        300.0,
        12.5,
        4.0,
    )
    assert first.origin == "primary" and inputs.created_at == NOW


def test_end_value_from_median_after_horizon():
    after = [price(ct) for ct in (10.0, 20.0, 30.0)]
    assert end_value_ct(after, PlanningSettings()) == pytest.approx(
        (math.sqrt(0.88) * 20 - 2) * 0.9
    )
    assert end_value_ct([], PlanningSettings()) == 0.0
    assert end_value_ct([price(1.0)], PlanningSettings()) == 0.0


def test_end_value_uses_prices_after_the_actual_horizon():
    prices = known(NOW, slots=20, ct=10.0) + known(NOW + 20 * SLOT, slots=96, ct=40.0)
    inputs = assemble(prices=prices, pv=flat(NOW, 12, 0.0))  # Prognose endet nach 12 Slots
    # nach Slot 12 liegen 8 Preise zu 10 ct und 88 zu 40 ct im 24-h-Fenster: Median 40 ct
    assert inputs.end_value_ct == pytest.approx((math.sqrt(0.88) * 40 - 2) * 0.9)


def test_end_value_capped_by_known_horizon_prices():
    prices = known(NOW, slots=40, ct=30.0) + estimated(NOW + 40 * SLOT, slots=96, ct=44.0)
    inputs = assemble(prices=prices)
    assert inputs.end_value_ct == pytest.approx((math.sqrt(0.88) * 30 - 2) * 0.9)


def test_end_value_keeps_a_lower_estimate():
    prices = known(NOW, slots=40, ct=30.0) + estimated(NOW + 40 * SLOT, slots=96, ct=25.0)
    inputs = assemble(prices=prices)
    assert inputs.end_value_ct == pytest.approx((math.sqrt(0.88) * 25 - 2) * 0.9)


def test_end_value_not_capped_when_prices_after_are_known():
    prices = known(NOW, slots=20, ct=30.0) + known(NOW + 20 * SLOT, slots=96, ct=50.0)
    inputs = assemble(prices=prices, pv=flat(NOW, 20, 0.0))  # Prognose endet nach 20 Slots
    assert len(inputs.slots) == 20
    assert inputs.end_value_ct == pytest.approx((math.sqrt(0.88) * 50 - 2) * 0.9)


def test_end_value_not_capped_with_few_known_slots():
    prices = known(NOW, slots=10, ct=30.0) + estimated(NOW + 10 * SLOT, slots=120, ct=44.0)
    inputs = assemble(prices=prices)
    assert len(inputs.slots) == 16
    assert inputs.end_value_ct == pytest.approx((math.sqrt(0.88) * 44 - 2) * 0.9)


def test_end_value_reference_uses_last_24h_of_horizon():
    prices = (
        known(NOW, slots=48, ct=20.0)
        + known(NOW + 48 * SLOT, slots=48, ct=40.0)
        + known(NOW + 96 * SLOT, slots=48, ct=42.0)
        + estimated(NOW + 144 * SLOT, slots=96, ct=44.0)
    )
    inputs = assemble(prices=prices)
    assert len(inputs.slots) == 144
    # die letzten 96 Slots: Median 41 ct (über alle 144 wären es 40 ct)
    assert inputs.end_value_ct == pytest.approx((math.sqrt(0.88) * 41 - 2) * 0.9)


def test_end_value_capped_with_mixed_window_after_horizon():
    # Danach stehen bekannte und geschätzte Preise: Ein Schätzpreis genügt für den Deckel.
    prices = (
        known(NOW, slots=40, ct=30.0)
        + known(NOW + 40 * SLOT, slots=20, ct=44.0)
        + estimated(NOW + 60 * SLOT, slots=96, ct=44.0)
    )
    inputs = assemble(prices=prices, pv=flat(NOW, 40, 0.0))  # Prognose endet nach 40 Slots
    assert len(inputs.slots) == 40
    assert inputs.end_value_ct == pytest.approx((math.sqrt(0.88) * 30 - 2) * 0.9)


def test_end_value_capped_with_exactly_16_known_slots():
    prices = known(NOW, slots=16, ct=30.0) + estimated(NOW + 16 * SLOT, slots=96, ct=44.0)
    inputs = assemble(prices=prices)
    assert len(inputs.slots) == 16
    assert inputs.end_value_ct == pytest.approx((math.sqrt(0.88) * 30 - 2) * 0.9)


def test_end_price_of_value_inverts_end_value():
    after = [price(ct) for ct in (30.0, 36.0, 40.0)]
    value = end_value_ct(after, PlanningSettings())
    assert end_price_of_value(value, PlanningSettings()) == pytest.approx(36.0)
    assert end_price_of_value(0.0, PlanningSettings()) is None
    assert end_price_of_value(10.0, PlanningSettings(end_value_factor=0.0)) is None


def test_peak_months_current_and_next():
    tariff = with_power_price(value_eur=30.0, above_eur=60.0, valid_from="2027-01-01")
    starts = [
        at("2027-01-31T22:30:00+00:00"),
        at("2027-01-31T22:45:00+00:00"),
        at("2027-01-31T23:00:00+00:00"),
    ]
    months = peak_months(starts, tariff, month_peak_kw=3.4)
    assert [(m.month, m.peak0_kw) for m in months] == [("2027-01", 3.4), ("2027-02", 2.0)]
    assert months[0].below_ct_per_kw == pytest.approx(300.0)
    assert months[0].above_ct_per_kw == pytest.approx(600.0)
    assert months[0].tier_kw == 10.0


def test_peak_zero_is_at_least_the_minimum():
    tariff = with_power_price(value_eur=30.0, valid_from="2027-01-01", minimum_kw=2.0)
    [month] = peak_months([at("2027-01-10T10:00:00+00:00")], tariff, month_peak_kw=0.5)
    assert month.peak0_kw == 2.0
    [month] = peak_months([at("2027-01-10T10:00:00+00:00")], tariff, month_peak_kw=None)
    assert month.peak0_kw == 2.0 and month.above_ct_per_kw == month.below_ct_per_kw


def test_peak_months_skip_months_without_power_price():
    tariff = with_power_price(value_eur=30.0, valid_from="2027-02-01")
    starts = [at("2027-01-31T22:30:00+00:00"), at("2027-01-31T23:00:00+00:00")]
    assert [m.month for m in peak_months(starts, tariff, 3.0)] == ["2027-02"]
    assert peak_months([], tariff, 3.0) == []


def test_missing_power_rate_has_no_peak_months():
    assert peak_months([at("2027-03-01T10:00:00+00:00")], TariffSettings(), 5.0) == []


def test_soft_rate_gives_a_virtual_month_without_power_price():
    # Plan Netzgrenze je Phase, Entscheidung 8: ohne Leistungspreis mit Satz ein gedachter Monat
    starts = [at("2026-11-10T10:00:00+00:00"), at("2026-11-10T10:15:00+00:00")]
    assert peak_months(starts, TariffSettings(), 9.2, soft_ct_per_kw=100.0) == [
        PeakMonth(
            month="2026-11",
            virtual=True,
            peak0_kw=9.2,
            tier_kw=0,
            below_ct_per_kw=0,
            above_ct_per_kw=100,
        )
    ]
    assert peak_months(starts, TariffSettings(), 9.2, soft_ct_per_kw=0.0) == []
    assert peak_months(starts, TariffSettings(), 9.2) == []


def test_soft_rate_starts_later_virtual_months_at_zero():
    starts = [at("2026-11-30T22:45:00+00:00"), at("2026-11-30T23:00:00+00:00")]
    months = peak_months(starts, TariffSettings(), 9.2, soft_ct_per_kw=100.0)
    assert [(m.month, m.peak0_kw, m.virtual) for m in months] == [
        ("2026-11", 9.2, True),
        ("2026-12", 0.0, True),
    ]


def test_real_power_price_wins_over_the_soft_rate():
    tariff = with_power_price(value_eur=30.0, above_eur=60.0, valid_from="2027-01-01")
    starts = [at("2027-01-10T10:00:00+00:00")]
    [real] = peak_months(starts, tariff, 3.4, soft_ct_per_kw=100.0)
    assert (real.month, real.virtual, real.peak0_kw, real.tier_kw) == ("2027-01", False, 3.4, 10.0)
    assert real.above_ct_per_kw == pytest.approx(600.0)
    # Jahreswechsel: Dezember gedacht, Januar echt
    starts = [at("2026-12-31T22:45:00+00:00"), at("2026-12-31T23:00:00+00:00")]
    months = peak_months(starts, tariff, 3.4, soft_ct_per_kw=100.0)
    assert [(m.month, m.virtual) for m in months] == [("2026-12", True), ("2027-01", False)]


def test_inputs_carry_the_virtual_month_of_the_soft_rate():
    inputs = assemble(month_peak_kw=4.0)
    assert [(m.month, m.peak0_kw, m.virtual, m.above_ct_per_kw) for m in inputs.peak_months] == [
        ("2026-10", 4.0, True, 100.0)
    ]
    assert assemble(planning=PlanningSettings(peak_soft_ct_per_kw=0.0)).peak_months == []


def test_inputs_carry_peak_months():
    tariff = with_power_price(value_eur=30.0, valid_from="2026-01-01")
    inputs = assemble(tariff=tariff, month_peak_kw=4.0)
    assert [(m.month, m.peak0_kw) for m in inputs.peak_months] == [("2026-10", 4.0)]
    assert inputs.month_peak_kw == 4.0


def test_inputs_carry_the_support_threshold():
    assert assemble().support_soc_pct == 70.0
    assert assemble(support_soc_pct=85.0).support_soc_pct == 85.0


def test_inputs_carry_the_budget_floors():
    inputs = assemble()
    assert (inputs.peak_target_kw, inputs.car_floor_kw) == (None, 0.0)
    inputs = assemble(peak_target_kw=8.0, car_floor_kw=3.45)
    assert (inputs.peak_target_kw, inputs.car_floor_kw) == (8.0, 3.45)


def test_missing_feed_in_counts_as_zero():
    inputs = assemble(prices=known(NOW, slots=20, feed_in=None))
    assert sim_slots(inputs)[0].feed_in_ct is None  # das Akkumodell rechnet mit 0 ct


def test_bms_limits_apply_to_first_hour():
    inputs = assemble(battery=state(limit_now_charge_w=3000.0))
    assert [s.max_charge_w for s in sim_slots(inputs)[3:5]] == [3000.0, 10000.0]


def test_bms_limits_never_raise_the_configured_limits():
    inputs = assemble(battery=state(limit_now_charge_w=50000.0, limit_now_discharge_w=2000.0))
    slots = sim_slots(inputs)
    assert slots[0].max_charge_w == 10000.0
    assert [s.max_discharge_w for s in slots[:5]] == [2000.0] * 4 + [12000.0]


def test_sim_slots_follow_inputs():
    inputs = assemble(pv=flat(NOW, 200, 700.0), load=flat(NOW, 200, 300.0))
    first = sim_slots(inputs)[0]
    assert (first.start, first.pv_w, first.load_w, first.import_ct) == (
        inputs.slots[0].start,
        700.0,
        300.0,
        20.0,
    )


def test_params_of_uses_reserve_and_cap():
    params = params_of(assemble(battery=state(soc_pct=50.0)))
    assert (params.capacity_kwh, params.lo_kwh, params.hi_kwh) == (30.0, 6.0, 30.0)
    assert params.eta_ch == params.eta_dis == pytest.approx(math.sqrt(0.88))


def test_params_of_widens_limits_around_soc_outside_them():
    below = params_of(assemble(battery=state(soc_pct=10.0)))
    assert below.lo_kwh == pytest.approx(3.0)
    above = params_of(assemble(battery=state(soc_pct=100.0, soc_max_pct=90.0)))
    assert above.hi_kwh == pytest.approx(30.0)


def test_previous_plan_battery_power_for_first_four_slots():
    inputs = assemble(previous=previous_plan(battery_w=-1500.0, slots=8))
    assert [s.prev_battery_w for s in inputs.slots[:5]] == [-1500.0] * 4 + [None]


def test_previous_plan_charging_is_positive_and_gaps_are_none():
    inputs = assemble(previous=previous_plan(battery_w=800.0, slots=2))
    assert [s.prev_battery_w for s in inputs.slots[:4]] == [800.0, 800.0, None, None]
    assert all(s.prev_battery_w is None for s in assemble().slots)


def test_previous_plan_car_power_for_first_four_slots():
    previous = previous_plan(battery_w=0.0, slots=8)
    slots = [
        slot.model_copy(update={"ev_w": {"tesla": 6900.0}} if i < 2 else {})
        for i, slot in enumerate(previous.slots)
    ]
    inputs = assemble(previous=previous.model_copy(update={"slots": slots}))
    assert [s.prev_ev_w for s in inputs.slots[:5]] == [
        {"tesla": 6900.0},
        {"tesla": 6900.0},
        {},
        {},
        None,
    ]
    assert all(s.prev_ev_w is None for s in assemble().slots)


def test_slots_carry_p25_and_fall_back_without_it():
    p25 = flat(NOW, 3, 400.0)
    inputs = assemble(pv=flat(NOW, 200, 700.0), pv_p25_w=p25)
    assert [s.pv_p25_w for s in inputs.slots[:4]] == [400.0, 400.0, 400.0, None]
    assert len(inputs.slots) == MAX_SLOTS  # fehlt P25, endet der Horizont nicht
    assert all(s.pv_p25_w is None for s in assemble().slots)


def test_inputs_carry_the_planned_vehicles():
    seen: list[int] = []

    def cars(slots):
        seen.append(len(slots))
        return [planned_car()]

    inputs = assemble(load=flat(NOW, 10, 500.0), vehicles=cars)
    assert seen == [10] and inputs.vehicles == [planned_car()]
    assert assemble().vehicles == []


def test_old_inputs_load_without_vehicles(store: PlanStore, engine: Engine) -> None:
    saved = store.save(
        sample_plan(created="2026-10-16T10:01:00+00:00", slots=["10:00"]), sample_inputs()
    )
    assert saved.id is not None
    data = sample_inputs().model_dump(mode="json")
    del data["vehicles"]
    for slot in data["slots"]:
        del slot["pv_p25_w"]
        del slot["prev_ev_w"]
    with engine.begin() as conn:
        conn.execute(
            update(plan_inputs_table)
            .where(plan_inputs_table.c.plan_id == saved.id)
            .values(data=data)
        )
    inputs = store.inputs_of(saved.id)
    assert inputs is not None and inputs.vehicles == []
    assert all(s.pv_p25_w is None and s.prev_ev_w is None for s in inputs.slots)
    expected = sample_inputs()
    old_slots = [s.model_copy(update={"pv_p25_w": None, "prev_ev_w": None}) for s in expected.slots]
    assert inputs == expected.model_copy(update={"vehicles": [], "slots": old_slots})


def test_old_inputs_without_expected_cars_load(store: PlanStore, engine: Engine) -> None:
    # Gespeicherte Autos aus 5a kennen ``expected`` und ``arrival_at`` nicht
    saved = store.save(
        sample_plan(created="2026-10-16T10:01:00+00:00", slots=["10:00"]), sample_inputs()
    )
    assert saved.id is not None
    data = sample_inputs().model_dump(mode="json")
    for car in data["vehicles"]:
        assert (car["expected"], car["arrival_at"]) == (False, None)
        del car["expected"]
        del car["arrival_at"]
    with engine.begin() as conn:
        conn.execute(
            update(plan_inputs_table)
            .where(plan_inputs_table.c.plan_id == saved.id)
            .values(data=data)
        )
    inputs = store.inputs_of(saved.id)
    assert inputs is not None
    assert [(car.expected, car.arrival_at) for car in inputs.vehicles] == [(False, None)]
    assert inputs == sample_inputs()


def test_expected_cars_follow_the_plugged_ones_and_round_trip(
    store: PlanStore,
) -> None:
    arrival = NOW + 4 * SLOT
    expected = planned_car(key="egolf", expected=True, arrival_at=arrival, soc_pct=30.0)
    inputs = assemble(
        load=flat(NOW, 10, 500.0),
        vehicles=lambda slots: [planned_car(), expected],
    )
    assert [(car.key, car.expected) for car in inputs.vehicles] == [
        ("tesla", False),
        ("egolf", True),
    ]
    saved = store.save(sample_plan(created="2026-10-16T10:01:00+00:00", slots=["10:00"]), inputs)
    assert saved.id is not None
    loaded = store.inputs_of(saved.id)
    assert loaded is not None and loaded.vehicles[1].arrival_at == arrival
    assert loaded == inputs


def test_old_inputs_load_without_grid_energy_at_start(store: PlanStore, engine: Engine) -> None:
    # Fix-Welle F2: Eingangsdaten vor dem Feld ``grid_in_battery_at_start`` laden mit „nein“
    saved = store.save(
        sample_plan(created="2026-10-16T10:01:00+00:00", slots=["10:00"]), sample_inputs()
    )
    assert saved.id is not None
    data = sample_inputs().model_dump(mode="json")
    assert data.pop("grid_in_battery_at_start") is False
    with engine.begin() as conn:
        conn.execute(
            update(plan_inputs_table)
            .where(plan_inputs_table.c.plan_id == saved.id)
            .values(data=data)
        )
    inputs = store.inputs_of(saved.id)
    assert inputs is not None and inputs.grid_in_battery_at_start is False
    assert inputs == sample_inputs()
    carried = sample_inputs().model_copy(update={"grid_in_battery_at_start": True})
    assert PlanInputs.model_validate_json(carried.model_dump_json()) == carried


def test_old_inputs_load_without_virtual_months(store: PlanStore, engine: Engine) -> None:
    # Entscheidung 8: Eingangsdaten vor dem gedachten Satz laden mit echten Monaten und Satz 100
    saved = store.save(
        sample_plan(created="2026-10-16T10:01:00+00:00", slots=["10:00"]), sample_inputs()
    )
    assert saved.id is not None
    data = sample_inputs().model_dump(mode="json")
    assert data["peak_months"] and all(m.pop("virtual") is False for m in data["peak_months"])
    assert data["planning"].pop("peak_soft_ct_per_kw") == 100.0
    with engine.begin() as conn:
        conn.execute(
            update(plan_inputs_table)
            .where(plan_inputs_table.c.plan_id == saved.id)
            .values(data=data)
        )
    inputs = store.inputs_of(saved.id)
    assert inputs is not None and not any(m.virtual for m in inputs.peak_months)
    assert inputs == sample_inputs()


# Unwetter-Reserve (Plan Unwetter-Reserve, Task 4)

_THUNDER = StormWarning(
    warn_id=7,
    version=1,
    kind="gewitter",
    level=2,
    begin=at("2026-10-16T12:00:00+00:00"),  # 14:00 Ortszeit
    end=at("2026-10-16T14:00:00+00:00"),
    text="Gewitter",
)
_YELLOW = _THUNDER.model_copy(update={"warn_id": 8, "level": 1})


def _storm_planning(*, enabled: bool) -> PlanningSettings:
    return PlanningSettings(storm=StormSettings(enabled=enabled))


def test_assemble_sets_floors() -> None:
    inputs = assemble(planning=_storm_planning(enabled=True), storm_warnings=[_YELLOW, _THUNDER])
    floors = [s.storm_floor_pct for s in inputs.slots]
    # Slots ab 10:00 UTC: 11:00 (eine Stunde Vorlauf) bis 14:00 UTC sind Slot 4 bis 15
    assert [i for i, f in enumerate(floors) if f is not None] == list(range(4, 16))
    assert {f for f in floors if f is not None} == {40.0}
    assert inputs.storm_warnings == [_THUNDER]  # Gelb liegt unter der Warnstufe


def test_assemble_without_switch_has_no_floors() -> None:
    inputs = assemble(planning=_storm_planning(enabled=False), storm_warnings=[_THUNDER])
    assert all(s.storm_floor_pct is None for s in inputs.slots)
    assert inputs.storm_warnings == []
    plain = assemble()
    assert plain.storm_warnings == [] and all(s.storm_floor_pct is None for s in plain.slots)


def test_assemble_floor_is_capped_at_the_highest_soc() -> None:
    inputs = assemble(
        planning=_storm_planning(enabled=True),
        battery=state(soc_max_pct=35.0),
        storm_warnings=[_THUNDER],
    )
    assert {s.storm_floor_pct for s in inputs.slots[4:16]} == {35.0}


def test_stored_inputs_without_snow_load() -> None:
    # Eingangsdaten vor dem Plan „Schnee auf den Modulen“ laden ohne Schneeanteil
    data = sample_inputs().model_dump(mode="json")
    for slot in data["slots"]:
        assert slot.pop("pv_snow_pct") is None
    assert all(s.pv_snow_pct is None for s in PlanInputs.model_validate(data).slots)
    assert SlotInput.model_validate(data["slots"][0]).pv_snow_pct is None


def test_old_inputs_load_without_storm(store: PlanStore, engine: Engine) -> None:
    # Eingangsdaten vor der Unwetter-Reserve laden ohne Warnungen und ohne Untergrenzen
    saved = store.save(
        sample_plan(created="2026-10-16T10:01:00+00:00", slots=["10:00"]), sample_inputs()
    )
    assert saved.id is not None
    data = sample_inputs().model_dump(mode="json")
    assert data.pop("storm_warnings") == []
    for slot in data["slots"]:
        assert slot.pop("storm_floor_pct") is None
    with engine.begin() as conn:
        conn.execute(
            update(plan_inputs_table)
            .where(plan_inputs_table.c.plan_id == saved.id)
            .values(data=data)
        )
    inputs = store.inputs_of(saved.id)
    assert inputs == sample_inputs()
    stormy = assemble(planning=_storm_planning(enabled=True), storm_warnings=[_THUNDER])
    assert PlanInputs.model_validate_json(stormy.model_dump_json()) == stormy


def test_end_need_from_load_minus_pv_after_horizon() -> None:
    inputs = assemble(
        prices=known(NOW, slots=20), pv=flat(NOW, 200, 0.0), load=flat(NOW, 200, 500.0)
    )

    assert len(inputs.slots) == 20
    assert inputs.end_need_kwh == pytest.approx(96 * 0.5 * 0.25 / math.sqrt(0.88))


def test_end_need_counts_only_net_load() -> None:
    surplus = assemble(
        prices=known(NOW, slots=20), pv=flat(NOW, 200, 800.0), load=flat(NOW, 200, 500.0)
    )
    deficit = assemble(
        prices=known(NOW, slots=20), pv=flat(NOW, 200, 300.0), load=flat(NOW, 200, 500.0)
    )

    assert surplus.end_need_kwh == 0.0
    assert deficit.end_need_kwh == pytest.approx(96 * 0.2 * 0.25 / math.sqrt(0.88))


def test_end_need_uses_slot_a_day_earlier() -> None:
    first = slot_start(NOW)
    load = {first + i * SLOT: 500.0 for i in range(96 + 48)}
    for i in range(48, 96):
        load[first + i * SLOT] = 1000.0

    inputs = assemble(prices=known(NOW, slots=96), pv=flat(NOW, 96 + 48, 0.0), load=load)

    assert len(inputs.slots) == 96
    assert inputs.end_need_kwh == pytest.approx((48 * 0.5 + 48 * 1.0) * 0.25 / math.sqrt(0.88))


def test_end_need_scales_up_partial_window() -> None:
    inputs = assemble(prices=known(NOW, slots=16), pv=flat(NOW, 26, 0.0), load=flat(NOW, 26, 500.0))

    assert len(inputs.slots) == 16
    # 10 Slots direkt, 16 über den Slot 24 h davor, 70 fehlen: 26 Slots auf 96 hochgerechnet
    assert inputs.end_need_kwh == pytest.approx(96 * 0.5 * 0.25 / math.sqrt(0.88))


def test_end_need_without_forecast_after_uses_day_before() -> None:
    inputs = assemble(prices=known(NOW, slots=16), pv=flat(NOW, 16, 0.0), load=flat(NOW, 16, 400.0))

    assert inputs.end_need_kwh == pytest.approx(96 * 0.4 * 0.25 / math.sqrt(0.88))


def test_stored_inputs_without_end_need_load_as_none() -> None:
    data = sample_inputs().model_dump(mode="json")
    data.pop("end_need_kwh", None)

    assert PlanInputs.model_validate(data).end_need_kwh is None
