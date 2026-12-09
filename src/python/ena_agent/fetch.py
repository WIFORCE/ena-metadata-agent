"""Fetcher: collect XML for a project and all its samples/experiments/runs from ENA.

Deterministic (no LLM). Everything is cached under <cache>/xml/ so reruns are offline.
"""
from __future__ import annotations

import csv
import io
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PORTAL = "https://www.ebi.ac.uk/ena/portal/api"
BROWSER_XML = "https://www.ebi.ac.uk/ena/browser/api/xml"
BATCH = 50


def _get(url: str, retries: int = 3) -> str:
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "ena-metadata-agent/0.1"})
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read().decode("utf-8")
            # ENA sometimes reports errors as an XML document instead of an HTTP error.
            if "<ErrorDetails>" in body[:300]:
                msg = body.split("<message>")[-1].split("</message>")[0]
                raise ValueError(f"ENA error for {url}: {msg}")
            return body
        except ValueError:
            raise
        except urllib.error.HTTPError as e:
            if 400 <= e.code < 500:  # our request is wrong; retrying will not help
                body = e.read().decode("utf-8", "replace")
                msg = body.split("<message>")[-1].split("</message>")[0][:300] if "<message>" in body else body[:300]
                if e.code == 404 and "/xml/" in url:
                    acc = url.rstrip("/").rsplit("/", 1)[-1]
                    raise ValueError(f"{acc} was not found at ENA: check the accession "
                                     "(or it may not be public yet)") from None
                raise ValueError(f"HTTP {e.code} for {url}: {msg}") from None
            if attempt == retries - 1:
                raise
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(2 ** attempt)
    raise RuntimeError("unreachable")


def _count(result: str, project: str) -> int | None:
    """How many records ENA says there are (to detect cut-off listings); None if unknown."""
    q = urllib.parse.urlencode({"result": result, "query": f"study_accession={project}"})
    try:
        return int(_get(f"{PORTAL}/count?{q}").split()[-1])
    except Exception:
        return None


def list_records(project: str) -> list[dict]:
    """One dict per run: run/experiment/sample accessions. Falls back to sample search
    for projects whose samples have no runs."""
    fields = "run_accession,experiment_accession,sample_accession,secondary_sample_accession"
    q = urllib.parse.urlencode({"accession": project, "result": "read_run",
                                "fields": fields, "format": "tsv", "limit": 0})
    expected = _count("read_run", project)
    for attempt in range(3):
        rows = list(csv.DictReader(io.StringIO(_get(f"{PORTAL}/filereport?{q}")), delimiter="\t"))
        if expected is None or len(rows) >= expected:
            break
        time.sleep(5 * (attempt + 1))  # ENA occasionally returns a cut-off list without an error
    else:
        raise RuntimeError(f"ENA returned only {len(rows)} of {expected} runs for {project}, "
                           "three times. ENA may be having problems; try again later.")
    if rows:
        return rows
    q = urllib.parse.urlencode({"result": "sample", "query": f'study_accession="{project}"',
                                "fields": "sample_accession,secondary_sample_accession",
                                "format": "tsv", "limit": 0})
    return list(csv.DictReader(io.StringIO(_get(f"{PORTAL}/search?{q}")), delimiter="\t"))


def _fetch_xml(accessions: list[str], outdir: Path, refresh: bool) -> None:
    outdir.mkdir(parents=True, exist_ok=True)
    todo = [a for a in accessions if refresh or not (outdir / f"{a}.xml").exists()]
    for i in range(0, len(todo), BATCH):
        chunk = todo[i:i + BATCH]
        if len(chunk) == 1:
            (outdir / f"{chunk[0]}.xml").write_text(_get(f"{BROWSER_XML}/{chunk[0]}"), encoding="utf-8")
            continue
        # The batch endpoint returns one *_SET; split it back into one file per accession.
        from xml.etree import ElementTree as ET
        root = ET.fromstring(_get(f"{BROWSER_XML}/{','.join(chunk)}"))
        for el in root:
            acc = el.get("accession")
            ids = {acc} | {e.text for e in el.iter() if e.tag in ("PRIMARY_ID", "SECONDARY_ID", "EXTERNAL_ID")}
            for a in chunk:
                if a in ids:
                    wrapper = ET.Element(root.tag)
                    wrapper.append(el)
                    (outdir / f"{a}.xml").write_text(ET.tostring(wrapper, encoding="unicode"), encoding="utf-8")


def fetch_project(project: str, cache: Path, refresh: bool = False) -> dict:
    """Download everything; returns a manifest {project, samples: {sample_acc: {...}}}.
    A rerun uses the saved manifest and XML and needs no internet; --refresh asks ENA again."""
    xml_dir = cache / "xml"
    saved = cache / "manifest.json"
    if saved.exists() and not refresh:
        manifest = json.loads(saved.read_text(encoding="utf-8"))
        accs = [project] + [a for acc, s in manifest["samples"].items()
                            for a in [acc] + s["experiments"] + s["runs"]]
        if all((xml_dir / f"{a}.xml").exists() for a in accs):
            return manifest
    records = list_records(project)
    samples: dict[str, dict] = {}
    for r in records:
        s = samples.setdefault(r["sample_accession"], {
            "secondary_sample_accession": r.get("secondary_sample_accession", ""),
            "experiments": [], "runs": []})
        for key, col in (("experiments", "experiment_accession"), ("runs", "run_accession")):
            if r.get(col) and r[col] not in s[key]:
                s[key].append(r[col])

    _fetch_xml([project], xml_dir, refresh)
    _fetch_xml(sorted(samples), xml_dir, refresh)
    _fetch_xml(sorted({e for s in samples.values() for e in s["experiments"]}), xml_dir, refresh)
    _fetch_xml(sorted({r for s in samples.values() for r in s["runs"]}), xml_dir, refresh)
    return {"project": project, "samples": samples}
