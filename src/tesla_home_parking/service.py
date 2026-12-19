"""Transport-independent Home Parking service: OpenAI-shaped requests
in, OpenAI-shaped responses out. The HTTP server (server.py) is a thin
wrapper; tests drive this class directly.

The deterministic chooser in parking.py does the real work with no LLM.
The LLM only interprets free-form requests ("shady side tonight, I
need charge by six") and its commands are allowlist-validated AND
checked against your actual saved spots before anything happens.
Sending navigation to the car is previewed in dry-run (the default);
this app never drives the car — FSD/Autopark does.
"""
from __future__ import annotations

import itertools
import re
import time
from datetime import datetime, timedelta

from .embeddings import embed_text
from .llm import LlmBackend, extract_command
from .parking import (ParkingChoice, ParkingContext, ParkingLocation,
                      arrival_actions, choose_spot, nav_plan,
                      validate_command)

CAPABILITY_BLURB = (
    "I choose where your Tesla should park at a saved location — garage, "
    "driveway, either street at a corner home, garden pad, side gate, "
    "or any spot you save — and explain why. Try: \"where should I park "
    "tonight?\", \"park on the shady side road\", \"guests are coming, "
    "where do I park?\", \"I need 80% by 6am\", \"list my parking spots\", "
    "or \"block the driveway today\"."
)


