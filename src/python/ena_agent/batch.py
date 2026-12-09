"""Read a list of projects to run: one line per ENA project accession.

Accepted files (UTF-8, or Windows Excel encodings):
  - plain text, one accession per line;
  - CSV / TSV with columns  accession, paper, paper_file   (header optional; comma, semicolon
    or tab, so CSVs saved by Excel in any locale work).

  accession   ENA project or study accession: PRJEB47885, ERP132204, ...
  paper       PMCID, PMID or DOI of the published paper (optional). Empty: search
              automatically. "none": do not use a paper.
  paper_file  a local PDF / text / JATS XML file, for papers not (openly) online (optional).
              Relative paths are relative to the list file's folder. Wins over `paper`.

Lines that are empty or start with # are ignored. Every line is checked before anything runs,
and all problems are reported together, with line numbers.
"""
from __future__ import annotations

import csv
import io
import re
from pathlib import Path

ACCESSION = re.compile(r"^(PRJ[EDN][A-Z]\d+|[EDS]RP\d+)$", re.I)
PAPER_REF = re.compile(r"^(PMC\d+|\d{4,9}|(https?://(dx\.)?doi\.org/|doi:\s*)?10\.\d{4,9}/\S+)$", re.I)
PAPER_SUFFIXES = {".pdf", ".txt", ".md", ".xml"}
NO_PAPER = {"none", "no", "-", "n/a", "na", "no paper"}

# Header names people use -> our column.
_HEADERS = {
    "accession": "accession", "project": "accession", "project_accession": "accession",
    "study": "accession", "study_accession": "accession", "ena_accession": "accession", "bioproject": "accession",
    "paper": "paper", "publication": "paper", "doi": "paper", "pmid": "paper", "pmcid": "paper",
    "paper_doi": "paper", "paper_id": "paper", "reference": "paper",
    "paper_file": "paper_file", "file": "paper_file", "pdf": "paper_file", "local_paper": "paper_file",
    "paper_path": "paper_file", "path": "paper_file", "local_file": "paper_file", "manuscript": "paper_file",
}


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def _key(h: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", h.strip().lower()).strip("_")


def read_list(path: str | Path) -> tuple[list[dict], list[str]]:
    """-> (projects, problems). Each project: {accession, paper_mode (auto|ref|file|none),
    paper_ref, paper_file, line}. The dicts match the GUI's project format."""
    path = Path(path).expanduser()
    if not path.is_file():
        return [], [f"List file not found: {path}"]
    text = _decode(path.read_bytes())
    lines = [(n, l) for n, l in enumerate(text.splitlines(), 1) if l.strip() and not l.lstrip().startswith("#")]
    if not lines:
        return [], [f"{path.name}: no accessions found"]
    body = "\n".join(l for _, l in lines)
    try:
        delim = csv.Sniffer().sniff(body[:4096], delimiters=",;\t").delimiter
    except csv.Error:
        delim = ","  # a single column: any delimiter works
    rows = list(csv.reader(io.StringIO(body), delimiter=delim))

    # Header row? (first cell is not an accession, and names a known column)
    columns = ["accession", "paper", "paper_file"]
    first = [_key(c) for c in rows[0]]
    if rows and not ACCESSION.match(rows[0][0].strip()) and any(c in _HEADERS for c in first):
        columns = [_HEADERS.get(c, c) for c in first]
        if "accession" not in columns:
            return [], [f"{path.name}: the header has no accession column (found: {', '.join(rows[0])})"]
        rows, lines = rows[1:], lines[1:]

    projects, problems, seen = [], [], {}
    for (n, _), row in zip(lines, rows):
        cell = {c: (row[i].strip() if i < len(row) else "") for i, c in enumerate(columns)}
        acc, ref, file_ = cell.get("accession", "").upper(), cell.get("paper", ""), cell.get("paper_file", "")
        where = f"line {n}"
        if not acc:
            problems.append(f"{where}: no accession")
            continue
        if not ACCESSION.match(acc):
            problems.append(f"{where}: '{cell.get('accession', '')}' is not an ENA project accession "
                            "(e.g. PRJEB47885 or ERP132204)")
            continue
        if acc in seen:
            problems.append(f"{where}: {acc} is already on line {seen[acc]}")
            continue
        # A file path typed into the paper column is a file.
        if ref and not file_ and Path(ref).suffix.lower() in PAPER_SUFFIXES:
            ref, file_ = "", ref
        p = {"accession": acc, "paper_mode": "auto", "paper_ref": "", "paper_file": "", "line": n}
        if file_:
            f = Path(file_).expanduser()
            f = f if f.is_absolute() else (path.parent / f)
            if not f.is_file():
                problems.append(f"{where}: paper file not found: {f}")
                continue
            if f.suffix.lower() not in PAPER_SUFFIXES:
                problems.append(f"{where}: paper file must be .pdf, .txt, .md or .xml: {f.name}")
                continue
            p.update(paper_mode="file", paper_file=str(f.resolve()), paper_ref=ref)
        elif ref.lower() in NO_PAPER:
            p["paper_mode"] = "none"
        elif ref:
            if not PAPER_REF.match(ref):
                problems.append(f"{where}: '{ref}' is not a PMCID (PMC1234567), PMID (12345678) or DOI (10.xxxx/...)")
                continue
            p.update(paper_mode="ref", paper_ref=ref)
        seen[acc] = n
        projects.append(p)
    return projects, problems
