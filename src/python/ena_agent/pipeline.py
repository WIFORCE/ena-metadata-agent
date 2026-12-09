"""Orchestrator.

  fetch XML ─> flatten ─> split shared/varying text ─> [paper] ─> schema agent
     ─> constants agent (once) + factor agent (per sample) ─> verify
     ─> coverage check (one schema revision if numbers were missed) ─> design check ─> TSV

Usage:
    python -m ena_agent.pipeline PRJEB47885 [--model ministral-3:8b] [--out out/] [--no-paper]
    python -m ena_agent.pipeline --list projects.csv      (one project per line; see README)
"""
from __future__ import annotations

import argparse
import copy
import csv
import json
import sys
import traceback
from pathlib import Path

from . import agents, batch, coverage, design, llm, paper, review, vary
from .fetch import fetch_project
from .flatten import flatten, load

# Structured ENA fields every row gets, in this order: (column, source, flattened key)
CORE = [
    ("scientific_name", "sample", "sample_name_scientific_name"),
    ("taxon_id", "sample", "sample_name_taxon_id"),
    ("sample_alias", "sample", "_alias"),
    ("sample_title", "sample", "title"),
    ("sample_description", "sample", "description"),
    ("library_name", "experiment", "design_library_descriptor_library_name"),
    ("library_strategy", "experiment", "design_library_descriptor_library_strategy"),
    ("library_source", "experiment", "design_library_descriptor_library_source"),
    ("library_selection", "experiment", "design_library_descriptor_library_selection"),
    ("library_layout", "experiment", "design_library_descriptor_library_layout"),
    ("platform", "experiment", "_platform"),
    ("instrument_model", "experiment", "_instrument_model"),
]


def merge(dicts: list[dict]) -> dict:
    out: dict[str, str] = {}
    for d in dicts:
        for k, v in d.items():
            if k in out and v not in out[k].split(" | "):
                out[k] += f" | {v}"
            else:
                out.setdefault(k, v)
    return out


def record_flat(el, kind: str) -> dict:
    d = flatten(el)
    d["_alias"] = el.get("alias", "")
    if kind == "experiment":
        plat = el.find("PLATFORM")
        if plat is not None and len(plat):
            d["_platform"] = plat[0].tag
            d["_instrument_model"] = plat[0].findtext("INSTRUMENT_MODEL") or ""
    return d


def sample_text(s: dict, e: dict) -> str:
    """The free text the agents read for one sample."""
    lines = [f"title: {s.get('title', '')}", f"description: {s.get('description', '')}"]
    lines += [f"{k[5:]}: {v}" for k, v in s.items()
              if k.startswith("attr_") and k not in ("attr_organism", "attr_scientific_name",
                                                      "attr_common_name")]
    for k, label in (("title", "experiment title"), ("design_design_description", "design"),
                     ("design_library_descriptor_library_name", "library name"),
                     ("design_library_descriptor_library_construction_protocol", "library protocol")):
        if e.get(k):
            lines.append(f"{label}: {e[k]}")
    return "\n".join(l for l in lines if l.split(": ", 1)[-1].strip())


def cached_llm(path: Path, key: str, fn):
    """Re-use an LLM result unless the schema it was made with has changed."""
    if path.exists():
        c = json.loads(path.read_text(encoding="utf-8"))
        if c.get("schema") == key:
            return c["result"]
    result = fn()
    path.write_text(json.dumps({"schema": key, "result": result}, indent=2), encoding="utf-8")
    return result


