"""Design check: group samples by their factor values and report the experimental design.
Deterministic, no LLM."""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict

REPLICATE = re.compile(r"(^|_)(rep|replicate|biological_replicate|bio_rep)($|_)")


def summarize(rows: list[dict], factors: list[str]) -> tuple[str, dict[str, str]]:
    """rows: [{'acc':..., 'values': {...}}]. Returns (report text, {acc: design flag})."""
    reps = [f for f in factors if REPLICATE.search(f)]
    main = [f for f in factors if f not in reps]
    lines, sample_flags = [], {}
    # A factor with one value is really a constant; a factor fully determined by another one
    # (control/cold follows 0 h vs >0 h, cold temperature follows the same) adds no groups.
    lv = {f: {r["values"].get(f, "") for r in rows} for f in main}
    same = [f for f in main if len(lv[f]) <= 1]
    main = [f for f in main if f not in same]
    derived = {}
    for g in main:
        for f in main:
            if f != g and f not in derived and len(lv[f]) >= len(lv[g]) and \
                    all(len({r["values"].get(g, "") for r in rows if r["values"].get(f, "") == x}) == 1
                        for x in lv[f]):
                derived[g] = f
                break
    main = [f for f in main if f not in derived]
    notes = [f"  {f}: same in every sample ({next(iter(lv[f])) or 'blank'})" for f in same]
    notes += [f"  {g}: follows {f} (" + ", ".join(
        f"{x or 'blank'}→{next(r['values'].get(g, '') for r in rows if r['values'].get(f, '') == x) or 'blank'}"
        for x in sorted(lv[f], key=_sort_key)) + ")" for g, f in derived.items()]
    if not main:
        return "No experimental factors found that vary between samples.\n", sample_flags

    levels = {f: sorted({r["values"].get(f, "") for r in rows}, key=_sort_key) for f in main}
    groups: dict[tuple, list[str]] = defaultdict(list)
    for r in rows:
        groups[tuple(r["values"].get(f, "") for f in main)].append(r["acc"])

    shape = " × ".join(f"{len(levels[f])} {f}" for f in main)
    sizes = Counter(len(v) for v in groups.values())
    typical = sizes.most_common(1)[0][0]
    full = math.prod(len(levels[f]) for f in main)
    lines.append(f"Design: {shape}" + (f" × {typical} replicates" if typical > 1 else ""))
    lines.append(f"Samples: {len(rows)}   groups: {len(groups)}   full factorial would be {full} groups")
    lines.append("Balanced: " + ("yes" if len(sizes) == 1 else
                                 "no (group sizes " + ", ".join(f"{n}×{k}" for k, n in sorted(sizes.items())) + ")"))
    lines.append("")
    for f in main:
        lines.append(f"  {f}: " + ", ".join(v if v else "(blank)" for v in levels[f]))
    lines.append("")
    if notes:
        lines += ["Not counted as separate factors:"] + notes + [""]

    # Missing combinations (only meaningful for small designs).
    if full != len(groups) and full <= 200:
        import itertools
        missing = [c for c in itertools.product(*(levels[f] for f in main)) if c not in groups]
        if missing:
            lines.append("Combinations with no samples (may be by design, e.g. no control time course):")
            lines += ["  " + ", ".join(f"{f}={v or '(blank)'}" for f, v in zip(main, c)) for c in missing]
            lines.append("")

    lines.append("Groups:")
    for key, accs in sorted(groups.items(), key=lambda kv: [_sort_key(x) for x in kv[0]]):
        label = ", ".join(f"{f}={v or '(blank)'}" for f, v in zip(main, key))
        mark = "" if len(accs) == typical else f"   <-- {len(accs)} samples, most groups have {typical}"
        lines.append(f"  {label}: {len(accs)}{mark}")
        if len(accs) != typical:
            for a in accs:
                sample_flags[a] = f"design:group_size_{len(accs)}_vs_{typical}"
        for rf in reps:  # duplicate replicate ids inside a group usually mean a missed factor
            dup = [k for k, n in Counter(next(r for r in rows if r["acc"] == a)["values"].get(rf, "")
                                         for a in accs).items() if n > 1 and k]
            if dup:
                lines.append(f"     duplicate {rf} {dup}: a factor may be missing")
                for a in accs:
                    sample_flags[a] = f"design:duplicate_{rf}"
        if any(v == "" for v in key):
            for a in accs:
                sample_flags.setdefault(a, "design:blank_factor")
    return "\n".join(lines) + "\n", sample_flags


def _sort_key(v: str):
    try:
        return (0, float(v), "")
    except ValueError:
        return (1, 0.0, v.lower())
