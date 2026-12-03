"""The human check list: <project>_to_check.tsv (deterministic, no LLM).

Collects every cell or project-level finding that a person should look at, with the reason in
plain words, the model's quote, and the sample's own text, so it can be judged without opening
ENA. The last two columns are left empty for the checker. Ordered by priority:

  1 high    - probably wrong: quote not found in the text, unit not convertible, a number that
              appears nowhere in this sample's text, design problems (missed factor?)
  2 medium  - plausible but not stated: values the model inferred (e.g. 0 h for a control),
              per-sample values only found in the project description, numbers no column
              captures, ENA vs paper discrepancies
  3 low     - worth a glance: damaged characters, constants not stated anywhere, a factor that
              has the same value in every sample
"""
from __future__ import annotations

import csv
from pathlib import Path

HEADER = ["priority", "sample_accession", "sample_title", "column", "value", "why_check",
          "model_quote", "sample_text", "correct_value", "checked_by"]

REASONS = {  # flag code -> (priority, plain explanation)
    "evidence_not_in_source": (1, "The model's quote is not in the ENA text or paper: the value "
                                  "may be paraphrased, merged from several places, or invented."),
    "inferred_value_not_in_sample_text": (1, "An inferred number that appears nowhere in this "
                                             "sample's own text; it may be copied from the shared "
                                             "protocol or another sample."),
    "cannot_convert": (1, "The unit could not be converted to the column's unit; the value is "
                          "kept as written."),
    "from_project_text": (2, "This sample's value was only found in the project description, "
                             "not in the sample's own text. Check that it applies to this sample "
                             "(common error: a control sample given the treatment's value)."),
    "inferred": (2, "Not written in the text; the model inferred it (e.g. 0 h or 'control' for an "
                    "untreated sample). Check that it is right for this sample."),
    "design": (1, "The experimental design looks odd here (unequal group size, repeated replicate "
                  "number, or blank factor); often a factor is missing or mis-read."),
}


def _reason(code: str) -> tuple[int, str]:
    if code.startswith("cannot_convert"):
        p, txt = REASONS["cannot_convert"]
        return p, f"{txt} ({code.replace('_', ' ')})"
    if code.startswith("design"):
        p, txt = REASONS["design"]
        return p, f"{txt} ({code.split(':', 1)[-1].replace('_', ' ')})"
    return REASONS.get(code, (2, code.replace("_", " ")))


def _short(text: str, n: int = 300) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def build(rows: list[dict], factors: list[dict], constants: list[dict], const_vals: dict,
          const_prov: list[str], const_flags: list[str], cext: dict, missing: list[dict]) -> list[list]:
    items: list[list] = []
    fnames = [v["name"] for v in factors]

    def add(priority, acc, title, column, value, why, quote="", text=""):
        items.append([priority, acc, title, column, value, why, _short(quote, 200), _short(text), "", ""])

    # Per-sample factor cells ---------------------------------------------------------------
    for r in rows:
        title = r["s"].get("title", "")
        quote = lambda col: ((r.get("ext") or {}).get(col) or {}).get("evidence") or ""
        seen = set()
        for f in r["flags"]:
            col, _, code = f.partition(":")
            if col == "design":
                p, why = _reason(f)
                add(p, r["acc"], title, "(design)", "", why, "", r["varying"])
                continue
            p, why = _reason(code)
            add(p, r["acc"], title, col, r["values"].get(col, ""), why, quote(col), r["varying"])
            seen.add(col)
        for pv in r["prov"]:
            col, _, src = pv.partition("=")
            if col in seen or col not in fnames:
                continue
            if src == "inferred":
                p, why = _reason("inferred")
            elif src != "sample" and "sample" not in src.split("+"):
                p, why = _reason("from_project_text")
            else:
                continue
            add(p, r["acc"], title, col, r["values"].get(col, ""), why, quote(col), r["varying"])

    # Project-level --------------------------------------------------------------------------
    allq = lambda col: ((cext or {}).get(col) or {}).get("evidence") or ""
    for f in const_flags:
        col, _, code = f.partition(":")
        p, why = _reason(code)
        add(p, "(all samples)", "", col, const_vals.get(col, ""), why, allq(col))
    for pv in const_prov:
        col, _, src = pv.partition("=")
        if src == "inferred" and not any(f.startswith(col + ":") for f in const_flags):
            add(2, "(all samples)", "", col, const_vals.get(col, ""), _reason("inferred")[1], allq(col))
    for v in constants:
        if not const_vals.get(v["name"]):
            add(3, "(all samples)", "", v["name"], "", "No value found in the ENA text or paper. "
                "Fill it in if you know it, or delete the column from schema.json.")
    for m in missing:
        add(2, "(all samples)" if "samples" not in m["where"] else m["where"], "", "(no column)", "",
            "A number with a unit in the ENA text that no column captures. Add a column in "
            "schema.json if it is an experimental condition.", m["snippet"])
    for d in (cext or {}).get("discrepancies") or []:
        add(2, "(all samples)", "", "(ENA vs paper)", "", "The ENA text and the paper disagree, or "
            "the ENA text looks damaged.", d)
    for v in factors:
        vals = {r["values"].get(v["name"], "") for r in rows}
        if len(rows) > 1 and len(vals) == 1:
            add(3, "(all samples)", "", v["name"], next(iter(vals)), "Listed as a factor (differs "
                "between samples) but has the same value in every sample: either a constant, or "
                "the differences were missed.")
    issues = {}
    for r in rows:
        for i in r["issues"]:
            issues.setdefault(i, []).append(r)
    for i, rs in issues.items():
        where = "(all samples)" if len(rs) == len(rows) else rs[0]["acc"]
        add(3, where, "" if len(rs) == len(rows) else rs[0]["s"].get("title", ""), "(text)", "",
            "Damaged characters in the ENA text (e.g. '1?' where ½ or × was lost). Check against "
            "the paper or the submitter.", i.split(":", 1)[-1])

    # Collapse the same finding repeated for every sample into one line.
    out, groups = [], {}
    for it in items:
        if it[1].startswith("SAM") or it[1].startswith("ERS") or it[1].startswith("SRS"):
            groups.setdefault((it[0], it[3], it[4], it[5]), []).append(it)
        else:
            out.append(it)
    for (p, col, val, why), its in groups.items():
        if len(rows) > 2 and len(its) == len(rows):
            out.append([p, "(all samples)", "", col, val, why, its[0][6], "", "", ""])
        else:
            out += its
    out.sort(key=lambda it: (it[0], it[3], it[1]))
    return [[{1: "1 high", 2: "2 medium", 3: "3 low"}[it[0]]] + it[1:] for it in out]


def write(path: Path, items: list[list]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(HEADER)
        for it in items:
            w.writerow([str(x).replace("\t", " ").replace("\n", " ") for x in it])
