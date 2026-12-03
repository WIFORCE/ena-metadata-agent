"""The LLM agents.

SchemaAgent    - once per project. Reads the project text, the text shared by all samples, the
                 part of each sample's text that varies, and (optionally) the paper's methods.
                 Decides two lists: FACTORS (differ between samples) and CONSTANTS (same for all).
                 Saved to schema.json: review/edit it, it is reused on every rerun.
ConstantsAgent - once per project. Fills the constants from project/shared/paper text.
FactorAgent    - once per sample. Fills the factors from that sample's VARYING text only, so it
                 is not distracted by the numbers in the shared protocol.
verify()       - deterministic: unit conversion in code, evidence must occur in the source,
                 records where each value came from.
"""
from __future__ import annotations

import hashlib
import json
import re

from .llm import chat_json
from .units import convert, parse

# ---------------------------------------------------------------------------------- schema
SCHEMA_SYSTEM = """You design metadata schemas for sequencing experiments.

You get: the ENA PROJECT text; SHARED text that is identical in every sample; the VARYING text
of every sample (the parts that differ, shared parts replaced by "…"); maybe PAPER methods.

Return two lists:
- factors: properties whose value DIFFERS between samples, as seen in the VARYING texts
  (e.g. genotype, treatment, time point, dose, tissue if it differs, replicate).
  * Exactly one variable per concept. Never two variables for the same thing
    (not "light_duration_h" and "light_exposure_after_dark_h" together).
  * Include a replicate variable if samples are replicates.
  * If some samples are controls and others are treated, include a categorical factor that
    names each sample's group (e.g. "control" / "cold"), as well as any numeric dose,
    duration or temperature of the treatment.
  * Control/untreated samples must be representable (e.g. 0 hours, "control"), and the
    description must SAY which value they take (e.g. "0 for dark-grown samples").
  * A factor description must not mention numbers that belong to other variables.
- constants: conditions that are the SAME for all samples and that someone re-using the data
  needs (growth temperature, light, medium, age, stratification, tissue if the same...).
  Take them from SHARED and PROJECT text; from PAPER only if clearly about these samples.

Rules for both lists:
- Do not include structured ENA fields: organism, taxon, instrument, library strategy/layout.
- name: snake_case; numeric names end with the unit: temperature_c, duration_h, light_umol_m2_s.
- One unit per variable: time in hours, temperature in degrees C, light in umol_m2_s.
- type "number" or "string". Categorical factors MUST have allowed_values (short labels that
  cover every sample). Constants and numbers: allowed_values null.
- description: one sentence that makes clear what it is and how it differs from similar
  variables (e.g. germination light pulse vs light treatment). NEVER put the value itself in
  the description ("growth temperature", not "growth temperature, consistently 22 C").
"""

_VAR = {"type": "object", "properties": {
    "name": {"type": "string"}, "description": {"type": "string"},
    "type": {"type": "string", "enum": ["number", "string"]},
    "unit": {"type": ["string", "null"]},
    "allowed_values": {"type": ["array", "null"], "items": {"type": "string"}}},
    "required": ["name", "description", "type", "unit", "allowed_values"]}
SCHEMA_SCHEMA = {"type": "object", "properties": {
    "factors": {"type": "array", "items": _VAR},
    "constants": {"type": "array", "items": _VAR}}, "required": ["factors", "constants"]}


_BASE_UNIT = {"time": "h", "temp": "C", "light": "umol_m2_s", "length": "cm", "mass": "g", "percent": "%"}
_QTY = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([^\d\s].*?)\s*$")


def _fix_unit(unit: str | None, name: str) -> str | None:
    """Small models write units like variable names ("temperature_c", "time_h"). Return a
    unit the converter understands: the unit as given, else its last parts, else the
    variable name's suffix (growth_temperature_c -> C)."""
    if unit and parse(unit):
        return unit
    for cand in (unit or "", name):
        parts = re.split(r"[_\s]+", cand.strip())
        for k in range(len(parts)):
            u = "_".join(parts[k:])
            if u and parse(u):
                return u  # "number_of_days" -> "days", "temperature_c" -> "c"
    return unit or None


