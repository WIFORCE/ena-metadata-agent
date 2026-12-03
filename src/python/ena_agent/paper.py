"""Paper agent (retrieval part, no LLM): find the publication that describes an ENA project and
pull its Methods text, so the LLM agents can use it as extra context.

Finding:  1) PubMed IDs the submitter linked in the project XML, then
          2) Europe PMC full-text search for the project/study accession.
          The earliest open-access paper wins: later hits are often papers that *re-use* the
          data and describe different experiments.
Fetching: NCBI efetch (db=pmc) returns the open-access article as JATS XML.
          (Europe PMC's fullTextXML endpoint was returning an HTML page when this was written.)

User-supplied papers (for paywalled ones, or to override the search), via get_paper(ref=...):
  PMC1234567 | 12345678 (PMID) | 10.xxxx/... (DOI) -> resolved through Europe PMC
  path to a .pdf (needs the optional `pypdf` package), .txt/.md (e.g. pasted Methods), or JATS .xml

Everything is cached under <out>/<project>/paper/. Needs internet; the LLM stays local.
"""
from __future__ import annotations

import json
import re
import urllib.parse
from pathlib import Path
from xml.etree import ElementTree as ET

from .fetch import _get

EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
METHODS_TITLE = re.compile(r"method|material|experimental procedure|plant growth|growth condition", re.I)
MAX_CHARS = 15000


def _epmc(query: str) -> list[dict]:
    q = urllib.parse.urlencode({"query": query, "format": "json", "resultType": "lite", "pageSize": 25})
    return json.loads(_get(f"{EPMC}?{q}"))["resultList"]["result"]


def find(project_el: ET.Element | None, accessions: list[str]) -> tuple[list[dict], list[dict]]:
    """-> (usable open-access papers best first, papers found but without open full text)."""
    found: list[dict] = []
    if project_el is not None:
        for x in project_el.iter("XREF_LINK"):
            if (x.findtext("DB") or "").upper() == "PUBMED" and x.findtext("ID"):
                for r in _epmc(f"EXT_ID:{x.findtext('ID')} AND SRC:MED"):
                    found.append({**r, "how": "linked from ENA project"})
    hits = _epmc(" OR ".join(f'"{a}"' for a in accessions if a))
    for r in sorted(hits, key=lambda r: (r.get("pubYear") or "9999")):
        found.append({**r, "how": f"Europe PMC search for {' / '.join(a for a in accessions if a)}"})
    out, closed, seen = [], [], set()
    for r in found:
        key = r.get("pmcid") or r.get("pmid") or r.get("doi")
        if key in seen:
            continue
        seen.add(key)
        info = {"pmcid": r.get("pmcid"), "pmid": r.get("pmid"), "doi": r.get("doi"),
                "title": r.get("title"), "year": r.get("pubYear"), "how": r["how"]}
        (out if r.get("pmcid") and r.get("isOpenAccess") == "Y" else closed).append(info)
    return out, closed


def _text(e: ET.Element) -> str:
    return " ".join("".join(e.itertext()).split())


def fetch_methods(pmcid: str, cache_dir: Path, accessions: list[str]) -> dict:
    cache_dir.mkdir(parents=True, exist_ok=True)
    xml_path = cache_dir / f"{pmcid}.xml"
    if not xml_path.exists():
        q = urllib.parse.urlencode({"db": "pmc", "id": pmcid.removeprefix("PMC"), "rettype": "xml"})
        xml_path.write_text(_get(f"{EFETCH}?{q}"), encoding="utf-8")
    return {**parse_jats(xml_path, accessions), "pmcid": pmcid}


def parse_jats(xml_path: Path, accessions: list[str]) -> dict:
    root = ET.parse(xml_path).getroot()
    title = _text(root.find(".//article-title")) if root.find(".//article-title") is not None else ""
    abstract = _text(root.find(".//abstract")) if root.find(".//abstract") is not None else ""

    methods = []
    body = root.find(".//body")
    if body is not None:
        for sec in body.findall("sec"):  # top-level sections only; subsections come along
            if "method" in (sec.get("sec-type") or "") or METHODS_TITLE.search(sec.findtext("title") or ""):
                for sub in sec.findall("sec") or [sec]:
                    methods.append(f"## {sub.findtext('title') or ''}\n" +
                                   _text(sub).removeprefix(sub.findtext("title") or "").strip())
    full = _text(root)
    mentions = [full[max(0, m.start() - 250):m.end() + 50]
                for a in accessions if a for m in re.finditer(re.escape(a), full)]
    return {"pmcid": None, "title": title, "abstract": abstract,
            "methods": "\n\n".join(methods), "accession_mentions": mentions}


