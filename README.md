# Tesla Home Parking — Save Every Parking Spot at Home and Let Your Tesla Choose

▶ **Try the live demo:** https://rtmalikian.github.io/tesla-home-parking/

**Free, open-source Tesla Fleet API app: save many parking spots for one location — garage, driveway, either street at a corner home, garden pad, side gate — and get the right spot chosen each night, with OpenAI-compatible AI endpoints and a deterministic offline fallback. Works with Model 3, Model Y, Model S, Model X and Cybertruck.**

## Why?

Tesla's FSD Arrival Options are a fixed short list: **Home Garage, Driveway, Parking Garage, Parking Lot, Street** (Home Garage arrived with FSD v15.1.1 in December 2026). Real homes have more real choices than that, and the right one changes by night:

- **Corner lots have two streets.** "Street" can't say *which* cross road — but street sweeping, shade, and walking distance differ by road.
- **Garden pads, side-yard pads, back pads, carports and alleys** have no arrival option at all.
- **Back-in vs pull-in matters** when the charge port must reach the cable — Arrival Options don't let you choose.
- **Tonight's conditions should decide:** rain, a low battery with a 6 AM departure, guests coming, the other family Tesla already in the garage, a 34°C afternoon.
- **Each spot has its own settings:** charge limit where the cable reaches, Sentry on the street but off in the garage, no-parking weekdays for sweeping.

Home Parking saves every spot you actually use, with its own map pin, approach road, orientation, charger reach, shade, and rules — then picks tonight's spot and tells you why, with ordered fallbacks if the first is taken.

## How it works

```
Mon 6:30 PM  Street sweeping was on Front Road this morning
             → Garage - back in to charge (preferred, covered, charger)
               Fallbacks: Driveway, Side Road curb, Side gate pad, Garden pad
               Ruled out: Front Road curb — no parking on Mondays (sweeping)

Wed 6:30 PM  38% battery, need 80% by 6:00 AM, garage taken by the other Tesla
             → Driveway - left side (charger reaches here; back-in bonus
               goes to the garage, but it is occupied)

Thu 6:30 PM  Guests coming for dinner
             → Side gate pad (covered, and keeps driveway and front spots
               clear for guests)

Fri 3:00 PM  34°C, garage + driveway + side gate all taken
             → Side Road curb - shady (afternoon shade; approach via Side Road)

Sun 6:30 PM  You said "Front Road curb" but need 90% by 6 AM
             → Front Road curb — honored, with a warning: no charger there
```

**Today, with the real Fleet API:** the chosen spot's approach waypoint (on the correct road) and exact pin are sent as the car's navigation destination (`navigation_gps_request`), and per-spot charge limit / Sentry settings apply on arrival. FSD and Autopark still do the driving — this app never drives your car.

**Tomorrow:** saved-spot arrival with orientation and fallbacks needs one new endpoint. This repo ships the full proposal in [API_PROPOSAL.md](API_PROPOSAL.md) (`arrival_spot_request`, saved-spots sync, parked-spot telemetry), and the app already generates that payload in preview.

Expected API cost: ~$0.05–0.20/month at the default schedule (one navigation plan per trip home plus a few arrival settings; the app never wakes your car just to check where it is parked).

## Quickstart (owners, not developers)

```bash
git clone https://github.com/rtmalikian/tesla-home-parking.git
cd tesla-home-parking
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
PYTHONPATH=src .venv/bin/python -m tesla_home_parking.cli simulate   # corner-lot week, no car needed
PYTHONPATH=src .venv/bin/python -m tesla_home_parking.cli setup      # guided wizard, ~1 minute per spot
PYTHONPATH=src .venv/bin/python -m tesla_home_parking.cli choose     # tonight's spot, previewed
```

No AI needed: the chooser is a transparent rules engine that explains every pick. The optional AI layer only interprets free-form requests like "shady side tonight, I need charge by six."