def _numeric_levels(allowed: list[str]):
    """If every level of a categorical factor is a quantity of one dimension ("6h", "24h",
    "3d"), except control-like levels, return that dimension's base unit; else None."""
    dims, n = set(), 0
    for a in allowed:
        m = _QTY.match(a)
        if m and parse(m.group(2)):
            dims.add(parse(m.group(2))[0])
            n += 1
        elif not re.fullmatch(r"0|none|control|untreated|mock|ctrl|dark|-", a.strip().lower()):
            return None
    return _BASE_UNIT[dims.pop()] if n >= 2 and len(dims) == 1 else None


# Already structured ENA fields (own columns in the TSV): never LLM variables.
_STRUCTURED = re.compile(r"(scientific_name|organism|species|taxon(_id)?|instrument(_model)?|platform|"
                         r"library_(strategy|source|selection|layout|name)|sequencing_platform)")


def sanitize_schema(schema: dict) -> dict:
    """Clean what small models get wrong: bad names, duplicates, enums on numbers,
    empty-string enum values (which would *force* blank output)."""
    seen, out = set(), {"factors": [], "constants": []}
    for kind in ("factors", "constants"):
        for v in schema.get(kind, []):
            name = re.sub(r"[^0-9a-z_]+", "_", v.get("name", "").lower()).strip("_")
            if not name or name in seen or _STRUCTURED.fullmatch(name):
                continue
            seen.add(name)
            allowed = [a.strip() for a in (v.get("allowed_values") or []) if a and a.strip()]
            vtype = v.get("type") if v.get("type") in ("number", "string") else "string"
            unit = v.get("unit")
            base = _numeric_levels(allowed) if vtype == "string" and allowed else None
            if base:  # durations/doses given as labels ("6h", "3d"): make them numbers
                vtype, unit, allowed = "number", base, None
            if vtype == "number":
                unit = _fix_unit(unit, name)
                v = {**v, "type": "number", "unit": unit}
            if v.get("type") == "number" or kind == "constants" or len(allowed) < 2:
                allowed = None
            desc = v.get("description", "")
            if kind == "constants":  # values leaked into descriptions get quoted as "evidence"
                desc = re.sub(r",?\s*\b(?:which (?:is|was|were)|that (?:is|was|were)|consistently|always|"
                              r"set at|namely|i\.e\.|e\.g\.)\b[^.;]*", "", desc).strip()
                desc = re.sub(r",?\s*\bof\s+[^,.;]*\d[^,.;]*", "", desc)  # "of 23 degrees"
                desc = re.sub(r"\s*\([^()]*\d[^()]*\)", "", desc)  # "(8 hours)"
            out[kind].append({"name": name, "description": desc,
                              "type": v.get("type") if v.get("type") in ("number", "string") else "string",
                              "unit": (v.get("unit") or None) if v.get("type") == "number" else None,
                              "allowed_values": allowed})
    return out


def schema_hash(variables: list[dict]) -> str:
    return hashlib.sha1(json.dumps(variables, sort_keys=True).encode()).hexdigest()[:12]


def run_schema_agent(model: str, project_text: str, shared_text: str, varying: list[str],
                     paper_text: str = "") -> dict:
    uniq = list(dict.fromkeys(varying))[:150]
    user = (f"PROJECT:\n{project_text}\n\nSHARED (identical in all samples):\n{shared_text or '(none)'}"
            f"\n\nVARYING ({len(uniq)} distinct samples):\n" + "\n".join(f"- {t}" for t in uniq))
    if paper_text:
        user += f"\n\nPAPER (may also describe other experiments):\n{paper_text}"
    return sanitize_schema(chat_json(model, SCHEMA_SYSTEM, user, SCHEMA_SCHEMA))


