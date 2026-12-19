"""Guided setup wizard for owners who are not developers.

Plain-language questions, numbered choices, sensible defaults, Enter
accepts the default. Writes the .env settings AND the spots file, so
nobody hand-edits JSON or types coordinates: each spot gets a pin from
its street address (geocoded when online) or is marked "save the pin
by parking there once" (`thpark save-here`).
"""
from __future__ import annotations

from pathlib import Path

from .parking import (SHADES, SPOT_TYPES, WEEKDAY_NAMES, ParkingLocation,
                      ParkingSpot, save_locations)

SPOT_TYPE_ORDER = ["home_garage", "driveway", "street", "carport",
                   "garden_pad", "side_yard", "back_pad", "alley",
                   "parking_lot", "parking_garage", "field", "custom"]


def _ask(input_fn, out, question: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    out(f"{question}{suffix}")
    try:
        answer = input_fn().strip()
    except (EOFError, StopIteration):
        answer = ""
    return answer or default


def _ask_yes_no(input_fn, out, question: str, default: bool = False) -> bool:
    word = "yes" if default else "no"
    answer = _ask(input_fn, out, f"{question} (yes/no)", word).lower()
    return answer in ("y", "yes", "true", "1")


def _ask_choice(input_fn, out, question: str, choices: list[str],
                default_idx: int = 0) -> int:
    out(question)
    for i, c in enumerate(choices, 1):
        out(f"  {i}. {c}")
    raw = _ask(input_fn, out, "Type the number", str(default_idx + 1))
    try:
        idx = int(raw) - 1
    except ValueError:
        idx = default_idx
    return max(0, min(idx, len(choices) - 1))


def default_geocoder(address: str) -> tuple[float, float] | None:
    """Best-effort address → coordinates via OpenStreetMap Nominatim.
    Returns None offline or on any failure; the wizard then marks the
    spot for a park-there-once pin instead of failing."""
    if not address.strip():
        return None
    try:
        import requests
        resp = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": address, "format": "json", "limit": 1},
            headers={"User-Agent": "tesla-home-parking setup"},
            timeout=8)
        data = resp.json()
        if data:
            return float(data[0]["lat"]), float(data[0]["lon"])
    except Exception:
        return None
    return None


def _one_spot(input_fn, out, geocoder, number: int) -> ParkingSpot | None:
    out(f"\nParking spot {number}. Give it the name you would say out loud,")
    out("like \"Garage - back in to charge\" or \"Side Road curb - shady\".")
    name = _ask(input_fn, out, "Spot name (leave blank to finish)", "")
    if not name:
        return None
    type_idx = _ask_choice(
        input_fn, out, "What kind of spot is it?",
        [SPOT_TYPES[t][0] for t in SPOT_TYPE_ORDER], default_idx=1)
    spot_type = SPOT_TYPE_ORDER[type_idx]
    custom_label = ""
    if spot_type == "custom":
        custom_label = _ask(input_fn, out,
                            "Your own words for this kind of spot", "Custom spot")
    road = _ask(input_fn, out,
                "Which road should the car approach from? "
                "(important on a corner — name the street)", "")
    pin_address = _ask(
        input_fn, out,
        "Street address for this exact spot (for the map pin). "
        "Leave blank and you can save the pin later by parking there once", "")
    orient_idx = _ask_choice(
        input_fn, out, "How should the car end up facing?",
        ["Pull in forwards", "Back in (charge port near the cable)",
         "Either way is fine"], default_idx=2)
    orientation = ["pull_in", "back_in", "either"][orient_idx]
    charger = _ask_yes_no(input_fn, out,
                          "Can your charge cable reach the car here?")
    covered = _ask_yes_no(input_fn, out, "Is it covered (roof/carport/garage)?")
    shade_idx = _ask_choice(input_fn, out, "Shade?",
                            ["No shade", "Morning shade", "Afternoon shade",
                             "Shaded most of the day"], default_idx=0)
    sweep_idx = _ask_choice(
        input_fn, out,
        "Any day you must NOT park here (street sweeping, trash day)?",
        ["No — every day is fine"] + WEEKDAY_NAMES, default_idx=0)
    no_days = [] if sweep_idx == 0 else [sweep_idx - 1]
    guests = _ask_yes_no(
        input_fn, out,
        "Should this spot stay free for guests when people visit?")
    priority_raw = _ask(
        input_fn, out,
        "How much do you like this spot, 1 (favorite) to 100 (last resort)",
        "50")
    try:
        priority = max(1, min(100, int(priority_raw)))
    except ValueError:
        priority = 50

    spot = ParkingSpot(
        name=name, spot_type=spot_type, custom_label=custom_label,
        approach_road=road, orientation=orientation, charger=charger,
        covered=covered, shade=SHADES[shade_idx],
        no_parking_weekdays=no_days, reserve_for_guests=guests,
        priority=priority, address=pin_address,
        charge_limit=80 if charger else None,
        sentry=True if spot_type in ("street", "alley", "parking_lot") else None)
    coords = geocoder(pin_address) if pin_address else None
    if coords:
        spot.lat, spot.lon = coords
        spot.approach_lat, spot.approach_lon = coords
        out(f"Map pin saved for {name}.")
    else:
        spot.needs_pin = True
        out(f"No pin yet for {name} — park there once and run "
            "`thpark save-here` to finish it. The spot works in "
            "choices and previews right away.")
    return spot