# ------------------------------------------------------------------ user-supplied papers
_METHODS_START = re.compile(r"^\s*(?:\d+\.?\s*)?(materials?\s+and\s+methods|methods|experimental\s+procedures"
                            r"|online\s+methods|star\s*★?\s*methods)\s*$", re.I | re.M)
_METHODS_END = re.compile(r"^\s*(?:\d+\.?\s*)?(results|discussion|references|acknowledg\w*|literature cited)\s*$",
                          re.I | re.M)


def _text_from_file(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise RuntimeError("Reading PDFs needs the 'pypdf' package (pip install pypdf), "
                               "or paste the Methods text instead.") from None
        return "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
    return path.read_text(encoding="utf-8", errors="replace")


def load_user_file(path: Path, accessions: list[str]) -> dict:
    """A paper the user supplied as a file. JATS XML is parsed properly; for PDF/text the
    Methods section is cut out by its heading when one can be found, otherwise the whole text."""
    if path.suffix.lower() == ".xml":
        return {**parse_jats(path, accessions), "source": str(path)}
    text = _text_from_file(path)
    start = _METHODS_START.search(text)
    methods = text
    if start:
        end = _METHODS_END.search(text, start.end())
        methods = text[start.end():end.start() if end else None]
    flat = " ".join(text.split())
    mentions = [flat[max(0, m.start() - 250):m.end() + 50]
                for a in accessions if a for m in re.finditer(re.escape(a), flat)]
    first_line = next((l.strip() for l in text.splitlines() if l.strip()), path.name)
    return {"pmcid": None, "title": first_line[:200], "abstract": "",
            "methods": " ".join(methods.split()), "accession_mentions": mentions, "source": str(path)}


def resolve(ref: str) -> tuple[list[dict], list[dict]]:
    """PMCID / PMID / DOI -> (open-access, closed) like find()."""
    ref = ref.strip()
    if re.fullmatch(r"PMC\d+", ref, re.I):
        return [{"pmcid": ref.upper(), "how": "given by user"}], []
    if re.fullmatch(r"\d{4,9}", ref):
        query = f"EXT_ID:{ref} AND SRC:MED"
    elif re.search(r"10\.\d{4,9}/\S+", ref):
        query = f'DOI:"{re.search(r"10[.][0-9]{4,9}/[^ ]+", ref).group(0)}"'
    else:
        raise ValueError(f"Not a PMCID, PMID, DOI or existing file: {ref!r}")
    out, closed = [], []
    for r in _epmc(query)[:1]:
        info = {"pmcid": r.get("pmcid"), "pmid": r.get("pmid"), "doi": r.get("doi"),
                "title": r.get("title"), "how": "given by user"}
        (out if r.get("pmcid") and r.get("isOpenAccess") == "Y" else closed).append(info)
    return out, closed


def get_paper(ref: str | None, project_el, accessions: list[str], cache_dir: Path):
    """-> (paper dict or None, report lines). ref: None = search automatically."""
    notes: list[str] = []
    if ref and Path(ref).expanduser().is_file():
        p = load_user_file(Path(ref).expanduser(), accessions)
        notes.append(f"Paper used: {p['title']} (file supplied by user: {p['source']})")
        if not p["accession_mentions"]:
            notes.append("  note: the supplied paper does not mention the project accession; "
                         "check it describes this dataset")
        return p, notes
    usable, closed = resolve(ref) if ref else find(project_el, accessions)
    for c in closed:
        notes.append(f"Paper found but no open full text: {c.get('title')} (PMID {c.get('pmid')}, "
                     f"DOI {c.get('doi')}; {c['how']}). Supply it as a PDF/text file to use it.")
    if not usable:
        return None, notes
    p = fetch_methods(usable[0]["pmcid"], cache_dir, accessions)
    notes.append(f"Paper used: {p['title']} ({usable[0]['pmcid']}; {usable[0]['how']})")
    return p, notes


def as_context(paper: dict) -> str:
    """Text handed to the LLM agents, capped in length."""
    parts = [f"Title: {paper['title']}"]
    if paper["accession_mentions"]:
        parts.append("Where the paper cites this ENA project: " + " | ".join(paper["accession_mentions"]))
    parts.append(f"Abstract: {paper['abstract']}")
    parts.append(f"Methods:\n{paper['methods']}")
    return "\n\n".join(parts)[:MAX_CHARS]