REVISE_SYSTEM = """You check a metadata schema for a sequencing experiment for missing variables.

You get the CURRENT SCHEMA, the texts it was made from, and a numbered list of UNCOVERED
snippets: each contains a number with a unit (marked «like this») that no current variable
captured.

Return the variables to ADD (the list may be empty). For each one give "snippet": the number
of the uncovered snippet whose «marked» value it captures.
- Add a variable for each uncovered experimental condition that someone re-using the data
  needs: treatment temperature, photoperiod, concentration of a medium component, plant age...
- One variable per snippet at most. Never add a variable for something an existing variable
  already covers, even under another name or unit (e.g. a duration in days when the schema
  already has that duration in hours).
- If samples are controls vs treated and the schema has no categorical factor naming the
  groups, also add one (e.g. values "control" / "cold") with "snippet": null.
- Ignore numbers that are not experimental conditions (read length, kit volumes, depth).
- snake_case names; numeric names end with the unit (temperature_c, duration_h,
  sucrose_percent); one unit per variable; categorical variables need allowed_values.
  The description says what it is and, if some samples were not treated, which value those
  samples take. NEVER put the value itself in the description.
"""

_ADD = {**_VAR, "properties": {**_VAR["properties"], "snippet": {"type": ["integer", "null"]}},
        "required": _VAR["required"] + ["snippet"]}
REVISE_SCHEMA = {"type": "object", "properties": {"add": {"type": "array", "items": _ADD}},
                 "required": ["add"]}


def run_revise_agent(model: str, schema: dict, uncovered: list[dict], project_text: str,
                     shared_text: str, varying: list[str]) -> tuple[dict, list[str]]:
    """One revision round. Returns (revised schema, names of added variables).

    Existing variables are never changed. Whether an addition is a factor or a constant is
    decided here from where its snippet occurs, not by the model: a value found in only some
    samples differs between samples (factor); one found in project/shared text or in every
    sample is the same for all (constant)."""
    uncovered = uncovered[:25]
    uniq = list(dict.fromkeys(varying))[:60]
    cur = "\n".join(f"- {kind[:-1]}: {v['name']} ({v['type']}{', ' + v['unit'] if v.get('unit') else ''})"
                     f": {v['description']}" for kind in ("factors", "constants") for v in schema[kind])
    user = (f"CURRENT SCHEMA:\n{cur}\n\nUNCOVERED:\n"
            + "\n".join(f"{i}. \"{u['snippet']}\" (in: {u['where']})" for i, u in enumerate(uncovered, 1))
            + f"\n\nPROJECT:\n{project_text}\n\nSHARED (identical in all samples):\n{shared_text or '(none)'}"
            + f"\n\nVARYING ({len(uniq)} distinct samples):\n" + "\n".join(f"- {t}" for t in uniq))
    add = chat_json(model, REVISE_SYSTEM, user, REVISE_SCHEMA).get("add") or []
    new = {"factors": [], "constants": []}
    used = set()
    for v in add:
        i = v.get("snippet")
        if isinstance(i, int) and 1 <= i <= len(uncovered):
            if i in used:
                continue  # one variable per snippet: the rest are duplicates
            used.add(i)
            new["factors" if uncovered[i - 1].get("some_samples") else "constants"].append(v)
        elif v.get("type") == "string" and v.get("allowed_values"):
            new["factors"].append(v)  # a group label (control / cold)
        # a numeric variable that captures no uncovered value is a duplicate: dropped
    # Existing variables are kept as they are; a re-used name never replaces one of them.
    old = {v["name"] for k in ("factors", "constants") for v in schema[k]}
    new = sanitize_schema(new)
    merged = {k: schema[k] + [v for v in new[k] if v["name"] not in old] for k in ("factors", "constants")}
    added = [v["name"] for k in ("factors", "constants") for v in new[k] if v["name"] not in old]
    return merged, added


# ------------------------------------------------------------------------------ extraction
def _cell_schema(v: dict) -> dict:
    ev = {"type": ["string", "null"]}
    if v["type"] == "number":
        props = {"value": {"type": ["number", "null"]}, "unit": {"type": ["string", "null"]}, "evidence": ev}
    elif v.get("allowed_values"):
        props = {"value": {"type": ["string", "null"], "enum": v["allowed_values"] + [None]}, "evidence": ev}
    else:
        props = {"value": {"type": ["string", "null"]}, "evidence": ev}
    return {"type": "object", "properties": props, "required": list(props)}


