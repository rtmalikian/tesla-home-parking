from tesla_home_parking.config import Settings
from tesla_home_parking.parking import demo_home
from tesla_home_parking.simulator import demo_week, run_demo, simulate_week


def test_corner_lot_week_matches_expectations():
    home = demo_home()
    nights = demo_week()
    results = simulate_week()
    assert len(results) == 7
    for night, (_label, choice) in zip(nights, results):
        assert choice.chosen is not None, night.label
        assert choice.chosen.spot.id == night.expect_spot_id, (
            f"{night.label}: got {choice.chosen.spot.id}, "
            f"expected {night.expect_spot_id}")


def test_week_invariants():
    home = demo_home()
    for night, (_label, choice) in zip(demo_week(), simulate_week()):
        chosen = choice.chosen.spot
        # Never a sweeping-day spot unless the owner explicitly demanded it.
        if not night.ctx.explicit_spot:
            assert night.ctx.now.weekday() not in chosen.no_parking_weekdays
        # Never a soft surface in rain.
        if night.ctx.raining:
            assert chosen.surface not in ("grass", "dirt", "gravel")
        # Charge need without explicit override -> charger spot.
        if night.ctx.needs_charge and not night.ctx.explicit_spot:
            assert chosen.charger
        # Fallbacks always exist for the demo home.
        assert choice.fallbacks


def test_sunday_warning_fires():
    _label, choice = simulate_week()[-1]
    assert choice.warnings
    assert "no charger" in choice.warnings[0]


def test_run_demo_answers():
    results = run_demo(Settings(ai_mode="never"))
    answers = {q: a for q, a, _ in results}
    assert "Garage - back in to charge" in answers["Where should I park tonight?"]
    assert "Side Road curb - shady" in answers["Park on the shady side road"]
    assert "Garden pad" in answers["List my parking spots"]
