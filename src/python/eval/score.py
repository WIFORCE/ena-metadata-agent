"""Score a pipeline output TSV against a hand-made answer key.

    python3 eval/score.py out/PRJEB47885/PRJEB47885_samples.tsv eval/gold/PRJEB47885.tsv

The LLM names its own columns, so each answer-key concept is matched to the output column
that agrees with it best (reported, so you can see the mapping). That makes the score slightly
optimistic; a concept with no matching column at all scores 0.

Also reports how well the flags work: of the wrong cells, how many were flagged or marked
'inferred' (caught), and how many correct cells were flagged (noise).
"""
from __future__ import annotations

import csv
import re
import sys

NUM = re.compile(r"-?\d+(?:\.\d+)?")


def read_tsv(path):
    with open(path, encoding="utf-8") as f:
        lines = [l for l in f if not l.startswith("#")]
    return list(csv.DictReader(lines, delimiter="\t"))


def match(out: str, gold: str) -> bool:
    out = " ".join(out.strip().lower().split())
    for alt in gold.split("|"):
        alt = alt.strip().lower()
        if alt == "":
            if out == "":
                return True
            continue
        if NUM.fullmatch(alt):
            nums = NUM.findall(out.replace("col-0", ""))
            if len(nums) == 1 and abs(float(nums[0]) - float(alt)) < 1e-6:
                return True
        elif out == alt:
            return True
    return False


def main(out_path, gold_path):
    out = {r["sample_accession"]: r for r in read_tsv(out_path)}
    gold = read_tsv(gold_path)
    header = list(next(iter(out.values())).keys())
    lo, hi = header.index("instrument_model") + 1, header.index("llm_provenance")
    llm_cols = header[lo:hi]
    concepts = [c for c in gold[0] if c != "sample_accession"]
    missing = [g["sample_accession"] for g in gold if g["sample_accession"] not in out]

    print(f"output: {out_path}\nLLM columns ({len(llm_cols)}): {', '.join(llm_cols)}\n")
    print(f"{'concept':32} {'best column':40} {'correct':>9}  caught/wrong  noisy flags")
    total_ok = total = caught = wrong = noisy = 0
    # Each output column may stand for at most one concept: assign greedily, best pairs first.
    score = {(c, col): sum(match(out[g["sample_accession"]][col], g[c])
                           for g in gold if g["sample_accession"] in out)
             for c in concepts for col in llm_cols}
    assign, used = {}, set()
    for (c, col), ok in sorted(score.items(), key=lambda kv: -kv[1]):
        if ok > 0 and c not in assign and col not in used:
            assign[c] = col
            used.add(col)
    for c in concepts:
        best = assign.get(c)
        best_ok = score[(c, best)] if best else 0
        n = len(gold)
        if best is None:
            print(f"{c:32} {'(none)':40} {0:>4}/{n:<4}")
            total += n
            continue
        c_wrong = c_caught = c_noisy = 0
        for g in gold:
            r = out.get(g["sample_accession"])
            if r is None:
                continue
            flagged = (best + ":") in r["llm_flags"] or f"{best}=inferred" in r["llm_provenance"]
            if match(r[best], g[c]):
                c_noisy += (best + ":") in r["llm_flags"]
            else:
                c_wrong += 1
                c_caught += flagged
        print(f"{c:32} {best:40} {best_ok:>4}/{n:<4}  {c_caught:>5}/{c_wrong:<6}  {c_noisy:>5}")
        total_ok += max(best_ok, 0); total += n; caught += c_caught; wrong += c_wrong; noisy += c_noisy
    print(f"\nOVERALL accuracy {total_ok}/{total} = {total_ok / total:.1%}   "
          f"wrong cells caught by flags/inferred: {caught}/{wrong}   flags on correct cells: {noisy}")
    if missing:
        print(f"samples missing from output: {missing}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