def _describe(variables: list[dict]) -> str:
    return "\n".join(
        f"- {v['name']} ({v['type']}{', unit ' + v['unit'] if v.get('unit') else ''}"
        f"{', one of ' + json.dumps(v['allowed_values']) if v.get('allowed_values') else ''})"
        f": {v['description']}" for v in variables)


def _object_schema(variables: list[dict], extra: dict | None = None) -> dict:
    props = {v["name"]: _cell_schema(v) for v in variables}
    props.update(extra or {})
    return {"type": "object", "properties": props, "required": list(props)}


NUMBERS_RULE = """- Numbers: give the number and unit exactly AS WRITTEN ("10d" -> value 10, unit "d";
  "5C" -> value 5, unit "C"). Do NOT convert units; that is done afterwards.
- evidence: copy the shortest exact snippet that supports the value, character for character,
  without "..." . If nothing supports it, value and evidence are null. Never guess."""

FACTOR_SYSTEM = f"""You extract the experimental FACTORS of ONE sequencing sample.

You get the sample's VARYING text: its own text with the parts shared by all samples replaced
by "…". You also get the SHARED protocol for reference.
- Take factor values from the VARYING text. Use SHARED/PROJECT text only to decode
  abbreviations (e.g. "D" = dark, "L3h" = 3 h light, "6h 5C" = 6 hours at 5 C).
- Things that happen to EVERY sample in the shared protocol are not factors: e.g. a germination
  light pulse given to all seeds is not this sample's light treatment.
- If the sample did not receive a treatment (control, dark, untreated, time zero), use the
  "absent" value (0, "control", "dark"...) and quote the text that shows it.
{NUMBERS_RULE}"""

CONSTANTS_SYSTEM = f"""You extract experimental CONSTANTS that apply to ALL samples of an ENA project.

Sources: PROJECT text, SHARED text (identical in every sample's description), maybe PAPER.
- Prefer PROJECT and SHARED. Use PAPER only when ENA does not state it AND the paper passage is
  clearly about these same samples. Papers often describe other experiments too (other mutants,
  other media, other treatments); never take values from those.
- evidence must be copied from PROJECT, SHARED or PAPER text, never from the CONSTANTS
  definitions above.
- discrepancies: list each place where ENA and PAPER disagree, or where ENA text looks damaged
  (e.g. "1?" where the paper says "1x"). Empty list if none.
{NUMBERS_RULE}"""


def run_factor_agent(model: str, factors: list[dict], varying_text: str, shared_text: str,
                     project_text: str, others: list[str] | None = None) -> dict:
    user = f"FACTORS:\n{_describe(factors)}\n\nVARYING (this sample):\n{varying_text}"
    if others:
        user += ("\n\nOTHER SAMPLES in this project (for contrast only; e.g. if others say "
                 "'L3h'/'L24h' and this one says 'D', it was not given that light):\n"
                 + "\n".join(f"- {o}" for o in others))
    user += (
             f"\n\nSHARED (all samples, reference only):\n{shared_text or '(none)'}"
             f"\n\nPROJECT (reference only):\n{project_text}")
    return chat_json(model, FACTOR_SYSTEM, user, _object_schema(factors))


def run_constants_agent(model: str, constants: list[dict], project_text: str, shared_text: str,
                        paper_text: str = "") -> dict:
    user = (f"CONSTANTS:\n{_describe(constants)}\n\nPROJECT:\n{project_text}"
            f"\n\nSHARED:\n{shared_text or '(none)'}")
    if paper_text:
        user += f"\n\nPAPER:\n{paper_text}"
    extra = {"discrepancies": {"type": "array", "items": {"type": "string"}}}
    return chat_json(model, CONSTANTS_SYSTEM, user, _object_schema(constants, extra))


# -------------------------------------------------------------------------------- verifier
def _norm(s: str) -> str:
    s = str(s).lower().replace("µ", "u").replace("μ", "u").replace("‐", "-").replace("−", "-")
    return " ".join(s.split())


def _fmt(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:.6g}"


_NUM_UNIT = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*([a-zA-Zµμ°]+)?")


