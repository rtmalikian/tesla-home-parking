"""Core multi-spot parking logic. Pure and unit-testable: no network,
``now`` is injected, and every decision carries plain-English reasons.

The problem this solves
-----------------------
Tesla's FSD Arrival Options are a fixed, short list per destination
(Home Garage, Driveway, Parking Garage, Parking Lot, Street). A real
home often has more real choices than that, and the right choice
changes by night:

* a corner lot has TWO streets, and they are not interchangeable
  (street sweeping on one, shade on the other, a shorter walk on one);
* the garage may need a back-in so the charge port reaches the cable,
  while the driveway is pull-in only;
* a garden pad, side-yard pad, carport or back pad has no Tesla
  arrival option at all today;
* guests, rain, a low battery with an early departure, or the other
  family Tesla already in the garage should change the answer.

Model
-----
A *Location* (Home, Cabin, Office, a relative's house) owns many
*ParkingSpots*. Each spot has its own pin, approach road and approach
waypoint (so the car arrives from the correct cross road), final
orientation (pull in / back in / either), charger reach, cover and
shade, no-parking weekdays (street sweeping, trash day), and per-spot
arrival settings (charge limit, Sentry). ``choose_spot`` applies hard
filters first, then a transparent weighted score, and returns the
chosen spot, an ordered fallback list, and the reasons — so the owner
can always see *why*.

Today vs. future API
--------------------
Today the Fleet API can send a navigation destination (including GPS
coordinates), so the chosen spot's pin plus its approach waypoint can
be sent to the car and FSD/Autopark does the driving. What Tesla does
not expose yet — a saved-spot arrival request with orientation and
fallbacks — is specified in API_PROPOSAL.md. This module models both:
``nav_plan`` is what can be sent today; ``future_arrival_request`` is
the proposed payload. This app never drives the car itself.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, time
from pathlib import Path

# ---------------------------------------------------------------------------
# Spot types: Tesla's five arrival options, plus the real-world rest.
# ---------------------------------------------------------------------------

TESLA_ARRIVAL_OPTIONS = {
    "home_garage": "Home Garage",
    "driveway": "Driveway",
    "parking_garage": "Parking Garage",
    "parking_lot": "Parking Lot",
    "street": "Street",
}

# spot_type -> (owner-facing label, Tesla arrival option or None)
SPOT_TYPES: dict[str, tuple[str, str | None]] = {
    "home_garage": ("Home garage", "Home Garage"),
    "driveway": ("Driveway", "Driveway"),
    "street": ("Street / curb (name the road)", "Street"),
    "carport": ("Carport", None),
    "garden_pad": ("Garden pad", None),
    "side_yard": ("Side-yard pad / side gate", None),
    "back_pad": ("Back pad / rear parking", None),
    "alley": ("Alley", "Street"),
    "parking_lot": ("Parking lot space", "Parking Lot"),
    "parking_garage": ("Parking garage space", "Parking Garage"),
    "field": ("Field / gravel area", None),
    "custom": ("Custom spot (your own name)", None),
}

ORIENTATIONS = ("pull_in", "back_in", "either")
SHADES = ("none", "morning", "afternoon", "full")
SOFT_SURFACES = ("grass", "dirt", "gravel")

WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
                 "Saturday", "Sunday"]


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "spot"


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class ParkingSpot:
    name: str
    spot_type: str = "custom"
    lat: float = 0.0
    lon: float = 0.0
    # Where the car should approach FROM (a point on the correct road),
    # so a corner lot's two streets stay distinct.
    approach_lat: float = 0.0
    approach_lon: float = 0.0
    approach_road: str = ""
    heading_deg: float | None = None      # final parked heading, if known
    orientation: str = "either"           # pull_in | back_in | either
    radius_m: float = 18.0                # arrival-detection radius
    covered: bool = False
    shade: str = "none"                   # none|morning|afternoon|full
    surface: str = "paved"                # paved|grass|dirt|gravel|...
    charger: bool = False                 # charge cable reaches this spot
    charger_side: str = ""                # e.g. "driver rear"
    charge_limit: int | None = None       # per-spot limit, if charger
    sentry: bool | None = None            # per-spot Sentry preference
    gate: bool = False                    # gate/HomeLink involved
    reserve_for_guests: bool = False      # leave free when guests are coming
    no_parking_weekdays: list[int] = field(default_factory=list)  # 0=Mon
    no_parking_note: str = ""             # "street sweeping 8-10am"
    priority: int = 50                    # owner base preference, lower wins
    custom_label: str = ""
    notes: str = ""
    address: str = ""                     # owner-typed pin address, if any
    needs_pin: bool = False               # True until a real pin is saved

    @property
    def id(self) -> str:
        return slugify(self.name)

    @property
    def type_label(self) -> str:
        if self.spot_type == "custom" and self.custom_label:
            return self.custom_label
        return SPOT_TYPES.get(self.spot_type, ("Custom spot", None))[0]

    @property
    def tesla_arrival_option(self) -> str | None:
        return SPOT_TYPES.get(self.spot_type, ("", None))[1]

    def validate(self) -> list[str]:
        errors = []
        if not self.name.strip():
            errors.append("a parking spot needs a name")
        if self.spot_type not in SPOT_TYPES:
            errors.append(f"unknown spot type {self.spot_type!r}")
        if self.orientation not in ORIENTATIONS:
            errors.append(f"orientation must be one of {ORIENTATIONS}")
        if self.shade not in SHADES:
            errors.append(f"shade must be one of {SHADES}")
        if not (3 <= self.radius_m <= 100):
            errors.append("radius_m must be between 3 and 100")
        if self.charge_limit is not None and not (50 <= self.charge_limit <= 100):
            errors.append("charge_limit must be between 50 and 100")
        for d in self.no_parking_weekdays:
            if not (0 <= int(d) <= 6):
                errors.append("no_parking_weekdays must be 0 (Mon) to 6 (Sun)")
        if not self.needs_pin and (self.lat == 0.0 and self.lon == 0.0):
            errors.append("spot has no map pin yet — park there once and "
                          "run `thpark save-here`, or add a pin address")
        return errors


@dataclass
class ParkingLocation:
    name: str
    address: str = ""
    lat: float = 0.0
    lon: float = 0.0
    spots: list[ParkingSpot] = field(default_factory=list)

    @property
    def id(self) -> str:
        return slugify(self.name)

    def find_spot(self, query: str) -> ParkingSpot | None:
        q = query.strip().lower()
        if not q:
            return None
        for s in self.spots:
            if s.id == slugify(query) or s.name.lower() == q:
                return s
        for s in self.spots:  # phrase match in name or road
            if q in s.name.lower() or (s.approach_road
                                       and q in s.approach_road.lower()):
                return s
        words = [w for w in re.split(r"[^a-z0-9]+", q) if w]
        for s in self.spots:  # all words together in ONE field
            if words and (all(w in s.name.lower() for w in words)
                          or all(w in s.approach_road.lower() for w in words)):
                return s
        # Sentence form ("park on the shady side road"): score token
        # overlap, name tokens counting double so the shady curb beats
        # other spots that merely share its approach road.
        stop = {"park", "the", "on", "in", "at", "to", "a", "my", "please",
                "tonight", "put", "use", "choose"}
        qtokens = {w for w in words if w not in stop}
        best: tuple[int, ParkingSpot] | None = None
        for s in self.spots:
            name_tokens = {w for w in re.split(r"[^a-z0-9]+", s.name.lower())
                           if w and w not in stop}
            road_tokens = {w for w in re.split(r"[^a-z0-9]+",
                                               s.approach_road.lower()) if w}
            score = 2 * len(name_tokens & qtokens) + len(road_tokens & qtokens)
            if score >= 2 and (best is None or score > best[0]):
                best = (score, s)
        return best[1] if best else None


@dataclass
class ParkingContext:
    """Everything about *tonight* that can change the right answer."""
    now: datetime
    soc_percent: float = 80.0
    target_soc: float = 80.0
    need_charge_by: datetime | None = None
    raining: bool = False
    temp_c: float = 20.0
    guests_coming: bool = False
    explicit_spot: str = ""               # owner said "park in the garage"
    occupied_spot_ids: set[str] = field(default_factory=set)
    blocked_today_spot_ids: set[str] = field(default_factory=set)
    departure_next: datetime | None = None

    @property
    def needs_charge(self) -> bool:
        if self.soc_percent >= self.target_soc - 2:
            return False
        if self.need_charge_by is None:
            return self.soc_percent < 50
        hours = (self.need_charge_by - self.now).total_seconds() / 3600
        return 0 <= hours <= 14


@dataclass
class SpotDecision:
    spot: ParkingSpot
    score: float
    reasons: list[str] = field(default_factory=list)


@dataclass
class ExcludedSpot:
    spot: ParkingSpot
    reason: str


@dataclass
class ParkingChoice:
    location: ParkingLocation
    chosen: SpotDecision | None
    ranked: list[SpotDecision] = field(default_factory=list)
    excluded: list[ExcludedSpot] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def fallbacks(self) -> list[ParkingSpot]:
        return [d.spot for d in self.ranked[1:]]

    def summary(self) -> str:
        if self.chosen is None:
            lines = [f"No usable parking spot at {self.location.name} right now."]
            for e in self.excluded:
                lines.append(f"  - {e.spot.name}: {e.reason}")
            return "\n".join(lines)
        s = self.chosen.spot
        lines = [f"Park at {self.location.name}: {s.name} "
                 f"({s.type_label.lower()}"
                 + (f", {s.approach_road}" if s.approach_road else "") + ")."]
        for r in self.chosen.reasons:
            lines.append(f"  - {r}")
        for w in self.warnings:
            lines.append(f"  ! {w}")
        if self.fallbacks:
            lines.append("Fallbacks in order: "
                         + ", ".join(f.name for f in self.fallbacks) + ".")
        for e in self.excluded:
            lines.append(f"Ruled out: {e.spot.name} — {e.reason}.")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# The chooser brain
# ---------------------------------------------------------------------------

def _hard_filter(spot: ParkingSpot, ctx: ParkingContext) -> str | None:
    if spot.id in ctx.occupied_spot_ids:
        return "another car is already parked there"
    if spot.id in ctx.blocked_today_spot_ids:
        return "you marked it blocked today"
    if ctx.now.weekday() in [int(d) for d in spot.no_parking_weekdays]:
        note = f" ({spot.no_parking_note})" if spot.no_parking_note else ""
        return f"no parking on {WEEKDAY_NAMES[ctx.now.weekday()]}s{note}"
    if ctx.guests_coming and spot.reserve_for_guests:
        return "kept free for your guests"
    if ctx.raining and spot.surface in SOFT_SURFACES:
        return f"{spot.surface} surface in the rain — mud risk"
    return None


def _score(spot: ParkingSpot, ctx: ParkingContext,
           history: dict[str, int] | None = None) -> SpotDecision:
    score = float(spot.priority)
    reasons: list[str] = []

    if spot.priority <= 20:
        reasons.append("one of your preferred spots")
    if ctx.needs_charge:
        if spot.charger:
            score -= 60
            reasons.append(f"charger reaches here and you need "
                           f"{ctx.target_soc:.0f}%"
                           + (f" by {ctx.need_charge_by:%I:%M %p}"
                              if ctx.need_charge_by else ""))
            if spot.orientation == "back_in":
                score -= 10
                reasons.append("back-in puts the charge port by the cable")
        else:
            score += 80
            reasons.append("no charger here, but you need charge — "
                           "only if nothing better is free")
    if ctx.raining:
        if spot.covered:
            score -= 35
            reasons.append("covered, and it is raining")
        elif spot.spot_type in ("street", "alley"):
            score += 10
            reasons.append("open street spot in the rain")
    if ctx.temp_c >= 30:
        afternoon = ctx.now.hour >= 12
        if spot.shade == "full" or (spot.shade == "afternoon" and afternoon) \
                or (spot.shade == "morning" and not afternoon):
            score -= 25
            reasons.append(f"shade here on a {ctx.temp_c:.0f}°C day")
        elif spot.covered:
            score -= 15
            reasons.append("covered on a hot day")
    if ctx.guests_coming and spot.spot_type in ("garden_pad", "side_yard",
                                                "back_pad", "field"):
        score -= 20
        reasons.append("keeps the driveway and front spots clear for guests")
    if ctx.now.hour >= 22 or ctx.now.hour < 5:
        if spot.spot_type in ("home_garage", "driveway", "carport"):
            score -= 10
            reasons.append("close to the door late at night")
        if spot.sentry:
            score -= 5
            reasons.append("Sentry stays on here")
    if spot.gate:
        score += 5
        reasons.append("gate involved — a little slower to get in")
    if history:
        # Learned preference: past choices in similar conditions, capped
        # so learning can nudge but never override a hard need.
        n = history.get(spot.id, 0)
        if n:
            bonus = min(15, n * 3)
            score -= bonus
            reasons.append(f"you have picked this spot {n} time(s) "
                           "in conditions like these")
    return SpotDecision(spot=spot, score=score, reasons=reasons)


def choose_spot(location: ParkingLocation, ctx: ParkingContext,
                history: dict[str, int] | None = None) -> ParkingChoice:
    """Pick tonight's spot. Explicit owner choice wins (with warnings);
    otherwise hard filters, then the transparent score above."""
    choice = ParkingChoice(location=location, chosen=None)
    if not location.spots:
        choice.warnings.append(
            f"{location.name} has no saved parking spots yet — run "
            "`thpark setup` and add the places you actually park.")
        return choice

    explicit = location.find_spot(ctx.explicit_spot) if ctx.explicit_spot else None
    decisions: list[SpotDecision] = []
    for spot in location.spots:
        blocked = _hard_filter(spot, ctx)
        if blocked:
            if explicit is not None and spot.id == explicit.id:
                choice.warnings.append(
                    f"You asked for {spot.name}, but: {blocked}. "
                    "Honoring your choice — double-check before you park.")
            else:
                choice.excluded.append(ExcludedSpot(spot=spot, reason=blocked))
                continue
        decisions.append(_score(spot, ctx, history))

    decisions.sort(key=lambda d: d.score)
    if explicit is not None:
        for d in decisions:
            if d.spot.id == explicit.id:
                d.reasons.insert(0, "you asked for this spot")
                d.score -= 1000
        decisions.sort(key=lambda d: d.score)
        if ctx.needs_charge and not explicit.charger:
            choice.warnings.append(
                f"{explicit.name} has no charger, but you need "
                f"{ctx.target_soc:.0f}%"
                + (f" by {ctx.need_charge_by:%I:%M %p}" if ctx.need_charge_by else "")
                + " — plug in elsewhere or lower the target.")
    choice.ranked = decisions
    choice.chosen = decisions[0] if decisions else None
    return choice


# ---------------------------------------------------------------------------
# Sending the choice to the car (today) and the proposed future payload
# ---------------------------------------------------------------------------

def nav_plan(choice: ParkingChoice) -> dict:
    """What can be sent today via the Fleet API: the approach waypoint
    on the correct road first, then the spot's exact pin as the
    navigation destination. FSD/Autopark still does the driving."""
    if choice.chosen is None:
        return {"sendable": False, "reason": "no usable spot"}
    s = choice.chosen.spot
    if s.needs_pin or (s.lat == 0.0 and s.lon == 0.0):
        return {"sendable": False,
                "reason": f"{s.name} has no map pin yet — park there once "
                          "and run `thpark save-here`"}
    steps = []
    if s.approach_lat or s.approach_lon:
        steps.append({"kind": "approach_waypoint",
                      "lat": s.approach_lat, "lon": s.approach_lon,
                      "road": s.approach_road,
                      "fleet_api": "navigation_gps_request (prepend stop)"})
    steps.append({"kind": "spot_pin", "lat": s.lat, "lon": s.lon,
                  "fleet_api": "navigation_gps_request"})
    return {
        "sendable": True,
        "spot_id": s.id,
        "spot_name": s.name,
        "tesla_arrival_option_today": s.tesla_arrival_option,
        "orientation": s.orientation,
        "steps": steps,
        "note": ("Set the car's Arrival Option to "
                 f"{s.tesla_arrival_option or 'the closest match'}; the pin "
                 "does the precise work. Orientation and exact-space "
                 "choice need the proposed API (API_PROPOSAL.md)."),
    }


def future_arrival_request(choice: ParkingChoice) -> dict:
    """The proposed Fleet API payload (API_PROPOSAL.md): a saved-spot
    arrival with orientation, approach, and ordered fallbacks."""
    if choice.chosen is None:
        return {}
    s = choice.chosen.spot
    return {
        "command": "arrival_spot_request",
        "location": choice.location.name,
        "spot": {
            "spot_id": s.id,
            "name": s.name,
            "type": s.spot_type,
            "custom_label": s.custom_label or None,
            "lat": s.lat, "lon": s.lon,
            "heading_deg": s.heading_deg,
            "orientation": s.orientation,
            "approach": {"lat": s.approach_lat, "lon": s.approach_lon,
                         "road": s.approach_road},
            "radius_m": s.radius_m,
        },
        "fallback_spot_ids": [f.id for f in choice.fallbacks],
        "tesla_arrival_option": s.tesla_arrival_option,
    }


def arrival_actions(spot: ParkingSpot, ctx: ParkingContext) -> list[str]:
    """Per-spot settings to apply once the car is parked there."""
    actions = []
    if spot.charger and spot.charge_limit:
        actions.append(f"set charge limit to {spot.charge_limit}% "
                       f"({spot.name} rate)")
    if spot.charger and ctx.needs_charge:
        actions.append("start charging now — early departure needs it")
    if spot.sentry is True:
        actions.append("Sentry Mode on")
    elif spot.sentry is False:
        actions.append("Sentry Mode off (trusted spot — saves battery)")
    if spot.spot_type in ("street", "alley"):
        actions.append("lock reminder: street spot, check mirrors folded")
    if ctx.raining:
        actions.append("close windows fully (rain)")
    if ctx.departure_next:
        actions.append(f"schedule preconditioning for "
                       f"{ctx.departure_next:%I:%M %p} departure")
    if spot.gate:
        actions.append("gate spot: confirm the gate closed behind the car")
    return actions


def detect_parked_spot(location: ParkingLocation, lat: float, lon: float,
                       shift: str = "P") -> ParkingSpot | None:
    """Which saved spot is the car in? Nearest spot whose radius
    contains the car, and only once it is actually in Park."""
    if shift.upper() != "P":
        return None
    best: tuple[float, ParkingSpot] | None = None
    for s in location.spots:
        if s.needs_pin or (s.lat == 0.0 and s.lon == 0.0):
            continue
        d = haversine_m(lat, lon, s.lat, s.lon)
        if d <= s.radius_m and (best is None or d < best[0]):
            best = (d, s)
    return best[1] if best else None


# ---------------------------------------------------------------------------
# Command allowlist (LLM-emitted commands are validated against this)
# ---------------------------------------------------------------------------

ALLOWED_COMMANDS = {
    "choose_spot", "send_navigation_to_spot", "block_spot_today",
    "unblock_spot_today", "list_spots",
}


def validate_command(command: str, location: ParkingLocation | None = None,
                     spot_query: str = "") -> str | None:
    if command not in ALLOWED_COMMANDS:
        return (f"I can't run \"{command}\" — parking choices are limited to "
                f"{sorted(ALLOWED_COMMANDS)} so nothing unexpected reaches "
                "your car.")
    if command in ("choose_spot", "send_navigation_to_spot",
                   "block_spot_today", "unblock_spot_today") and spot_query:
        if location is None or location.find_spot(spot_query) is None:
            return (f"I don't have a saved spot matching \"{spot_query}\" — "
                    "add it with `thpark setup` first. I won't guess a "
                    "parking place for your car.")
    return None


# ---------------------------------------------------------------------------
# Storage: locations + spots in one JSON file the wizard writes for you
# ---------------------------------------------------------------------------

def location_to_dict(loc: ParkingLocation) -> dict:
    return asdict(loc)


def location_from_dict(data: dict) -> ParkingLocation:
    spots = [ParkingSpot(**{k: v for k, v in s.items()
                            if k in ParkingSpot.__dataclass_fields__})
             for s in data.get("spots", [])]
    return ParkingLocation(name=data.get("name", "Home"),
                           address=data.get("address", ""),
                           lat=float(data.get("lat", 0.0)),
                           lon=float(data.get("lon", 0.0)), spots=spots)


def save_locations(locations: list[ParkingLocation], path: str | Path) -> Path:
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps([location_to_dict(l) for l in locations],
                            indent=2))
    return p


def load_locations(path: str | Path) -> list[ParkingLocation]:
    p = Path(path).expanduser()
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text())
    except json.JSONDecodeError:
        return []
    return [location_from_dict(d) for d in data if isinstance(d, dict)]


def demo_home() -> ParkingLocation:
    """A corner-lot home with six real spots — the running example.
    Coordinates are illustrative (a generic corner), not anyone's home."""
    base_lat, base_lon = 34.5794, -118.1165
    return ParkingLocation(
        name="Home", address="Corner of Front Road and Side Road",
        lat=base_lat, lon=base_lon,
        spots=[
            ParkingSpot(name="Garage - back in to charge", spot_type="home_garage",
                        lat=base_lat + 0.00012, lon=base_lon - 0.00010,
                        approach_lat=base_lat - 0.00040, approach_lon=base_lon - 0.00010,
                        approach_road="Front Road", orientation="back_in",
                        covered=True, shade="full", charger=True,
                        charger_side="driver rear", charge_limit=80,
                        sentry=False, priority=10),
            ParkingSpot(name="Driveway - left side", spot_type="driveway",
                        lat=base_lat + 0.00005, lon=base_lon - 0.00008,
                        approach_lat=base_lat - 0.00040, approach_lon=base_lon - 0.00008,
                        approach_road="Front Road", orientation="pull_in",
                        charger=True, charger_side="driver rear",
                        charge_limit=80, sentry=False,
                        reserve_for_guests=True, priority=20),
            ParkingSpot(name="Front Road curb", spot_type="street",
                        lat=base_lat - 0.00022, lon=base_lon + 0.00005,
                        approach_lat=base_lat - 0.00040, approach_lon=base_lon + 0.00005,
                        approach_road="Front Road", orientation="either",
                        sentry=True, no_parking_weekdays=[0],
                        no_parking_note="street sweeping Mon 8-10am",
                        priority=40),
            ParkingSpot(name="Side Road curb - shady", spot_type="street",
                        lat=base_lat + 0.00010, lon=base_lon + 0.00028,
                        approach_lat=base_lat + 0.00010, approach_lon=base_lon + 0.00055,
                        approach_road="Side Road", orientation="either",
                        shade="afternoon", sentry=True,
                        no_parking_weekdays=[1],
                        no_parking_note="street sweeping Tue 8-10am",
                        priority=35),
            ParkingSpot(name="Garden pad", spot_type="garden_pad",
                        lat=base_lat + 0.00020, lon=base_lon + 0.00012,
                        approach_lat=base_lat + 0.00010, approach_lon=base_lon + 0.00055,
                        approach_road="Side Road", orientation="pull_in",
                        surface="gravel", shade="morning", sentry=True,
                        gate=True, priority=45),
            ParkingSpot(name="Side gate pad", spot_type="side_yard",
                        lat=base_lat + 0.00016, lon=base_lon - 0.00022,
                        approach_lat=base_lat - 0.00040, approach_lon=base_lon - 0.00022,
                        approach_road="Front Road", orientation="back_in",
                        covered=True, shade="full", sentry=True,
                        gate=True, priority=30),
        ])
