"""Central settings; null retains existing environment filters."""
import json
import os
from pathlib import Path

def load_config():
    cfg = json.loads(Path(__file__).with_name("config.json").read_text(encoding="utf-8"))
    for key in ("cars_enabled", "tips_enabled"):
        if type(cfg[key]) is not bool:
            raise ValueError(key)
    for key in ("max_mileage", "min_price", "max_price", "min_year", "max_hp"):
        v = cfg[key]
        if v is not None and (type(v) is not int or v <= 0):
            raise ValueError(key)
    if cfg["min_price"] and cfg["max_price"] and cfg["min_price"] > cfg["max_price"]:
        raise ValueError("min_price > max_price")
    for key in ("brands", "countries"):
        v = cfg[key]
        if v is None and key == "brands":
            continue
        if not isinstance(v, list) or any(not isinstance(x, str) or not x.strip() for x in v):
            raise ValueError(key)
    if type(cfg["max_photos"]) is not int or not 1 <= cfg["max_photos"] <= 5:
        raise ValueError("max_photos")
    return cfg

def apply_filters(cfg):
    for key in ("max_mileage", "min_price", "max_price", "min_year", "brands"):
        value = cfg[key]
        if value is not None:
            os.environ[key.upper()] = ",".join(value) if isinstance(value, list) else str(value)