def _number_supported(val: float, unit: str | None, target: str | None, evidence: str) -> bool:
    """True if a number in the evidence equals the value as written, or converts to it
    (e.g. value 240 h, evidence "10d")."""
    # Numbers glued to letters count too: "rep1" -> 1, "L3h" -> 3, "Col-0_L24h" -> 24.
    if re.search(rf"(?<![\d.]){re.escape(_fmt(val))}(?![\d]|\.\d)", evidence):
        return True
    for num, u in _NUM_UNIT.findall(evidence):
        n = float(num)
        if abs(n - val) < 1e-9:
            return True
        for frm, to in ((u, unit), (u, target)):
            c = convert(n, frm or None, to) if frm and to else None
            if c is not None and abs(c - val) < 1e-6:
                return True
    return False


def number_in_text(val: float, text: str) -> bool:
    return any(abs(float(n) - val) < 1e-9 for n, _ in _NUM_UNIT.findall(text))


_EV_MARKUP = re.compile(r"\*\*|__|`")  # Markdown some models wrap quotes in
_EV_SPLIT = re.compile(r"\.\.\.|…|\[(?:paper|ena|project|shared|sample)[^\]]*\]", re.I)


def _locate(evidence: str, sources: dict[str, str]) -> str | None:
    """Label of the source containing the evidence. Quotes joined with "..." or labelled
    "[Paper] ..." are split into pieces; each piece must occur in some source. Pieces from
    different sources give a combined label ("shared+paper")."""
    pieces = [p.strip(" \"'") for p in _EV_SPLIT.split(_norm(_EV_MARKUP.sub("", evidence)))]
    pieces = [p for p in pieces if p]
    if not pieces:
        return None
    for label, text in sources.items():  # prefer a single source
        if all(p in text for p in pieces):
            return label
    found = []
    for p in pieces:
        where = next((label for label, text in sources.items() if p in text), None)
        if where is None:
            return None
        found.append(where)
    return "+".join(dict.fromkeys(found))


def verify(extracted: dict, variables: list[dict], sources: dict[str, str]):
    """sources: ordered {label: text}. Returns (values, provenance, flags).
    provenance: var=<source label> when the evidence was found there, var=inferred when the
    value is not literally in the evidence (e.g. 0 h for a dark sample).
    flags (need a human): evidence not found in any source, unit cannot be converted."""
    srcs = {k: _norm(v) for k, v in sources.items() if v}
    values, prov, flags = {}, [], []
    for v in variables:
        name = v["name"]
        cell = extracted.get(name) or {}
        val, ev = cell.get("value"), (cell.get("evidence") or "").strip()
        if isinstance(val, str) and not val.strip():
            val = None
        values[name] = ""
        if val is None:
            continue
        inferred = not ev
        if v["type"] == "number" and isinstance(val, (int, float)):
            unit = cell.get("unit") or v.get("unit")
            conv = convert(float(val), unit, v.get("unit"))
            if conv is None:
                flags.append(f"{name}:cannot_convert_{unit}_to_{v.get('unit')}")
                values[name] = f"{_fmt(val)} {unit}"
            else:
                values[name] = _fmt(conv)
            if ev and not _number_supported(float(val), unit, v.get("unit"), ev):
                inferred = True
        else:
            values[name] = str(val)
        where = _locate(ev, srcs) if ev else None
        if ev and where is None:
            flags.append(f"{name}:evidence_not_in_source")
        elif inferred:
            prov.append(f"{name}=inferred")
        else:
            prov.append(f"{name}={where}")
    return values, prov, flags


_DAMAGE = [re.compile(r"\S*\w\?(?=\s+\w)\S*(?:\s+\S+)?"),  # "1? Murashige" (lost ½ / × / µ)
           re.compile(r"\S*�\S*"),                    # Unicode replacement char
           re.compile(r"\S*(?:Ã.|Â.|â€.)\S*")]              # UTF-8 read as Latin-1


def text_issues(text: str) -> list[str]:
    hits = []
    for rx in _DAMAGE:
        hits += [m.group(0) for m in rx.finditer(text)]
    return [f"possible_encoding_damage:'{h}'" for h in dict.fromkeys(hits)]
