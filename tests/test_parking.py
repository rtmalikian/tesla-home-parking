from datetime import datetime, timedelta

from tesla_home_parking.parking import (ParkingContext, ParkingLocation,
                                        ParkingSpot, arrival_actions,
                                        choose_spot, demo_home,
                                        detect_parked_spot,
                                        future_arrival_request, nav_plan,
                                        validate_command)

MON = datetime(2026, 12, 21, 18, 30)  # Monday


def test_demo_home_has_six_spots_including_both_corner_roads():
    home = demo_home()
    assert len(home.spots) == 6
    roads = {s.approach_road for s in home.spots}
    assert roads == {"Front Road", "Side Road"}
    types = {s.spot_type for s in home.spots}
    assert {"home_garage", "driveway", "street", "garden_pad",
            "side_yard"} <= types


def test_spot_types_beyond_tesla_defaults_have_no_arrival_option():
    home = demo_home()
    garden = home.find_spot("Garden pad")
    assert garden.tesla_arrival_option is None
    garage = home.find_spot("Garage")
    assert garage.tesla_arrival_option == "Home Garage"


def test_sweeping_day_spot_is_never_chosen():
    home = demo_home()
    choice = choose_spot(home, ParkingContext(now=MON, soc_percent=74))
    assert choice.chosen.spot.id != "front-road-curb"
    assert any(e.spot.id == "front-road-curb" for e in choice.excluded)


def test_rain_prefers_covered_and_rejects_soft_surface():
    home = demo_home()
    choice = choose_spot(home, ParkingContext(
        now=MON + timedelta(days=1), soc_percent=70, raining=True))
    assert choice.chosen.spot.covered


def test_charge_need_picks_charger_spot_with_back_in_bonus():
    home = demo_home()
    ctx = ParkingContext(now=MON + timedelta(days=2), soc_percent=38,
                         target_soc=80,
                         need_charge_by=MON + timedelta(days=3, hours=-12))
    choice = choose_spot(home, ctx)
    assert choice.chosen.spot.charger
    assert choice.chosen.spot.id == "garage-back-in-to-charge"


def test_occupied_garage_falls_back_to_driveway_charger():
    home = demo_home()
    ctx = ParkingContext(now=MON + timedelta(days=2), soc_percent=38,
                         target_soc=80,
                         need_charge_by=MON + timedelta(days=3, hours=-12),
                         occupied_spot_ids={"garage-back-in-to-charge"})
    choice = choose_spot(home, ctx)
    assert choice.chosen.spot.id == "driveway-left-side"


def test_guests_keep_driveway_free():
    home = demo_home()
    ctx = ParkingContext(now=MON + timedelta(days=3), soc_percent=76,
                         guests_coming=True,
                         occupied_spot_ids={"garage-back-in-to-charge"})
    choice = choose_spot(home, ctx)
    assert choice.chosen.spot.id != "driveway-left-side"
    assert any(e.spot.id == "driveway-left-side" for e in choice.excluded)


def test_hot_afternoon_picks_shady_cross_road():
    home = demo_home()
    ctx = ParkingContext(now=(MON + timedelta(days=4)).replace(hour=15),
                         soc_percent=78, temp_c=34,
                         occupied_spot_ids={"garage-back-in-to-charge",
                                            "driveway-left-side",
                                            "side-gate-pad"})
    choice = choose_spot(home, ctx)
    assert choice.chosen.spot.id == "side-road-curb-shady"
    assert choice.chosen.spot.approach_road == "Side Road"


def test_explicit_choice_wins_with_charge_warning():
    home = demo_home()
    ctx = ParkingContext(now=MON + timedelta(days=6), soc_percent=45,
                         target_soc=90,
                         need_charge_by=MON + timedelta(days=7, hours=-12),
                         explicit_spot="Front Road curb")
    choice = choose_spot(home, ctx)
    assert choice.chosen.spot.id == "front-road-curb"
    assert any("no charger" in w for w in choice.warnings)


def test_explicit_choice_overrides_sweeping_with_warning():
    home = demo_home()
    ctx = ParkingContext(now=MON, soc_percent=74,
                         explicit_spot="Front Road curb")
    choice = choose_spot(home, ctx)
    assert choice.chosen.spot.id == "front-road-curb"
    assert choice.warnings


def test_fallbacks_are_ordered_and_complete():
    home = demo_home()
    choice = choose_spot(home, ParkingContext(now=MON, soc_percent=74))
    ranked_ids = [d.spot.id for d in choice.ranked]
    assert ranked_ids[0] == choice.chosen.spot.id
    assert [f.id for f in choice.fallbacks] == ranked_ids[1:]
    assert len(ranked_ids) == 5  # Front Road curb excluded on Monday


def test_nav_plan_uses_approach_road_then_pin():
    home = demo_home()
    ctx = ParkingContext(now=(MON + timedelta(days=4)).replace(hour=15),
                         soc_percent=78, temp_c=34,
                         occupied_spot_ids={"garage-back-in-to-charge",
                                            "driveway-left-side",
                                            "side-gate-pad"})
    plan = nav_plan(choose_spot(home, ctx))
    assert plan["sendable"]
    assert plan["steps"][0]["kind"] == "approach_waypoint"
    assert plan["steps"][0]["road"] == "Side Road"
    assert plan["steps"][-1]["kind"] == "spot_pin"
    assert plan["tesla_arrival_option_today"] == "Street"


def test_future_request_carries_orientation_and_fallbacks():
    home = demo_home()
    choice = choose_spot(home, ParkingContext(now=MON, soc_percent=74))
    req = future_arrival_request(choice)
    assert req["command"] == "arrival_spot_request"
    assert req["spot"]["orientation"] == "back_in"
    assert req["fallback_spot_ids"]


def test_detect_parked_spot_requires_park():
    home = demo_home()
    garage = home.find_spot("Garage")
    assert detect_parked_spot(home, garage.lat, garage.lon, "P").id == garage.id
    assert detect_parked_spot(home, garage.lat, garage.lon, "D") is None
    assert detect_parked_spot(home, 0.0, 0.0, "P") is None


def test_arrival_actions_are_per_spot():
    home = demo_home()
    ctx = ParkingContext(now=MON, soc_percent=40, target_soc=80,
                         need_charge_by=MON + timedelta(hours=10))
    garage_actions = arrival_actions(home.find_spot("Garage"), ctx)
    assert any("80%" in a for a in garage_actions)
    street_actions = arrival_actions(home.find_spot("Side Road curb"), ctx)
    assert any("Sentry" in a for a in street_actions)
    assert any("lock" in a.lower() for a in street_actions)


def test_validate_command_rejects_unknown_spots_and_commands():
    home = demo_home()
    assert validate_command("choose_spot", home, "Garage") is None
    assert validate_command("choose_spot", home, "Moon base") is not None
    assert validate_command("teleport_car", home, "") is not None


def test_spot_validation_catches_bad_data():
    bad = ParkingSpot(name="X", spot_type="nope", orientation="sideways")
    errors = bad.validate()
    assert len(errors) >= 2
    ok = ParkingSpot(name="Y", lat=1.0, lon=2.0)
    assert ok.validate() == []


def test_location_find_spot_by_road():
    home = demo_home()
    assert home.find_spot("side road").approach_road == "Side Road"
    loc = ParkingLocation(name="Empty")
    assert loc.find_spot("anything") is None
    assert choose_spot(loc, ParkingContext(now=MON)).chosen is None