Setup asks plain questions — spot name in your own words, kind of spot from a numbered list (garage, driveway, street, garden pad, side gate, custom...), which road to approach from, pull-in or back-in, charger reach, shade, sweeping day. Map pins come from the spot's street address, or park there once and run `thpark save-here`. Nothing is sent to your car while dry-run is on (`THP_DRY_RUN=1`, the default).

## Tesla developer setup

Create a free app at [developer.tesla.com](https://developer.tesla.com) (Fleet API), put the client ID and secret in `.env`, and add the virtual key to your car when Tesla prompts you (Tesla app → Controls → Locks). Scopes needed: vehicle information, vehicle location, vehicle commands. `thpark auth` prints the steps.

## AI endpoints

This app exposes its own OpenAI-compatible server (any OpenAI client works — ChatGPT-style apps, Open WebUI, your own scripts):

```bash
PYTHONPATH=src .venv/bin/python -m tesla_home_parking.cli serve --demo
curl http://127.0.0.1:8661/v1/models
curl http://127.0.0.1:8661/v1/chat/completions -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"Guests are coming, where do I park?"}]}'
curl http://127.0.0.1:8661/v1/embeddings -H "Content-Type: application/json" \
  -d '{"input":"shady spot with a charger"}'
```

`POST /v1/chat/completions` (streaming not supported), `GET /v1/models`, `POST /v1/embeddings`. LLM-emitted commands are validated against an allowlist **and** against your real saved spots — the AI can never invent a parking place for your car. Vehicle and location data go only to the backend you configure (`THP_AI_BASE_URL`, default local Ollama), nowhere else.

## `.env` reference

| Variable | What it is |
|---|---|
| `THP_VEHICLES` | `name=VIN` pairs (VIN: Tesla app → Controls → Software) |
| `THP_SPOTS_FILE` | Where the wizard saves your spots (default `~/.thpark/spots.json`) |
| `THP_DEFAULT_LOCATION` | Location used when you don't name one (`Home`) |
| `THP_TARGET_SOC` | Usual charge target, percent |
| `THP_SERVER_PORT` / `THP_SERVER_API_KEY` | AI endpoint port / optional bearer key |
| `THP_AI_BASE_URL` / `THP_AI_MODEL` / `THP_AI_MODE` | Pluggable LLM backend (`auto`/`always`/`never`) |
| `THP_DRY_RUN` | `1` = preview navigation instead of sending (default) |

## FAQ

**Can my Tesla park in my garage automatically?** With FSD v15.1.1+, Home Garage is an Arrival Option. Home Parking adds what Tesla's list can't express: which garage spot and orientation (back in to charge), plus every other spot at your home.

**I live on a corner. Can FSD choose between my two streets?** Not by name — Tesla has one "Street" option. Home Parking saves each curb as its own spot with its own approach road, sweeping day, and shade, and sends the pin on the correct road.

**Can Tesla back into my driveway or garage to charge?** Arrival Options don't offer pull-in/back-in choice today. Home Parking records orientation per spot, sends the pin today, and proposes the orientation field in [API_PROPOSAL.md](API_PROPOSAL.md).

**Does this drive my car?** No. It chooses the spot, sends the navigation destination, and applies parked settings (charge limit, Sentry). FSD (Supervised) and Autopark do all driving, and you can override any choice by just saying the spot you want.

**What if my favorite spot is taken?** Every choice comes with ordered fallbacks, and occupancy (the other family Tesla, a guest, a blocked driveway) is a first-class input: `thpark choose --occupied "Garage - back in to charge"`, or say "block the driveway today."

**Is my home location shared anywhere?** No. Spots live in a local file. The optional LLM backend receives only a spot brief (names, roads, charger/shade facts — never exact coordinates in prompts) and only the backend *you* configure.

## License

MIT — Raphael Malikian. Not affiliated with Tesla, Inc. Tesla, Model 3/Y/S/X, Cybertruck and FSD are trademarks of Tesla, Inc.
