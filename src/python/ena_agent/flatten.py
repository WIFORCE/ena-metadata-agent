"""Parser: turn any ENA XML record into a flat {standardised_key: value} dict. Deterministic."""
from __future__ import annotations

import re
from pathlib import Path
from xml.etree import ElementTree as ET

# Link blocks are just URLs back to ENA; they add noise, not metadata.
SKIP = {"SAMPLE_LINKS", "EXPERIMENT_LINKS", "RUN_LINKS", "PROJECT_LINKS", "STUDY_LINKS",
        "SPOT_DESCRIPTOR", "IDENTIFIERS", "DATA_BLOCK"}
# Admin attributes that ENA adds to every record.
SKIP_TAGS = {"ena-first-public", "ena-last-update", "ena-status", "ena-checklist",
             "ena-spot-count", "ena-base-count", "ena-read-count"}


def norm_key(s: str) -> str:
    s = re.sub(r"[^0-9a-zA-Z]+", "_", s.strip()).strip("_").lower()
    return s or "unnamed"


def _put(out: dict, key: str, val: str) -> None:
    val = " ".join(val.split())
    if not val:
        return
    if key in out and val not in out[key].split(" | "):
        out[key] = f"{out[key]} | {val}"
    else:
        out.setdefault(key, val)


def flatten(el: ET.Element, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}

    def walk(e: ET.Element, path: str) -> None:
        if e.tag in SKIP:
            return
        # <X_ATTRIBUTE><TAG>k</TAG><VALUE>v</VALUE><UNITS>u</UNITS></X_ATTRIBUTE>
        if e.tag.endswith("_ATTRIBUTE") and e.find("TAG") is not None:
            tag = (e.findtext("TAG") or "").strip()
            if tag.lower() in SKIP_TAGS:
                return
            val = (e.findtext("VALUE") or "").strip()
            units = (e.findtext("UNITS") or "").strip()
            _put(out, prefix + "attr_" + norm_key(tag), f"{val} {units}".strip())
            return
        here = f"{path}_{norm_key(e.tag)}" if path else norm_key(e.tag)
        for k, v in e.attrib.items():
            if k not in ("accession", "alias", "center_name", "broker_name"):
                _put(out, prefix + f"{here}_{norm_key(k)}", v)
        children = list(e)
        if not children:
            if e.text and e.text.strip():
                _put(out, prefix + here, e.text)
            else:  # empty marker element, e.g. <PAIRED NOMINAL_LENGTH="300"/>
                _put(out, prefix + path, e.tag)
        for c in children:
            walk(c, here)

    for c in el:
        walk(c, "")
    return out


def load(xml_dir: Path, acc: str) -> ET.Element | None:
    p = xml_dir / f"{acc}.xml"
    if not p.exists():
        return None
    root = ET.parse(p).getroot()
    return root[0] if len(root) else None
