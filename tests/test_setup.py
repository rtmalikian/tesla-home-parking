from tesla_home_parking.config import load_settings
from tesla_home_parking.parking import load_locations
from tesla_home_parking.setup import run_setup


def fake_geocoder(address):
    return (34.5794, -118.1165) if address else None


def test_wizard_writes_env_and_spots(tmp_path):
    answers = iter([
        "Model Y",            # car name
        "",                   # VIN blank (demo first)
        "Home",               # location name
        "1 Front Road",       # location address
        "80",                 # target
        # spot 1: garage
        "Garage - back in to charge",
        "1",                  # home garage
        "Front Road",         # approach road
        "1 Front Road",       # pin address
        "2",                  # back in
        "yes",                # charger
        "yes",                # covered
        "4",                  # shade full
        "1",                  # no sweeping day
        "no",                 # reserve for guests
        "10",                 # priority
        "yes",                # add another
        # spot 2: side road curb
        "Side Road curb - shady",
        "3",                  # street
        "Side Road",
        "",                   # no pin address -> save-here later
        "3",                  # either orientation
        "no",                 # charger
        "no",                 # covered
        "3",                  # afternoon shade
        "3",                  # Tuesday (choice 3 = Tuesday)
        "no",
        "35",
        "no",                 # no more spots
    ])
    out_lines = []
    env_p, spots_p = run_setup(
        input_fn=lambda: next(answers), out=out_lines.append,
        env_path=str(tmp_path / ".env"), spots_path=str(tmp_path / "spots.json"),
        geocoder=fake_geocoder)

    locations = load_locations(spots_p)
    assert len(locations) == 1
    home = locations[0]
    assert [s.name for s in home.spots] == [
        "Garage - back in to charge", "Side Road curb - shady"]
    garage, curb = home.spots
    assert garage.spot_type == "home_garage"
    assert garage.orientation == "back_in"
    assert garage.charger and garage.charge_limit == 80
    assert not garage.needs_pin and garage.lat != 0
    assert curb.approach_road == "Side Road"
    assert curb.no_parking_weekdays == [1]  # Tuesday
    assert curb.needs_pin  # no pin address given

    env = {}
    for line in env_p.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            env[k] = v
    settings = load_settings(env)
    assert settings.default_location == "Home"
    assert settings.dry_run is True


def test_wizard_custom_spot_type(tmp_path):
    answers = iter([
        "Model Y", "", "Home", "", "80",
        "Under the oak tree",
        "12",                 # custom
        "Tree spot",          # custom label
        "Front Road", "", "3", "no", "no", "1", "1", "no", "60",
        "no",
    ])
    env_p, spots_p = run_setup(
        input_fn=lambda: next(answers), out=lambda *_: None,
        env_path=str(tmp_path / ".env"), spots_path=str(tmp_path / "spots.json"),
        geocoder=lambda a: None)
    home = load_locations(spots_p)[0]
    assert home.spots[0].spot_type == "custom"
    assert home.spots[0].type_label == "Tree spot"