PAUSED = 3  # main() return value: stopped for the user to review schema.json


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", nargs="?", help="ENA project accession, e.g. PRJEB47885")
    ap.add_argument("--list", metavar="FILE",
                    help="run every project in a list: a text file with one accession per line, or a "
                         "CSV/TSV with columns accession, paper (PMCID/PMID/DOI) and paper_file "
                         "(local PDF/text). See README")
    ap.add_argument("--model", default="ministral-3:8b")
    ap.add_argument("--schema-model", default=None, help="model for the schema agent (default: --model)")
    ap.add_argument("--out", default="out")
    ap.add_argument("--refresh", action="store_true", help="re-download XML")
    ap.add_argument("--no-paper", action="store_true", help="do not look for a publication (fully offline)")
    ap.add_argument("--paper", "--pmcid", dest="paper",
                    help="PMCID, PMID, DOI, or a .pdf/.txt/.xml file, instead of searching")
    ap.add_argument("--backend", choices=["ollama", "openai"], default="ollama",
                    help="ollama, or any OpenAI-compatible local server (LM Studio, llama.cpp, vLLM)")
    ap.add_argument("--llm-url", default=None, help="LLM server URL (default per backend)")
    ap.add_argument("--redo-schema", action="store_true", help="ignore saved schema.json")
    ap.add_argument("--no-coverage-check", action="store_true",
                    help="do not ask the schema agent about numbers the schema missed")
    ap.add_argument("--review-schema", action="store_true",
                    help="stop after choosing the columns so you can review schema.json; "
                         "run again to continue")
    ap.add_argument("--redo-extract", action="store_true", help="ignore cached extractions")
    a = ap.parse_args(argv)
    if hasattr(sys.stderr, "reconfigure"):  # Windows consoles; absent when run from the GUI
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    llm.configure(a.backend, a.llm_url)
    try:  # fail fast, with a message a non-programmer can act on
        models = llm.list_models()
    except Exception:
        raise RuntimeError(f"Cannot reach the LLM server ({a.backend}) at {llm._cfg['url']}. "
                           "Is Ollama / your local LLM server running?") from None
    if models and a.model not in models and f"{a.model}:latest" not in models:
        raise RuntimeError(f"Model '{a.model}' is not available on the server. "
                           f"Available: {', '.join(models)}")

    if a.list:
        if a.project or a.paper:
            ap.error("--list cannot be combined with a project accession or --paper; put them in the list")
        return run_list(a)
    if not a.project:
        ap.error("give a project accession (e.g. PRJEB47885) or --list FILE")
    return run(a)


def log(m: str) -> None:
    print(m, file=sys.stderr, flush=True)


def run_list(a) -> int:
    """Run every project in a list file, one after another. A project that fails is reported
    and the rest still run. Returns 0 if all finished, PAUSED if some wait for schema review,
    1 if any failed."""
    projects, problems = batch.read_list(a.list)
    if problems:
        raise ValueError(f"Problems in {a.list} (nothing was run):\n  " + "\n  ".join(problems))
    log(f"[list] {len(projects)} project(s) from {a.list}")
    results = []
    for i, p in enumerate(projects, 1):
        b = copy.copy(a)
        b.list, b.project = None, p["accession"]
        b.paper = {"ref": p["paper_ref"], "file": p["paper_file"]}.get(p["paper_mode"])
        b.no_paper = a.no_paper or p["paper_mode"] == "none"
        how = {"auto": "paper: search", "ref": f"paper: {p['paper_ref']}", "none": "no paper",
               "file": f"paper file: {Path(p['paper_file']).name}"}[p["paper_mode"]]
        log(f"\n=== [{i}/{len(projects)}] {b.project} ({how}) ===")
        try:
            rc = run(b)
            status, note = ("waiting for review", "edit schema.json, then run the list again") \
                if rc == PAUSED else ("done", "")
        except (RuntimeError, ValueError, OSError) as ex:
            status, note = "error", str(ex).splitlines()[0][:300]
            log(f"[error] {b.project}: {ex}")
        except Exception as ex:  # unexpected: keep going, but show the details
            status, note = "error", f"{type(ex).__name__}: {ex}"[:300]
            log(f"[error] {b.project}:\n{traceback.format_exc()}")
        results.append((b.project, status, note))

    summary = Path(a.out) / "list_summary.tsv"
    summary.parent.mkdir(parents=True, exist_ok=True)
    with summary.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["accession", "status", "note", "results_table"])
        for acc, status, note in results:
            t = Path(a.out) / acc / f"{acc}_samples.tsv"
            w.writerow([acc, status, note, str(t) if status == "done" else ""])
    log(f"\n[list] finished: " + ", ".join(f"{sum(r[1] == s for r in results)} {s}"
                                             for s in ("done", "waiting for review", "error")
                                             if any(r[1] == s for r in results)))
    for acc, status, note in results:
        log(f"       {acc:14} {status}{': ' + note if note else ''}")
    log(f"       summary: {summary}")
    if any(r[1] == "error" for r in results):
        return 1
    return PAUSED if any(r[1] != "done" for r in results) else 0


