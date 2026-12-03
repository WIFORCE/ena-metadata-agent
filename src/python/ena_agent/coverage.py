"""Schema coverage check (deterministic).

The schema agent sometimes leaves out a whole concept (e.g. the 5 °C of a cold treatment, or
an 8 h photoperiod), and then no later stage can recover it. This module lists every
"number + unit" in the ENA text and reports the ones that no extracted value accounts for.
The pipeline gives that list back to the schema agent for one revision round, and writes
whatever is still uncovered to design.txt for a human.

Only numbers with a recognised unit (time, temperature, light, length, mass, %) count, so
replicate numbers, genotype names (gun1-102), accessions and instrument models are ignored.
"""
from __future__ import annotations

import re

from .units import parse

_SINGLE = {"h", "d", "s", "m", "c", "%"}  # single-letter units we accept (others are too ambiguous)
_MENTION = re.compile(r"(?<![\d.\-])(\d+(?:\.\d+)?)\s*(%|[A-Za-zµμ°][^\s,;:()\[\]]*"
                      r"(?:\s+[A-Za-zµμ°][^\s,;:()\[\]]*){0,6})")


def _base(value: float, unit: str | None):
    """(dimension, value in base unit) or None."""
    p = parse(unit)
    if not p:
        return None
    if p[0] == "temp":
        c = {"C": value, "F": (value - 32) * 5 / 9, "K": value - 273.15}[p[1]]
        return ("temp", round(c, 3))
    return (p[0], round(value * p[1], 6))


def mentions(text: str):
    """Yield (key, snippet) for each number+unit in the text. key = (dimension, base value)."""
    for m in _MENTION.finditer(text):
        num, rest = float(m.group(1)), m.group(2)
        words = rest.split()
        for k in range(len(words), 0, -1):  # longest unit first: "degrees Celsius" before "degrees"
            unit = " ".join(words[:k])
            core = re.sub(r"[^\w%°µμ²⁻¹/]+$", "", unit)
            if len(core) == 1 and core.lower() not in _SINGLE:
                continue
            b = _base(num, core)
            if b:
                end = m.start(2) + rest.index(core) + len(core)
                lo, hi = max(0, m.start() - 40), min(len(text), end + 30)
                snip = text[lo:m.start()] + "«" + text[m.start():end] + "»" + text[end:hi]
                yield b, " ".join(snip.split())
                break


def covered_keys(extractions: list[dict], variables: list[dict]) -> set:
    """Base keys of every number the agents extracted (as written, or in the variable's unit)."""
    keys = set()
    for ext in extractions:
        for v in variables:
            cell = ext.get(v["name"]) or {}
            val = cell.get("value")
            if v["type"] != "number" or not isinstance(val, (int, float)):
                continue
            for unit in (cell.get("unit"), v.get("unit")):
                b = _base(float(val), unit)
                if b:
                    keys.add(b)
    return keys


def uncovered(texts: dict[str, str], varying: dict[str, str], covered: set) -> list[dict]:
    """texts: {'project': ..., 'shared': ...}; varying: {sample_acc: varying text}.
    Returns [{snippet, where}] for number+unit mentions no extracted value covers."""
    found: dict = {}
    n = len(varying)
    for label, text in texts.items():
        for key, snip in mentions(text or ""):
            found.setdefault(key, {"snippet": snip, "where": set()})["where"].add(label)
    for acc, text in varying.items():
        for key, snip in mentions(text or ""):
            e = found.setdefault(key, {"snippet": snip, "where": set(), "samples": set()})
            e.setdefault("samples", set()).add(acc)
    # Running sample codes ("7C", "8C", "16C" ...): many values of one dimension that each occur
    # in a single sample and nowhere else are identifiers, not conditions.
    singles: dict = {}
    for key, e in found.items():
        if not e["where"] and len(e.get("samples", ())) == 1:
            singles.setdefault(key[0], []).append(key)
    ids = {k for keys in singles.values() if len(keys) >= max(3, n / 3) for k in keys}
    out = []
    for key, e in found.items():
        if key in covered or key in ids:
            continue
        where = sorted(e["where"])
        if e.get("samples"):
            where.append(f"{len(e['samples'])} of {n} samples")
        some = 0 < len(e.get("samples", ())) < n  # differs between samples
        out.append({"snippet": e["snippet"], "where": ", ".join(where), "some_samples": some})
    return out
