"""Configuration for Tesla Home Parking. All settings come from the
environment (see .env.example). Copy .env.example to .env — .env is
git-ignored so secrets never leave your machine. Parking spots live in
a JSON file the setup wizard writes for you; you never edit it by hand.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


class ConfigError(Exception):
    pass


@dataclass
class VehicleConfig:
    name: str
    vin: str


@dataclass
class Settings:
    client_id: str = ""
    client_secret: str = ""
    region: str = "na"
    redirect_uri: str = "http://localhost:8080/callback"
    token_file: str = "~/.thpark/tokens.json"
    vehicles: list[VehicleConfig] = field(default_factory=list)
    # The OpenAI-compatible server this app exposes.
    server_host: str = "127.0.0.1"
    server_port: int = 8661
    server_api_key: str = ""
    model_id: str = "tesla-home-parking"
    # Pluggable LLM backend (any OpenAI-compatible API; default: local Ollama).
    ai_base_url: str = "http://localhost:11434/v1"
    ai_api_key: str = ""
    ai_model: str = "llama3.1"
    ai_mode: str = "auto"             # auto | always | never
    ai_timeout_seconds: float = 20.0
    embedding_dim: int = 384
    dry_run: bool = True
    # Home Parking specifics (owner-editable via `thpark setup`).
    spots_file: str = "~/.thpark/spots.json"
    history_file: str = "~/.thpark/parking-history.jsonl"
    default_location: str = "Home"
    default_target_soc: float = 80.0


def _parse_vehicles(raw: str) -> list[VehicleConfig]:
    """Format: name=VIN,name2=VIN2 (or bare VINs)."""
    vehicles = []
    for idx, item in enumerate(raw.split(",")):
        item = item.strip()
        if not item:
            continue
        name = None
        if "=" in item:
            name, item = item.split("=", 1)
            name = name.strip()
        vin = item.strip()
        if not vin:
            raise ConfigError("Empty VIN in THP_VEHICLES")
        vehicles.append(VehicleConfig(name=name or f"car-{idx + 1}", vin=vin))
    if not vehicles:
        raise ConfigError("THP_VEHICLES is empty — add at least one name=VIN entry")
    return vehicles


def _int(env: dict, key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        return int(raw)
    except (ValueError, TypeError) as exc:
        raise ConfigError(f"{key} must be an integer, got {raw!r}") from exc


def _float(env: dict, key: str, default: float) -> float:
    raw = env.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        return float(raw)
    except (ValueError, TypeError) as exc:
        raise ConfigError(f"{key} must be a number, got {raw!r}") from exc


def _bool(env: dict, key: str, default: bool = False) -> bool:
    raw = env.get(key)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def load_settings(env: dict | None = None) -> Settings:
    env = os.environ if env is None else env
    s = Settings()
    s.client_id = env.get("TESLA_CLIENT_ID", "")
    s.client_secret = env.get("TESLA_CLIENT_SECRET", "")
    s.region = env.get("TESLA_REGION", "na").strip().lower()
    if s.region not in ("na", "eu", "cn"):
        raise ConfigError(f"TESLA_REGION must be na|eu|cn, got {s.region!r}")
    s.redirect_uri = env.get("TESLA_REDIRECT_URI", s.redirect_uri)
    s.token_file = env.get("THP_TOKEN_FILE", s.token_file)
    raw_vehicles = env.get("THP_VEHICLES", "")
    if raw_vehicles.strip():
        s.vehicles = _parse_vehicles(raw_vehicles)
    s.server_host = env.get("THP_SERVER_HOST", s.server_host)
    s.server_port = _int(env, "THP_SERVER_PORT", s.server_port)
    s.server_api_key = env.get("THP_SERVER_API_KEY", "")
    s.model_id = env.get("THP_MODEL_ID", s.model_id)
    s.ai_base_url = env.get("THP_AI_BASE_URL", s.ai_base_url).rstrip("/")
    s.ai_api_key = env.get("THP_AI_API_KEY", "")
    s.ai_model = env.get("THP_AI_MODEL", s.ai_model)
    s.ai_mode = env.get("THP_AI_MODE", s.ai_mode).strip().lower()
    if s.ai_mode not in ("auto", "always", "never"):
        raise ConfigError(f"THP_AI_MODE must be auto|always|never, got {s.ai_mode!r}")
    s.ai_timeout_seconds = _float(env, "THP_AI_TIMEOUT_SECONDS", s.ai_timeout_seconds)
    s.embedding_dim = _int(env, "THP_EMBEDDING_DIM", s.embedding_dim)
    if not (8 <= s.embedding_dim <= 4096):
        raise ConfigError("THP_EMBEDDING_DIM must be between 8 and 4096")
    s.dry_run = _bool(env, "THP_DRY_RUN", default=True)
    s.spots_file = env.get("THP_SPOTS_FILE", s.spots_file)
    s.history_file = env.get("THP_HISTORY_FILE", s.history_file)
    s.default_location = env.get("THP_DEFAULT_LOCATION", s.default_location)
    s.default_target_soc = _float(env, "THP_TARGET_SOC", s.default_target_soc)
    if not 50 <= s.default_target_soc <= 100:
        raise ConfigError("THP_TARGET_SOC must be between 50 and 100")
    return s
