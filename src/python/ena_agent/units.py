"""Deterministic unit conversion. The LLM reports numbers as written; code does the arithmetic."""
from __future__ import annotations

import re

# alias -> (dimension, factor to base unit). Base units: hours, degrees C, umol/m2/s, cm, g.
_LINEAR = {
    "time": {"s": 1 / 3600, "sec": 1 / 3600, "second": 1 / 3600, "min": 1 / 60, "minute": 1 / 60,
             "m": 1 / 60, "h": 1, "hr": 1, "hour": 1, "d": 24, "day": 24, "w": 168, "wk": 168,
             "week": 168, "month": 730, "mo": 730, "y": 8760, "yr": 8760, "year": 8760},
    "light": {"umol_m2_s": 1, "umol_m_2_s_1": 1, "umol_photons_m2_s": 1,
              "micromol_photons_per_square_meter_per_second": 1,
              "umol_photons_m_2_s_1": 1, "e": 1, "ue": 1, "uE": 1},
    "length": {"mm": 0.1, "cm": 1, "m_length": 100},
    "mass": {"mg": 0.001, "g": 1, "kg": 1000},
    "percent": {"%": 1, "percent": 1, "pct": 1},
}
_TEMP = {"c": "C", "degc": "C", "celsius": "C", "degree_c": "C", "degrees_c": "C",
         "degree_celsius": "C", "degrees_celsius": "C", "f": "F", "fahrenheit": "F",
         "degf": "F", "k": "K", "kelvin": "K"}


def _key(u: str) -> str:
    u = u.replace("µ", "u").replace("μ", "u").replace("°", "deg").replace("²", "2").replace("⁻", "_").replace("¹", "1")
    if u.strip() == "%":
        return "%"
    return re.sub(r"[^0-9a-zA-Z]+", "_", u).strip("_").lower()


def parse(u: str | None):
    """-> ('temp', 'C'|'F'|'K') | (dimension, factor) | None"""
    if not u:
        return None
    k = _key(u)
    for cand in (k, k[:-1] if k.endswith("s") and len(k) > 3 else k, k.replace("deg_", "deg")):
        if cand in _TEMP:
            return ("temp", _TEMP[cand])
        for dim, table in _LINEAR.items():
            if cand in table:
                return (dim, table[cand])
    return None


def convert(value: float, from_unit: str | None, to_unit: str | None) -> float | None:
    """Return value in to_unit, or None if the conversion is not known/possible."""
    if not to_unit or not from_unit or _key(from_unit) == _key(to_unit):
        return value
    src, dst = parse(from_unit), parse(to_unit)
    if not src or not dst or src[0] != dst[0]:
        return None
    if src[0] == "temp":
        c = {"C": value, "F": (value - 32) * 5 / 9, "K": value - 273.15}[src[1]]
        return {"C": c, "F": c * 9 / 5 + 32, "K": c + 273.15}[dst[1]]
    return value * src[1] / dst[1]
