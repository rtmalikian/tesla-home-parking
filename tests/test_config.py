import pytest

from tesla_home_parking.config import ConfigError, load_settings


def test_defaults():
    s = load_settings({})
    assert s.model_id == "tesla-home-parking"
    assert s.dry_run is True
    assert s.default_target_soc == 80


def test_vehicles_parse():
    s = load_settings({"THP_VEHICLES": "Model Y=VINY,Model 3=VIN3"})
    assert [(v.name, v.vin) for v in s.vehicles] == [
        ("Model Y", "VINY"), ("Model 3", "VIN3")]


def test_bad_region():
    with pytest.raises(ConfigError):
        load_settings({"TESLA_REGION": "moon"})


def test_bad_target_soc():
    with pytest.raises(ConfigError):
        load_settings({"THP_TARGET_SOC": "30"})


def test_bad_ai_mode():
    with pytest.raises(ConfigError):
        load_settings({"THP_AI_MODE": "sometimes"})
