"""Corner-lot week simulator. No API calls, no real cars.

One home on a corner, six saved spots, seven different evenings. The
core invariants the tests assert:

* a no-parking weekday (street sweeping) is never chosen;
* a soft-surface spot is never chosen in the rain;
* when charge is needed by morning, a charger spot wins;
* guests keep the driveway free;
* an explicit owner choice wins, with a warning if it fights a need;
* every night ends with an ordered fallback list.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .parking import (ParkingChoice, ParkingContext, choose_spot, demo_home,
                      nav_plan)


@dataclass
class Night:
    label: str
    ctx: ParkingContext
    expect_spot_id: str


def demo_week() -> list[Night]:
    # Monday 2026-12-21 .. Sunday 2026-12-27, evenings at 18:30.
    mon = datetime(2026, 12, 21, 18, 30)
    nights = []
    nights.append(Night(
        "Monday — street sweeping on Front Road this morning; ordinary evening",
        ParkingContext(now=mon, soc_percent=74), "garage-back-in-to-charge"))
    nights.append(Night(
        "Tuesday — rain all evening",
        ParkingContext(now=mon + timedelta(days=1), soc_percent=70,
                       raining=True), "garage-back-in-to-charge"))
    nights.append(Night(
        "Wednesday — 38% battery, need 80% by 6:00 AM, garage taken by the other Tesla",
        ParkingContext(now=mon + timedelta(days=2), soc_percent=38,
                       target_soc=80,
                       need_charge_by=mon + timedelta(days=3, hours=-12, minutes=-30),
                       occupied_spot_ids={"garage-back-in-to-charge"}),
        "driveway-left-side"))
    nights.append(Night(
        "Thursday — guests coming for dinner; keep the front clear",
        ParkingContext(now=mon + timedelta(days=3), soc_percent=76,
                       guests_coming=True,
                       occupied_spot_ids={"garage-back-in-to-charge"}),
        "side-gate-pad"))
    nights.append(Night(
        "Friday — 34°C afternoon arrival; shade matters, battery fine",
        ParkingContext(now=(mon + timedelta(days=4)).replace(hour=15),
                       soc_percent=78, temp_c=34,
                       occupied_spot_ids={"garage-back-in-to-charge",
                                          "driveway-left-side",
                                          "side-gate-pad"}),
        "side-road-curb-shady"))
    nights.append(Night(
        "Saturday — owner says: park on the garden pad (overflow day)",
        ParkingContext(now=mon + timedelta(days=5), soc_percent=72,
                       explicit_spot="Garden pad"), "garden-pad"))
    nights.append(Night(
        "Sunday — owner asks for Front Road curb but needs 90% by 6 AM (warning expected)",
        ParkingContext(now=mon + timedelta(days=6), soc_percent=45,
                       target_soc=90,
                       need_charge_by=mon + timedelta(days=7, hours=-12, minutes=-30),
                       explicit_spot="Front Road curb"),
        "front-road-curb"))
    return nights


def simulate_week() -> list[tuple[str, ParkingChoice]]:
    home = demo_home()
    return [(n.label, choose_spot(home, n.ctx)) for n in demo_week()]


def simulate_lines() -> list[str]:
    lines = ["Corner-lot home — six saved spots, seven evenings.",
             "Tesla today offers five fixed arrival choices; this home "
             "needs all six of these, on different nights.", ""]
    for label, choice in simulate_week():
        lines.append(label)
        lines.append("  " + choice.summary().replace("\n", "\n  "))
        plan = nav_plan(choice)
        if plan.get("sendable"):
            roads = [s.get("road") for s in plan["steps"]
                     if s["kind"] == "approach_waypoint"]
            lines.append(f"  Navigation: approach via {roads[0] if roads else '—'}"
                         f" → spot pin. Tesla arrival option today: "
                         f"{plan['tesla_arrival_option_today'] or 'none (pin only)'}; "
                         f"orientation: {plan['orientation'].replace('_', ' ')}.")
        lines.append("")
    lines.append("Estimated API cost: $0.00 — the simulator makes no Fleet "
                 "API calls. Live use sends one navigation plan per trip "
                 "home plus a few arrival settings (~$0.05-0.20/month).")
    return lines


DEMO_QUESTIONS = [
    "Where should I park tonight?",
    "Guests are coming, where do I park?",
    "I need 80% by 6am",
    "Park on the shady side road",
    "List my parking spots",
    "Block the driveway today",
    "Where should I park tonight?",
]


def run_demo(settings) -> list[tuple[str, str, list]]:
    """Run the demo Q&A through the real service against the demo home.
    Returns (question, answer, command_log) triples. LLM disabled."""
    from .service import HomeParkingService

    home = demo_home()
    monday = datetime(2026, 12, 21, 18, 30)
    service = HomeParkingService(
        settings, locations=[home],
        context_provider=lambda: ParkingContext(
            now=monday, soc_percent=74,
            target_soc=settings.default_target_soc),
        llm_factory=lambda: None)
    results = []
    for q in DEMO_QUESTIONS:
        body = {"model": settings.model_id,
                "messages": [{"role": "user", "content": q}]}
        resp = service.chat_completions(body)
        results.append((q, resp["choices"][0]["message"]["content"],
                        list(service.command_log)))
    return results