class HomeParkingService:
    def __init__(self, settings, locations: list[ParkingLocation] | None = None,
                 context_provider=None, llm_factory=None, command_log=None,
                 history: dict[str, int] | None = None):
        self.settings = settings
        self.locations = locations if locations is not None else []
        # context_provider() -> ParkingContext for "tonight"
        self.context_provider = context_provider or (
            lambda: ParkingContext(now=datetime.now(),
                                   target_soc=settings.default_target_soc))
        self.llm_factory = llm_factory
        self.command_log = command_log if command_log is not None else []
        self.history = history or {}
        self.blocked_today: set[str] = set()
        self.last_choice: ParkingChoice | None = None
        self._ids = itertools.count(1)

    # -- plumbing ------------------------------------------------------
    def _location(self, text: str = "") -> ParkingLocation | None:
        low = text.lower()
        for loc in self.locations:
            if loc.name.lower() in low:
                return loc
        for loc in self.locations:
            if loc.name == self.settings.default_location:
                return loc
        return self.locations[0] if self.locations else None

    def _llm(self):
        if self.llm_factory is not None:
            return self.llm_factory()
        if self.settings.ai_mode == "never":
            return None
        if not self.settings.ai_base_url:
            return None
        return LlmBackend(self.settings.ai_base_url, self.settings.ai_api_key,
                          self.settings.ai_model, self.settings.ai_timeout_seconds)

    def _next_id(self, prefix: str) -> str:
        return f"{prefix}-{int(time.time())}-{next(self._ids)}"

    def _brief(self) -> str:
        parts = []
        for loc in self.locations:
            spot_bits = []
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
                    bits.append("no parking " + ",".join(
                        str(d) for d in s.no_parking_weekdays))
                spot_bits.append(f"{s.name} ({', '.join(bits)})")
            parts.append(f"{loc.name}: " + "; ".join(spot_bits))
        if self.last_choice and self.last_choice.chosen:
            parts.append("Last choice: " + self.last_choice.summary())
        return "\n".join(parts) or "No parking locations saved yet."

    # -- context from words ---------------------------------------------
    def _context_from_text(self, text: str, loc: ParkingLocation) -> ParkingContext:
        ctx = self.context_provider()
        low = text.lower()
        ctx.blocked_today_spot_ids = set(self.blocked_today)
        if any(k in low for k in ("rain", "raining", "wet", "storm")):
            ctx.raining = True
        if any(k in low for k in ("guest", "visitors", "company coming",
                                  "people coming over")):
            ctx.guests_coming = True
        if any(k in low for k in ("hot", "heat", "shade", "shady", "sunny")):
            ctx.temp_c = max(ctx.temp_c, 33.0)
        m = re.search(r"(\d{1,3})\s*%\s*by\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", low)
        if m:
            ctx.target_soc = float(m.group(1))
            hour = int(m.group(2)) % 12
            if (m.group(4) or "am") == "pm":
                hour += 12
            when = ctx.now.replace(hour=hour, minute=int(m.group(3) or 0),
                                   second=0, microsecond=0)
            if when <= ctx.now:
                when += timedelta(days=1)
            ctx.need_charge_by = when
        elif any(k in low for k in ("need charge", "charge tonight",
                                    "low battery", "plug in")):
            ctx.soc_percent = min(ctx.soc_percent, 42.0)
            ctx.need_charge_by = ctx.now + timedelta(hours=10)
        # An explicit spot named in the sentence wins.
        spot = loc.find_spot(text)
        if spot is not None and any(k in low for k in
                                    ("park", "put", "use", "choose", "tonight")):
            ctx.explicit_spot = spot.name
        return ctx

    def _choose(self, text: str) -> ParkingChoice | None:
        loc = self._location(text)
        if loc is None:
            return None
        ctx = self._context_from_text(text, loc)
        choice = choose_spot(loc, ctx, history=self.history)
        self.last_choice = choice
        return choice

    def _describe_choice(self, choice: ParkingChoice, send: bool = False) -> str:
        text = choice.summary()
        if choice.chosen is None:
            return text
        ctx = self.context_provider()
        actions = arrival_actions(choice.chosen.spot, ctx)
        if actions:
            text += "\nOn arrival: " + "; ".join(actions) + "."
        plan = nav_plan(choice)
        if send:
            if not plan.get("sendable"):
                text += f"\nCan't send yet: {plan.get('reason')}"
            elif self.settings.dry_run:
                self.command_log.append(
                    ("send_navigation_to_spot", choice.chosen.spot.name))
                text += ("\nPreview (dry-run): would send the approach "
                         "waypoint and spot pin to your car's navigation. "
                         "FSD/Autopark does the driving; set "
                         "THP_DRY_RUN=0 to send for real.")
            else:
                self.command_log.append(
                    ("send_navigation_to_spot", choice.chosen.spot.name))
                text += ("\nNavigation sent: approach waypoint, then the "
                         "spot pin. FSD/Autopark does the driving.")
        return text

    # -- rules ----------------------------------------------------------
    def _rules_answer(self, text: str) -> str | None:
        low = text.lower()
        loc = self._location(text)
        if loc is None or not loc.spots:
            if any(k in low for k in ("park", "spot", "garage", "driveway",
                                      "street")):
                return ("No parking spots are saved yet — run `thpark setup` "
                        "and add the places you actually park (garage, "
                        "driveway, each street, garden pad...). It takes "
                        "about a minute per spot.")
            return None

        if any(k in low for k in ("list", "what spots", "my spots",
                                  "parking options", "where can i park")):
            lines = [f"Saved parking at {loc.name}:"]
            for s in loc.spots:
                extra = []
                if s.approach_road:
                    extra.append(f"via {s.approach_road}")
                if s.charger:
                    extra.append("charger")
                if s.covered:
                    extra.append("covered")
                if s.shade != "none":
                    extra.append(f"{s.shade} shade")
                if s.orientation != "either":
                    extra.append(s.orientation.replace("_", " "))
                lines.append(f"  - {s.name} ({s.type_label}"
                             + (", " + ", ".join(extra) if extra else "") + ")")
            return "\n".join(lines)

        m = re.search(r"(un)?block\s+(?:the\s+)?(.+?)(?:\s+today)?$", low.strip())
        if "block" in low and m:
            spot = loc.find_spot(m.group(2))
            if spot is None:
                return validate_command("block_spot_today", loc, m.group(2))
            if m.group(1):
                self.blocked_today.discard(spot.id)
                self.command_log.append(("unblock_spot_today", spot.name))
                return f"{spot.name} is unblocked — it's back in tonight's choices."
            self.blocked_today.add(spot.id)
            self.command_log.append(("block_spot_today", spot.name))
            return (f"{spot.name} is blocked for today. Ask me where to park "
                    "and I'll route around it.")

        if any(k in low for k in ("why", "explain")) and self.last_choice \
                and self.last_choice.chosen:
            return ("Here's the reasoning from the last choice:\n"
                    + self.last_choice.summary())

        send = any(k in low for k in ("send", "navigate", "take me",
                                      "drive me", "go park"))
        if any(k in low for k in ("park", "where should", "where do i",
                                  "guests", "charge", "tonight", "shade",
                                  "shady", "garage", "driveway", "street",
                                  "garden", "curb", "send", "navigate")) \
                or re.search(r"\d{1,3}\s*%\s*by\b", low):
            choice = self._choose(text)
            if choice is None:
                return None
            self.command_log.append(
                ("choose_spot", choice.chosen.spot.name if choice.chosen else ""))
            return self._describe_choice(choice, send=send)
        return None

    # -- OpenAI surface --------------------------------------------------
    def models_list(self) -> dict:
        return {"object": "list", "data": [{
            "id": self.settings.model_id,
            "object": "model",
            "created": int(time.time()),
            "owned_by": "tesla-home-parking",
        }]}

    def chat_completions(self, body: dict) -> dict:
        messages = body.get("messages") or []
        user_text = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                user_text = str(m.get("content") or "")
                break
        answer = self._rules_answer(user_text)
        if answer is None:
            answer = self._llm_answer(user_text)
        return {
            "id": self._next_id("chatcmpl"),
            "object": "chat.completion",
            "created": int(time.time()),
            "model": self.settings.model_id,
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": answer},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }

    def embeddings(self, body: dict) -> dict:
        raw = body.get("input", "")
        texts = raw if isinstance(raw, list) else [raw]
        data = []
        for i, t in enumerate(texts):
            data.append({
                "object": "embedding",
                "index": i,
                "embedding": embed_text(str(t), self.settings.embedding_dim),
            })
        return {
            "object": "list",
            "data": data,
            "model": self.settings.model_id,
            "usage": {"prompt_tokens": 0, "total_tokens": 0},
        }

    def _llm_answer(self, user_text: str) -> str:
        llm = self._llm()
        if llm is None:
            return CAPABILITY_BLURB
        try:
            reply = llm.chat(self._brief(), user_text)
        except Exception:
            return CAPABILITY_BLURB + " (The AI backend didn't respond just now.)"
        cmd = extract_command(reply)
        if cmd is None:
            return reply
        command, spot_query = cmd
        loc = self._location(user_text)
        err = validate_command(command, loc, spot_query)
        if err:
            return err
        if command == "list_spots":
            return self._rules_answer("list my spots") or CAPABILITY_BLURB
        if command in ("block_spot_today", "unblock_spot_today"):
            return self._rules_answer(
                ("unblock " if command.startswith("un") else "block ") + spot_query) \
                or CAPABILITY_BLURB
        # choose_spot / send_navigation_to_spot
        choice = self._choose(f"park {spot_query}")
        if choice is None or choice.chosen is None:
            return "No usable spot right now — " + (
                choice.summary() if choice else "no locations saved.")
        self.command_log.append((command, choice.chosen.spot.name))
        return self._describe_choice(
            choice, send=(command == "send_navigation_to_spot"))