def run_setup(input_fn=input, out=print, env_path: str = ".env",
              spots_path: str = "~/.thpark/spots.json",
              geocoder=default_geocoder) -> tuple[Path, Path]:
    """Run the wizard. Returns (env_path, spots_path) written."""
    out("Tesla Home Parking setup")
    out("Tesla gives each destination one short list of arrival choices.")
    out("This setup saves EVERY place you really park at home — garage,")
    out("driveway, each street at a corner, garden pad, side gate — so")
    out("your car can pick the right one each night. Enter = default.\n")

    car_name = _ask(input_fn, out, "What do you call your Tesla?", "Model Y")
    vin = _ask(input_fn, out,
               "Its VIN (Tesla app → Controls → Software). "
               "Leave blank to try the demo first", "")
    loc_name = _ask(input_fn, out, "Name for this place", "Home")
    loc_address = _ask(input_fn, out,
                       f"Street address of {loc_name}", "")
    target = _ask(input_fn, out,
                  "Usual charge target, percent (80 is typical)", "80")

    location = ParkingLocation(name=loc_name, address=loc_address)
    coords = geocoder(loc_address) if loc_address else None
    if coords:
        location.lat, location.lon = coords

    out("\nNow add each parking spot, one at a time. Corner homes:")
    out("add each street as its own spot — they are different choices.")
    number = 1
    while True:
        spot = _one_spot(input_fn, out, geocoder, number)
        if spot is None:
            break
        location.spots.append(spot)
        number += 1
        if not _ask_yes_no(input_fn, out, "Add another spot?", default=True):
            break

    if not location.spots:
        out("No spots added — you can rerun `thpark setup` any time. "
            "Tip: `thpark simulate` shows a corner-lot example first.")

    env_lines = [
        "# Written by `thpark setup` — safe to rerun setup to change these.",
        "TESLA_CLIENT_ID=",
        "TESLA_CLIENT_SECRET=",
        "TESLA_REGION=na",
        "TESLA_REDIRECT_URI=http://localhost:8080/callback",
        f"THP_VEHICLES={car_name}={vin}" if vin else "THP_VEHICLES=",
        f"THP_SPOTS_FILE={spots_path}",
        f"THP_DEFAULT_LOCATION={loc_name}",
        f"THP_TARGET_SOC={target}",
        "THP_SERVER_HOST=127.0.0.1",
        "THP_SERVER_PORT=8661",
        "THP_SERVER_API_KEY=",
        "THP_MODEL_ID=tesla-home-parking",
        "THP_AI_BASE_URL=http://localhost:11434/v1",
        "THP_AI_API_KEY=",
        "THP_AI_MODEL=llama3.1",
        "THP_AI_MODE=auto",
        "# 1 = preview navigation instead of sending it (recommended first)",
        "THP_DRY_RUN=1",
    ]
    env_p = Path(env_path)
    env_p.write_text("\n".join(env_lines) + "\n")
    spots_p = save_locations([location], spots_path)
    out(f"\nDone. Settings written to {env_p}; "
        f"{len(location.spots)} spot(s) saved for {loc_name}.")
    out("Next: `thpark simulate` to see a corner-lot week, then "
        "`thpark choose` for tonight's pick. Nothing is sent to your "
        "car while dry-run is on.")
    return env_p, spots_p
