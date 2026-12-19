"""Minimal Tesla Fleet API client for the commands Home Parking needs.

Today-path commands (all real Fleet API endpoints):
* ``navigation_gps_request`` — send the approach waypoint, then the
  spot pin, so the car arrives from the correct road;
* ``set_charge_limit``, ``set_sentry_mode`` — per-spot arrival settings;
* vehicle data reads for location / shift state / SoC.

The proposed ``arrival_spot_request`` (API_PROPOSAL.md) is modelled in
parking.future_arrival_request and is never sent to a real car until
Tesla ships it. Dry-run is the default everywhere.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import requests

REGIONS = {
    "na": "https://fleet-api.prd.na.vn.cloud.tesla.com",
    "eu": "https://fleet-api.prd.eu.vn.cloud.tesla.com",
    "cn": "https://fleet-api.prd.cn.vn.cloud.tesla.com",
}
AUTH_URL = "https://auth.tesla.com/oauth2/v3/token"


class TeslaError(Exception):
    pass


class TeslaClient:
    def __init__(self, settings):
        self.settings = settings
        self.base = REGIONS[settings.region]
        self._token: str | None = None
        self.command_log: list[tuple[str, dict]] = []

    # -- auth ----------------------------------------------------------
    def _load_token(self) -> str:
        if self._token:
            return self._token
        path = Path(self.settings.token_file).expanduser()
        if not path.exists():
            raise TeslaError(
                "Not signed in to Tesla yet — run `thpark auth` first. "
                "You need a free developer app at developer.tesla.com; "
                "the setup wizard walks you through it.")
        data = json.loads(path.read_text())
        if data.get("expires_at", 0) < time.time():
            data = self._refresh(data)
            path.write_text(json.dumps(data))
        self._token = data["access_token"]
        return self._token

    def _refresh(self, data: dict) -> dict:
        resp = requests.post(AUTH_URL, data={
            "grant_type": "refresh_token",
            "client_id": self.settings.client_id,
            "client_secret": self.settings.client_secret,
            "refresh_token": data["refresh_token"],
        }, timeout=30)
        if resp.status_code != 200:
            raise TeslaError("Tesla sign-in expired — run `thpark auth` again.")
        out = resp.json()
        out["expires_at"] = time.time() + out.get("expires_in", 3600) - 60
        return out

    # -- transport ------------------------------------------------------
    def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        token = self._load_token()
        resp = requests.request(
            method, f"{self.base}{path}",
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json"},
            json=payload, timeout=30)
        if resp.status_code == 429:
            raise TeslaError("Tesla API rate limit hit — wait a few minutes "
                             "and try again. Nothing was sent twice.")
        if resp.status_code >= 400:
            raise TeslaError(f"Tesla API error {resp.status_code} on {path}. "
                             "Check the car is awake and online, then retry.")
        return resp.json()

    def _command(self, vin: str, name: str, payload: dict) -> dict:
        self.command_log.append((name, payload))
        if self.settings.dry_run:
            return {"response": {"result": True, "reason": "dry-run preview"}}
        return self._request("POST", f"/api/1/vehicles/{vin}/command/{name}",
                             payload)

    # -- reads ----------------------------------------------------------
    def vehicle_state(self, vin: str) -> dict:
        """Location, shift, SoC. A sleeping car is reported, never woken
        just to measure where it is parked."""
        data = self._request(
            "GET", f"/api/1/vehicles/{vin}/vehicle_data"
                   "?endpoints=location_data;charge_state;drive_state")
        resp = data.get("response") or {}
        drive = resp.get("drive_state") or {}
        charge = resp.get("charge_state") or {}
        return {
            "lat": drive.get("latitude"), "lon": drive.get("longitude"),
            "shift": drive.get("shift_state") or "P",
            "soc_percent": charge.get("battery_level"),
            "charging_state": charge.get("charging_state"),
        }

    # -- commands --------------------------------------------------------
    def send_navigation_plan(self, vin: str, plan: dict) -> list[str]:
        """Send approach waypoint (as a prepended stop) then the spot
        pin. Returns human-readable confirmations."""
        if not plan.get("sendable"):
            raise TeslaError(plan.get("reason", "plan is not sendable"))
        notes = []
        for step in plan["steps"]:
            if step["kind"] == "approach_waypoint":
                self._command(vin, "navigation_gps_request",
                              {"lat": step["lat"], "lon": step["lon"],
                               "order": 1})
                notes.append(f"approach waypoint sent ({step.get('road') or 'approach road'})")
            else:
                self._command(vin, "navigation_gps_request",
                              {"lat": step["lat"], "lon": step["lon"],
                               "order": 0})
                notes.append(f"spot pin sent for {plan['spot_name']}")
        return notes

    def apply_arrival_settings(self, vin: str, spot) -> list[str]:
        notes = []
        if spot.charger and spot.charge_limit:
            self._command(vin, "set_charge_limit",
                          {"percent": int(spot.charge_limit)})
            notes.append(f"charge limit {spot.charge_limit}%")
        if spot.sentry is not None:
            self._command(vin, "set_sentry_mode", {"on": bool(spot.sentry)})
            notes.append(f"Sentry {'on' if spot.sentry else 'off'}")
        return notes
