"""thpark command line: setup, spots, choose, save-here, arrived,
simulate, serve, auth.

Owner-first: every command previews in plain English before anything
reaches a real car, and dry-run is the default.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta

from .config import ConfigError, load_settings
from .parking import (ParkingContext, arrival_actions, choose_spot,
                      demo_home, detect_parked_spot, load_locations,
                      nav_plan, save_locations)
from .setup import run_setup


def _settings_or_exit():
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except Exception:
        pass
    try:
        return load_settings()
    except ConfigError as exc:
        print(f"Setup problem: {exc}")
        print("Fix: run `thpark setup` — it rewrites the settings for you.")
        raise SystemExit(2)


def _locations(settings, demo: bool = False):
    if demo:
        return [demo_home()]
    locations = load_locations(settings.spots_file)
    if not locations:
        print("No saved parking spots yet.")
        print("Fix: run `thpark setup`, or try `thpark choose --demo` "
              "to see the corner-lot example.")
        raise SystemExit(2)
    return locations


def _pick_location(locations, name: str, settings):
    for loc in locations:
        if name and loc.name.lower() == name.lower():
            return loc
    for loc in locations:
        if loc.name == settings.default_location:
            return loc
    return locations[0]


def cmd_setup(args) -> int:
    run_setup(env_path=args.env, spots_path=args.spots)
    return 0


def cmd_spots(args) -> int:
    settings = _settings_or_exit()
    locations = _locations(settings, demo=args.demo)
    for loc in locations:
        print(f"{loc.name}" + (f" — {loc.address}" if loc.address else ""))
        for s in loc.spots:
            bits = [s.type_label]
            if s.approach_road:
                bits.append(f"via {s.approach_road}")
            if s.charger:
                bits.append("charger")
            if s.covered:
                bits.append("covered")
            if s.shade != "none":
                bits.append(f"{s.shade} shade")
            if s.no_parking_weekdays:
                from .parking import WEEKDAY_NAMES
                bits.append("no parking " + ", ".join(
                    WEEKDAY_NAMES[d] for d in s.no_parking_weekdays))
            if s.needs_pin:
                bits.append("PIN NEEDED (park there, run save-here)")
            print(f"  - {s.name} ({', '.join(bits)})")
    return 0


def cmd_choose(args) -> int:
    settings = _settings_or_exit()
    locations = _locations(settings, demo=args.demo)
    loc = _pick_location(locations, args.location, settings)
    now = datetime.now()
    need_by = None
    if args.need_charge_by:
        hour_s, _, min_s = args.need_charge_by.partition(":")
        need_by = now.replace(hour=int(hour_s), minute=int(min_s or 0),
                              second=0, microsecond=0)
        if need_by <= now:
            need_by += timedelta(days=1)
    ctx = ParkingContext(
        now=now, soc_percent=args.soc, target_soc=args.target,
        need_charge_by=need_by, raining=args.rain, temp_c=args.temp,
        guests_coming=args.guests, explicit_spot=args.spot or "",
        occupied_spot_ids={s.id for s in loc.spots
                           if s.name.lower() in [o.lower() for o in args.occupied]})
    choice = choose_spot(loc, ctx)
    print(choice.summary())
    if choice.chosen is None:
        return 1
    actions = arrival_actions(choice.chosen.spot, ctx)
    if actions:
        print("On arrival: " + "; ".join(actions) + ".")
    plan = nav_plan(choice)
    if not plan.get("sendable"):
        print(f"Navigation: not sendable yet — {plan.get('reason')}")
        return 0
    print(f"Navigation plan: approach via "
          f"{choice.chosen.spot.approach_road or 'the spot road'} → spot pin "
          f"({choice.chosen.spot.lat:.5f}, {choice.chosen.spot.lon:.5f}). "
          f"Tesla arrival option today: "
          f"{plan['tesla_arrival_option_today'] or 'none — pin only'}; "
          f"orientation: {plan['orientation'].replace('_', ' ')}.")
    if args.send:
        if not settings.vehicles:
            print("Can't send: no car configured. Run `thpark setup` and "
                  "add your Tesla, or leave --send off to preview.")
            return 2
        from .tesla_client import TeslaClient, TeslaError
        client = TeslaClient(settings)
        try:
            notes = client.send_navigation_plan(settings.vehicles[0].vin, plan)
        except TeslaError as exc:
            print(f"Couldn't send: {exc}")
            return 2
        mode = "Preview (dry-run)" if settings.dry_run else "Sent"
        print(f"{mode}: " + "; ".join(notes) + ".")
    else:
        print("Preview only — add --send to send this to your car "
              "(still a preview while THP_DRY_RUN=1).")
    return 0


def cmd_save_here(args) -> int:
    settings = _settings_or_exit()
    locations = _locations(settings)
    loc = _pick_location(locations, args.location, settings)
    spot = loc.find_spot(args.spot)
    if spot is None:
        print(f"No saved spot matches \"{args.spot}\" at {loc.name}.")
        print("Fix: check `thpark spots`, or add it with `thpark setup`.")
        return 2
    lat, lon = args.lat, args.lon
    if lat is None or lon is None:
        if not settings.vehicles:
            print("No car configured, so I can't read where it is parked.")
            print("Fix: run `thpark setup`, or pass --lat and --lon.")
            return 2
        from .tesla_client import TeslaClient, TeslaError
        try:
            state = TeslaClient(settings).vehicle_state(settings.vehicles[0].vin)
        except TeslaError as exc:
            print(f"Couldn't read the car: {exc}")
            return 2
        lat, lon = state.get("lat"), state.get("lon")
        if lat is None or lon is None:
            print("The car didn't report a location — it may be asleep. "
                  "Wake it from the Tesla app and try again.")
            return 2
    spot.lat, spot.lon = float(lat), float(lon)
    if not spot.approach_lat and not spot.approach_lon:
        spot.approach_lat, spot.approach_lon = float(lat), float(lon)
    spot.needs_pin = False
    save_locations(locations, settings.spots_file)
    print(f"Pin saved for {spot.name} at {loc.name}. "
          "Navigation to this spot is now sendable.")
    return 0


def cmd_arrived(args) -> int:
    settings = _settings_or_exit()
    locations = _locations(settings, demo=args.demo)
    loc = _pick_location(locations, args.location, settings)
    spot = detect_parked_spot(loc, args.lat, args.lon, shift=args.shift)
    if spot is None:
        print("The car isn't inside any saved spot's area (or isn't in Park).")
        print("If it should match, widen the spot or re-save its pin "
              "with `thpark save-here`.")
        return 1
    ctx = ParkingContext(now=datetime.now(), soc_percent=args.soc,
                         target_soc=settings.default_target_soc)
    print(f"Parked in: {spot.name} ({spot.type_label}) at {loc.name}.")
    actions = arrival_actions(spot, ctx)
    if actions:
        print("Arrival settings: " + "; ".join(actions) + ".")
    return 0


def cmd_simulate(args) -> int:
    from .simulator import run_demo, simulate_lines
    for line in simulate_lines():
        print(line)
    print("\nChat demo (real service, fake home, AI backend off):")
    settings = _settings_or_exit()
    for q, a, _log in run_demo(settings):
        print(f"\nYou: {q}\nHome Parking: {a}")
    return 0


def cmd_serve(args) -> int:
    from .server import serve
    from .service import HomeParkingService
    settings = _settings_or_exit()
    locations = _locations(settings, demo=args.demo)
    serve(HomeParkingService(settings, locations=locations))
    return 0


def cmd_auth(args) -> int:
    print("Tesla sign-in uses your own free developer app:")
    print("1. Create an app at developer.tesla.com (Fleet API).")
    print("2. Put its client ID and secret in .env (TESLA_CLIENT_ID / "
          "TESLA_CLIENT_SECRET) — `thpark setup` shows where.")
    print("3. Add the virtual key to your car when Tesla prompts you "
          "(Controls → Locks in the Tesla app).")
    print("Until then, everything works in preview: `thpark simulate`, "
          "`thpark choose --demo`, and the chat endpoints.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="thpark",
        description="Tesla Home Parking — many saved parking spots for "
                    "one location, chosen intelligently each night.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("setup", help="guided setup wizard (start here)")
    p.add_argument("--env", default=".env")
    p.add_argument("--spots", default="~/.thpark/spots.json")
    p.set_defaults(fn=cmd_setup)

    p = sub.add_parser("spots", help="list saved parking spots")
    p.add_argument("--demo", action="store_true")
    p.set_defaults(fn=cmd_spots)

    p = sub.add_parser("choose", help="choose tonight's spot")
    p.add_argument("--location", default="")
    p.add_argument("--demo", action="store_true")
    p.add_argument("--soc", type=float, default=80.0, help="battery percent now")
    p.add_argument("--target", type=float, default=80.0)
    p.add_argument("--need-charge-by", default="", help="HH:MM, 24-hour")
    p.add_argument("--rain", action="store_true")
    p.add_argument("--temp", type=float, default=20.0, help="temperature °C")
    p.add_argument("--guests", action="store_true")
    p.add_argument("--spot", default="", help="explicit spot name (you win)")
    p.add_argument("--occupied", action="append", default=[],
                   help="spot name already taken (repeatable)")
    p.add_argument("--send", action="store_true",
                   help="send navigation to the car (preview while dry-run)")
    p.set_defaults(fn=cmd_choose)

    p = sub.add_parser("save-here", help="save a spot's pin from where the car is parked")
    p.add_argument("--spot", required=True)
    p.add_argument("--location", default="")
    p.add_argument("--lat", type=float, default=None)
    p.add_argument("--lon", type=float, default=None)
    p.set_defaults(fn=cmd_save_here)

    p = sub.add_parser("arrived", help="which saved spot is the car in?")
    p.add_argument("--lat", type=float, required=True)
    p.add_argument("--lon", type=float, required=True)
    p.add_argument("--shift", default="P")
    p.add_argument("--soc", type=float, default=80.0)
    p.add_argument("--location", default="")
    p.add_argument("--demo", action="store_true")
    p.set_defaults(fn=cmd_arrived)

    p = sub.add_parser("simulate", help="corner-lot week + chat demo, no car needed")
    p.set_defaults(fn=cmd_simulate)

    p = sub.add_parser("serve", help="run the OpenAI-compatible endpoints")
    p.add_argument("--demo", action="store_true")
    p.set_defaults(fn=cmd_serve)

    p = sub.add_parser("auth", help="how Tesla sign-in works")
    p.set_defaults(fn=cmd_auth)

    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