def run(a) -> int:
    """Run one project. `a` holds the parsed command-line options, with a.project set."""
    out = Path(a.out) / a.project
    xml_dir = out / "xml"
    report: list[str] = [f"Project {a.project}"]

    # 1. Fetch -----------------------------------------------------------------------------
    log(f"[fetch] {a.project}")
    manifest = fetch_project(a.project, out, refresh=a.refresh)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    log(f"[fetch] {len(manifest['samples'])} samples")

    # 2. Flatten ---------------------------------------------------------------------------
    proj_el = load(xml_dir, a.project)
    proj = flatten(proj_el) if proj_el is not None else {}
    project_text = f"title: {proj.get('title', '')}\ndescription: {proj.get('description', '')}"
    report.append(f"Title: {proj.get('title', '')}")
    rows = []
    for acc, info in sorted(manifest["samples"].items()):
        s_el = load(xml_dir, acc)
        s = record_flat(s_el, "sample") if s_el is not None else {}
        e = merge([record_flat(x, "experiment") for x in
                   (load(xml_dir, a_) for a_ in info["experiments"]) if x is not None])
        r = merge([record_flat(x, "run") for x in
                   (load(xml_dir, a_) for a_ in info["runs"]) if x is not None])
        rows.append({"acc": acc, "info": info, "s": s, "e": e, "r": r, "text": sample_text(s, e)})

    # 3. Shared vs varying text --------------------------------------------------------------
    shared_text, varying = vary.split({r["acc"]: r["text"] for r in rows})
    for r in rows:
        r["varying"] = varying[r["acc"]]
    (out / "shared_text.txt").write_text(shared_text, encoding="utf-8")
    log(f"[vary] shared protocol text: {len(shared_text)} chars")

    # 4. Paper -----------------------------------------------------------------------------
    paper_text = ""
    if not a.no_paper:
        try:
            ids = [a.project, proj_el.findtext(".//SECONDARY_ID") if proj_el is not None else ""]
            p, notes = paper.get_paper(a.paper, proj_el, ids, out / "paper")
            report += notes
            if p:
                paper_text = paper.as_context(p)
                (out / "paper").mkdir(parents=True, exist_ok=True)
                (out / "paper" / "context.txt").write_text(paper_text, encoding="utf-8")
                log(f"[paper] {p['title'][:80]}")
            else:
                log("[paper] no usable paper (see design.txt)")
        except Exception as ex:  # the paper is a bonus; never fail the run over it
            log(f"[paper] skipped: {ex}")
            report.append(f"Paper not used: {ex}")

    # 5. Schema agent ------------------------------------------------------------------------
    schema_path = out / "schema.json"

    def save_schema(sch):
        extra = {k: v for k, v in schema_meta.items() if v}
        schema_path.write_text(json.dumps({**sch, **extra}, indent=2, ensure_ascii=False), encoding="utf-8")

    def pause(sch, why):
        schema_meta["review"] = "pending"
        save_schema(sch)
        for kind in ("factors", "constants"):
            for v in sch[kind]:
                log(f"         {kind[:-1]:8} {v['name']} ({v['type']}{', ' + v['unit'] if v.get('unit') else ''})"
                    f": {v['description']}")
        log(f"[review] {why}: {schema_path}\n"
            "         Factors differ between samples; constants are the same for all samples.\n"
            "         Add, remove or fix columns, save, and run the same command again to continue.")
        return PAUSED

    schema, schema_meta = None, {}
    if schema_path.exists() and not a.redo_schema:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        if isinstance(schema, dict) and "factors" in schema:
            schema_meta = {"coverage_checked": schema.get("coverage_checked", False),
                           "review": schema.get("review")}
            schema = agents.sanitize_schema(schema)
            log(f"[schema] reusing {schema_path}")
        else:
            schema = None  # old single-list format
    if schema is None:
        log(f"[schema] asking {a.schema_model or a.model}")
        schema = agents.run_schema_agent(a.schema_model or a.model, project_text, shared_text,
                                         [r["varying"] for r in rows], paper_text)
        save_schema(schema)
    if a.review_schema and schema_meta.get("review") != "done":
        if schema_meta.get("review") == "pending":  # paused before: the user has reviewed it
            schema_meta["review"] = "done"
            save_schema(schema)
            log("[schema] using the reviewed schema")
        else:
            return pause(schema, "The schema (columns) is ready for review")
    factors, constants = schema["factors"], schema["constants"]
    for kind, vs in (("factor", factors), ("constant", constants)):
        for v in vs:
            log(f"         {kind:8} {v['name']} ({v['type']}{', ' + v['unit'] if v.get('unit') else ''})")

    ext_dir = out / "extractions"
    ext_dir.mkdir(exist_ok=True)
    if a.redo_extract:
        for f in ext_dir.glob("*.json"):
            f.unlink()

    def extract(factors, constants):
        """Stages 6-7. Fills rows in place; returns the constants' (values, prov, flags, raw)."""
        # 6. Constants agent (once) -----------------------------------------------------------
        const_vals, const_prov, const_flags, cext = {}, [], [], {}
        if constants:
            log("[constants] extracting once for the project")
            cext = cached_llm(ext_dir / "_constants.json",
                              agents.schema_hash(constants) + agents.schema_hash([paper_text]),
                              lambda: agents.run_constants_agent(a.model, constants, project_text,
                                                                 shared_text, paper_text))
            const_vals, const_prov, const_flags = agents.verify(
                cext, constants, {"project": project_text, "shared": shared_text, "paper": paper_text})

        # 7. Factor agent (per sample) -------------------------------------------------------
        key = agents.schema_hash(factors) + "+others"
        # One short line per distinct sample, so the agent can see the contrast between samples.
        codes = list(dict.fromkeys(" ".join(r["varying"].split())[:140] for r in rows))
        for i, row in enumerate(rows, 1):
            me = " ".join(row["varying"].split())[:140]
            others = [c for c in codes if c != me][:40]
            path = ext_dir / f"{row['acc']}.json"
            ext = cached_llm(path, key, lambda: (log(f"[factors] {i}/{len(rows)} {row['acc']}"),
                                                 agents.run_factor_agent(a.model, factors, row["varying"],
                                                                         shared_text, project_text, others))[1])
            row["ext"] = ext
            row["values"], row["prov"], row["flags"] = agents.verify(
                ext, factors, {"sample": row["text"], "project": project_text})
            row["issues"] = agents.text_issues(row["text"])
            # An inferred NUMBER for a factor that appears nowhere in this sample's own varying
            # text is the classic "borrowed from the shared protocol" error (5 h germination pulse).
            for v in factors:
                val = row["values"].get(v["name"], "")
                if v["type"] == "number" and val and f"{v['name']}=inferred" in row["prov"]:
                    raw = (ext.get(v["name"]) or {}).get("value")
                    # 0 is the normal "not treated" value (dark, control), so it is not flagged.
                    if raw not in (None, 0) and not agents.number_in_text(float(raw), row["varying"]):
                        row["flags"].append(f"{v['name']}:inferred_value_not_in_sample_text")
        return const_vals, const_prov, const_flags, cext

    def gaps(factors, constants, cext):
        covered = coverage.covered_keys([r["ext"] for r in rows], factors)
        covered |= coverage.covered_keys([cext], constants)
        return coverage.uncovered({"project": project_text, "shared": shared_text},
                                  {r["acc"]: r["varying"] for r in rows}, covered)

    const_vals, const_prov, const_flags, cext = extract(factors, constants)

    # 7b. Coverage check: numbers+units in the ENA text that no variable captured ------------
    missing = gaps(factors, constants, cext)
    if missing and not schema_meta.get("coverage_checked") and not a.no_coverage_check:
        log(f"[coverage] {len(missing)} number(s) with units not captured by the schema:")
        for m in missing[:25]:
            log(f"           \"{m['snippet']}\" ({m['where']})")
        log(f"[coverage] asking {a.schema_model or a.model} for missing variables")
        schema, added = agents.run_revise_agent(a.schema_model or a.model, schema, missing,
                                                project_text, shared_text, [r["varying"] for r in rows])
        log(f"[coverage] added: {', '.join(added) or 'nothing'}")
        if added and a.review_schema:
            schema_meta["coverage_checked"] = True
            return pause(schema, f"The coverage check added {', '.join(added)}; please review")
        if added:
            factors, constants = schema["factors"], schema["constants"]
            const_vals, const_prov, const_flags, cext = extract(factors, constants)
            missing = gaps(factors, constants, cext)
    if not schema_meta.get("coverage_checked") and not a.no_coverage_check:
        schema_meta["coverage_checked"] = True
        save_schema(schema)
    if cext.get("discrepancies"):
        report.append("ENA vs paper discrepancies / damaged text (from the constants agent):")
        report += [f"  - {d}" for d in cext["discrepancies"]]
    if missing:
        report.append("Numbers with units in the ENA text that no column captures (check by hand,"
                      " or add them to schema.json and rerun with 'redo extraction'):")
        report += [f"  - \"{m['snippet']}\" ({m['where']})" for m in missing]

    # 8. Design check ------------------------------------------------------------------------
    design_txt, design_flags = design.summarize(rows, [v["name"] for v in factors])
    for row in rows:
        if row["acc"] in design_flags:
            row["flags"].append(design_flags[row["acc"]])
    damaged = sorted({i for r in rows for i in r["issues"]})
    if damaged:
        report.append("Possibly damaged characters in ENA text: " + "; ".join(damaged))
    if constants:
        report.append("\nConstants (same for every sample):")
        report += [f"  {v['name']}: {const_vals.get(v['name']) or '(not stated)'}" for v in constants]
    # Human check list ---------------------------------------------------------------------
    checks = review.build(rows, factors, constants, const_vals, const_prov, const_flags, cext, missing)
    check_path = out / f"{a.project}_to_check.tsv"
    review.write(check_path, checks)
    n_by = {p: sum(1 for c in checks if c[0].startswith(p)) for p in "123"}
    report.insert(1, f"To check by hand: {len(checks)} item(s) ({n_by['1']} high, {n_by['2']} medium, "
                     f"{n_by['3']} low priority) in {check_path.name}")
    (out / "design.txt").write_text("\n".join(report) + "\n\n" + design_txt, encoding="utf-8")

    # 9. Write one line per sample -----------------------------------------------------------
    f_cols, c_cols = [v["name"] for v in factors], [v["name"] for v in constants]
    raw_cols = sorted({f"{p}_{k}" for row in rows for p in ("sample", "experiment", "run")
                       for k in row[p[0]] if not k.startswith("_")})
    header = (["sample_accession", "secondary_sample_accession", "project_accession",
               "experiment_accession", "run_accession"] + [c for c, _, _ in CORE]
              + f_cols + c_cols + ["llm_provenance", "llm_flags", "text_issues"] + raw_cols)
    tsv = out / f"{a.project}_samples.tsv"
    with tsv.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(header)
        for row in rows:
            src = {"sample": row["s"], "experiment": row["e"]}
            line = [row["acc"], row["info"]["secondary_sample_accession"], a.project,
                    ";".join(row["info"]["experiments"]), ";".join(row["info"]["runs"])]
            line += [src[kind].get(k, "") for _, kind, k in CORE]
            line += [row["values"].get(c, "") for c in f_cols]
            line += [const_vals.get(c, "") for c in c_cols]
            line += [";".join(row["prov"] + const_prov), ";".join(row["flags"] + const_flags),
                     ";".join(row["issues"])]
            line += [row[c.split("_", 1)[0][0]].get(c.split("_", 1)[1], "") for c in raw_cols]
            w.writerow([str(x).replace("\t", " ").replace("\n", " ") for x in line])
    n_flag = sum(1 for r in rows if r["flags"]) if not const_flags else len(rows)
    log(f"[done] {tsv}  ({len(rows)} rows, {n_flag} with flags)\n       {out / 'design.txt'}\n"
        f"       {check_path}  ({len(checks)} to check: {n_by['1']} high, {n_by['2']} medium, {n_by['3']} low)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, ValueError) as ex:  # expected problems: a message, not a traceback
        print(f"ERROR: {ex}", file=sys.stderr)
        sys.exit(1)
