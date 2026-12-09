# ena-metadata-agent

Collects the XML for an ENA project and all of its samples, experiments and runs, then writes
**one TSV line per sample**: the accessions, every field from the XML, and a standardised set of
experimental variables taken from the free text by a local LLM through Ollama. Alongside the
TSV it writes a `design.txt` that spells out the experimental design, and a
`<project>_to_check.tsv` listing the values a person should check.

## Repository layout

Set up from the [WIFORCE project-template](https://github.com/WIFORCE/project-template).

| Path | What |
|---|---|
| `src/python/` | the application: the `ena_agent` package, the GUI launcher (`ena_gui.py`), Windows scripts (`run_gui.bat`, `build_exe.bat`, `START_HERE.txt`), `examples/projects.csv` (an example project list), and `eval/` (answer keys and scoring) |
| `doc/dataset_description.yml` | project metadata, following the template (field guide: `doc/dataset_description.txt`) |
| `pixi.toml` | optional pixi environment (Python ≥3.10 + pypdf) |
| `LICENSE` | PolyForm Noncommercial 1.0.0, for the code |
| `LICENSE-docs` | CC-BY-NC-SA-4.0, for the documentation |

**All commands below are run from `src/python/`**, and results go to `src/python/out/`, which git
ignores:

```bash
git clone https://github.com/WIFORCE/ena-metadata-agent.git
cd ena-metadata-agent/src/python
python3 -m ena_agent.pipeline PRJEB47885 --model ministral-3:8b
# -> out/PRJEB47885/PRJEB47885_samples.tsv
# -> out/PRJEB47885/design.txt
```

Needs only Python ≥3.10 (standard library) and a running Ollama (`OLLAMA_URL`, default
`http://localhost:11434`). It works on macOS, Linux and Windows.

**Windows:** install Python from python.org and Ollama for Windows, then run
`ollama pull ministral-3:8b`. In PowerShell, from the `src\python` folder:

```powershell
py -m ena_agent.pipeline PRJEB47885
```

All files are written as UTF-8. To open the TSV in Excel, use Data → From Text/CSV and pick
UTF-8, otherwise characters like `m²` display wrongly. pandas and R read it fine.

## Which model?

The default is **`ministral-3:8b`** (about 6 GB; needs a recent Ollama). In tests on three projects
it scored the same as or slightly better than `qwen3:8b`, and when unsure it left cells blank
rather than guessing. `qwen3:8b` works too, and the GUI selects it if ministral is not installed.
The differences were small (2–3 points); reviewing the columns matters more than the model.
`qwen3:4b` is about twice as fast but misses more columns. If you use it, review the columns.

## Command line (macOS / Linux / Windows, no GUI)

Run from `src/python/`. Results go to `out/<project>/`, and progress is printed to the terminal.

```bash
python3 -m ena_agent.pipeline PRJEB47885 --model ministral-3:8b
python3 -m ena_agent.pipeline --help          # all options
```

| Option | What it does |
|---|---|
| `--list projects.csv` | run every project in a list file (below) instead of one accession |
| `--model ministral-3:8b` | model for extraction (default `ministral-3:8b`; any Ollama model works) |
| `--schema-model qwen3:14b` | a different model just for the schema step (and coverage check) |
| `--out results` | output folder (default `out`) |
| `--paper <PMCID \| PMID \| DOI \| file>` | use this paper; a file can be `.pdf` (needs `pip install pypdf`), `.txt` or JATS `.xml` |
| `--no-paper` | do not look for a paper |
| `--redo-schema` | ignore the saved `schema.json` and choose the columns again |
| `--redo-extract` | redo every sample (e.g. after changing the model) |
| `--refresh` | ask ENA again (new samples added to the project, updated records); otherwise reruns use the saved records and need no internet |
| `--no-coverage-check` | skip the missing-variable check |
| `--review-schema` | stop after choosing the columns so you can review `schema.json` (see below) |
| `--backend openai --llm-url http://localhost:1234` | LM Studio / llama.cpp / vLLM instead of Ollama |

Several projects: put them in a list (see [Project lists](#project-lists-one-project-per-line)):

```bash
python3 -m ena_agent.pipeline --list projects.csv --model ministral-3:8b
```

Long runs:

```bash
nohup python3 -m ena_agent.pipeline PRJEB47885 > PRJEB47885.log 2>&1 &   # keeps running after logout
tail -f PRJEB47885.log                                                    # watch progress
caffeinate -i python3 -m ena_agent.pipeline PRJEB47885                    # macOS: stop the Mac sleeping
```

**Reviewing the columns (optional):** with `--review-schema` the run stops (exit code 3) right
after the model has chosen the columns, before the slow per-sample step, and lists them. Edit
`out/<project>/schema.json`: add a missing condition, delete a duplicate, fix a unit, or move a
variable between `factors` (differ between samples) and `constants` (same for all). Then run the
same command again to continue. If the coverage check later adds columns, it stops once more
so you can review just those. For tidy ENA records you can leave it off. For messy ones it is
the most effective step there is: in a test, a two-minute review took qwen3:4b from 64% to 98%.

**Stopping and resuming:** stop with Ctrl+C (or *Stop* in the GUI) and run the same command again.
Downloaded records, the paper, the schema and every finished sample are kept, so only the
sample that was in progress is redone. Results start over only with `--redo-schema` /
`--redo-extract`, a different `--out` folder, or an edited `schema.json`.

**Python on macOS:** the built-in `/usr/bin/python3` is 3.9; install a current one with
`brew install python` or from python.org. The command line does not need tkinter, so Homebrew's
Python is fine here (the GUI needs the python.org build).

**Timeouts:** each model request may take up to 15 minutes (`timeout` in `ena_agent/llm.py`).
On a CPU-only machine (`ollama ps` shows `100% CPU`) the schema step can take longer; raise it
to `3600` there.

## Project lists (one project per line)

To run many projects, give a list file: `--list projects.csv` on the command line, or
*Import list…* in the GUI. It can be a plain text file with one accession per line, or a CSV
(e.g. saved from Excel) with up to three columns:

| Column | What | Example |
|---|---|---|
| `accession` | ENA project or study accession (required) | `PRJEB47885`, `ERP132204` |
| `paper` | the published paper: PMCID, PMID or DOI. Empty: search automatically. `none`: use no paper | `PMC9324965`, `35861054`, `10.1111/nph.18115` |
| `paper_file` | a local PDF / text / JATS XML, for a paper that is not (openly) online yet. Relative paths are relative to the list's folder. Used instead of `paper` | `papers/manuscript.pdf` |

```csv
accession,paper,paper_file
PRJEB47885,PMC9324965,
PRJEB26894,,papers/manuscript_draft.pdf
PRJEB104117,none,
PRJEB12345,,
```

- The header row is optional (without one the columns are taken in this order). Commas,
  semicolons (Excel in Swedish/European settings) and tabs all work; lines starting with `#`
  are ignored. See `src/python/examples/projects.csv`.
- The whole list is checked before anything runs: unknown accession formats, a paper that is
  not a PMCID/PMID/DOI, missing files and duplicates are all reported at once with their line
  numbers.
- Projects run one after another. If one fails (e.g. ENA is down, a wrong accession), the
  error is reported and the rest still run. At the end, `out/list_summary.tsv` lists each
  project as `done`, `waiting for review` or `error`, with the path to its results table.
- Running the same list again resumes: finished projects are reused, not redone.
- In the GUI, *Save list…* writes the current project list as such a CSV.

## Desktop app (GUI)

```bash
python3 -m ena_agent.gui        # or on Windows: double-click run_gui.bat
```

1. **Local LLM**: pick the server and model. It checks the server and lists the installed models.
   - `ollama`: any Ollama model (default `http://localhost:11434`).
   - `openai`: any OpenAI-compatible local server: LM Studio (`http://localhost:1234`), llama.cpp server (`http://localhost:8080`), vLLM, Jan…
2. **Projects**: add one or more accessions, or *Import list…* a CSV (see [Project lists](#project-lists-one-project-per-line)). Each can have a paper:
   - found automatically (open access only);
   - a PMCID/PMID/DOI;
   - a **file** (PDF / text / JATS XML), for paywalled papers you downloaded yourself;
   - **pasted Methods text**;
   - or none.
3. **Output folder**, options to redo the schema/extraction, and **"Review the columns before
   extracting"**. When that is ticked, a window shows the columns the model chose before the
   slow step. You can add, edit, delete, or switch a column between factor and constant, then
   press *Continue* (or *Skip this project* to come back to it later).
4. **Run**. Then *Results table*, *Design summary*, *Edit schema* (fix the schema, then rerun with *Redo extraction*), and *Folder*.

Settings and the project list are remembered in `~/.ena_metadata_agent.json`.

**A single `.exe` (no Python needed on the target PC):** on a Windows machine with Python 3.10+,
run `build_exe.bat` once. It produces `dist\ENA-Metadata-Agent.exe`, which you can copy anywhere.
Users still need Ollama (or another local LLM server) with a model installed; the model is
far too large to bundle. Unsigned `.exe` files may trigger a SmartScreen warning ("More info" → "Run anyway").

Command-line equivalents: `--backend openai --llm-url http://localhost:1234`, and
`--paper <PMCID | PMID | DOI | file.pdf/.txt/.xml>`.

## Pipeline

| # | Stage | LLM? | What it does |
|---|---|---|---|
| 1 | Fetcher `fetch.py` | – | Lists samples/experiments/runs from the ENA Portal API and downloads their XML into `out/<project>/xml/` (cached). It recognises ENA's error responses rather than saving them as data. |
| 2 | Parser `flatten.py` | – | Flattens every XML record into `key: value`. `*_ATTRIBUTE` tag/value pairs become `attr_<tag>`. |
| 3 | Shared/varying split `vary.py` | – | Many submitters paste the same protocol into every sample and change a few words. This step finds the text that is **identical in all samples** (`shared_text.txt`) and, per sample, the part that **varies** (e.g. `Col-0_D_rep1 …`). |
| 4 | Paper `paper.py` | – | Finds the publication through the ENA project's PubMed link or a Europe PMC search for the accession. If it is open access, it downloads the full text from NCBI and keeps the Methods (`paper/context.txt`). Turn this off with `--no-paper`; force one with `--pmcid`. |
| 5 | Schema agent | once | Decides **factors** (differ between samples, read from the varying text) and **constants** (same for all, read from the shared/project/paper text), with fixed units. Saved to `schema.json`, which you can **review and edit**. It is reused on reruns. |
| 6 | Constants agent | once | Fills the constants. ENA text wins over the paper, and it lists discrepancies (e.g. ENA "1?" vs paper "1×"). |
| 7 | Factor agent | per sample | Fills the factors from the sample's **varying text only**, with the other samples' text shown for contrast. That way "D" next to "L3h"/"L24h" reads as dark. |
| 8 | Verifier `agents.verify` | – | Converts units in code, checks that each evidence quote occurs in the source, and records where each value came from. |
| 8b | Coverage check `coverage.py` | once at most | Lists every number with a unit in the ENA text ("8 h photoperiod", "5 degrees Celsius", "1% sucrose") that no extracted value accounts for. If there are any, the schema agent gets **one** round to add the missing variables (existing ones are never changed), and stages 6–7 rerun. Anything still uncovered is listed in `design.txt`. Runs once per schema; skip it with `--no-coverage-check`. |
| 9 | Design check `design.py` | – | Groups samples by factor values: "2 genotype × 3 light × 3 replicates, balanced". Factors with a single value, or fully determined by another factor (control/cold follows 0 h vs >0 h), are listed separately instead of inflating the design. It flags unbalanced groups, empty combinations, and duplicate replicate numbers (which usually mean a factor was missed). |
| 10 | Check list `review.py` | – | Writes `<project>_to_check.tsv`: everything a person should look at, by priority, each with the reason in plain words, the model's quote, and the sample's own text, plus empty `correct_value` / `checked_by` columns to fill in. See below. |

LLM results are cached per sample in `extractions/` and redone automatically if `schema.json` changes.

## Output columns

1. accessions: sample, secondary sample, project, experiment(s), run(s)
2. core ENA fields: organism, taxon, title, description, library strategy/source/selection/layout, platform, instrument
3. **factors**, then **constants** (from `schema.json`)
4. `llm_provenance`: where each value came from: `sample`, `shared`, `project`, `paper`, or `inferred` (not literally in the text, e.g. 0 h for a dark-grown sample)
5. `llm_flags`: needs a human: `evidence_not_in_source`, `inferred_value_not_in_sample_text`, `cannot_convert_…`, `design:…`
6. `text_issues`: damaged characters in the ENA text (e.g. `1? Murashige`, where ½ or × was lost)
7. every other flattened XML field, prefixed `sample_` / `experiment_` / `run_`

## The check list (`<project>_to_check.tsv`)

One line per item a person should check (GUI: *To check*). Findings repeated for every sample are
collapsed into one `(all samples)` line. Priorities:

| Priority | What | Examples |
|---|---|---|
| 1 high | probably wrong | the model's quote is not in the text; a number that appears nowhere in this sample's text; a unit that cannot be converted; design problems (unequal groups, repeated replicate numbers) |
| 2 medium | plausible but not stated | values the model **inferred** (0 h, "control"); a per-sample value found **only in the project description**, not the sample's own text (typical error: a control sample given the treatment temperature); numbers no column captures; ENA vs paper disagreements |
| 3 low | worth a glance | damaged characters (`1?`); constants not found anywhere; a "factor" with the same value in every sample |

In tests it listed every wrong value that a cell-level check can catch, in lists of 8–10 items.
It cannot catch a **badly defined or missing column**, because every value can be "right" for a
wrong definition; that is what the column review is for. The models do not report their own
confidence: small models are poor judges of that, so every signal here is checked in code.

## Evaluation

`eval/gold/*.tsv` are hand-checked answer keys (PRJEB26894, PRJEB47885, PRJEB104117; for
PRJEB104117 the growth system of the 29 Col-0 soil samples is taken from their sample names,
because their descriptions do not state it). `eval/score.py` scores a run against one:

```bash
python3 eval/score.py out/PRJEB47885/PRJEB47885_samples.tsv eval/gold/PRJEB47885.tsv
```

It reports accuracy per concept, which output column it matched (the LLM picks its own column
names), how many wrong cells were caught by a flag or an `inferred` mark, and how many correct
cells were flagged anyway (noise). Add a project by writing a gold TSV for it.

## Known limitations

- Small models still make judgement errors. Spot-check controls and `inferred` values.
- **The schema decides most of the accuracy, and it varies between models and runs.** In a
  test on two projects, fresh runs of qwen3:8b and ministral-3:8b scored 78–90%, and the misses
  were nearly all *missing columns* (ecotype, dark-growth duration), not wrong values. Reviewing
  `schema.json` (GUI: *Edit schema*) and rerunning with *Redo extraction* is the single most
  effective step; with a reviewed schema the same model reached 100%.
- The paper can describe more experiments than the dataset. It is used only for constants and as context, never for per-sample factors. Its values are labelled `paper`.
- Ranges ("5–10 plants") get cut down to one number unless you make that variable `"type": "string"` in `schema.json`.

## Licence

Free for any non-commercial use (research, teaching, personal use, non-profit organisations);
not for commercial use.

- **Code** (everything under `src/`): [PolyForm Noncommercial 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0/), see `LICENSE`.
  Copyright 2026 Lizel Potgieter.
- **Documentation** (READMEs, `doc/`, example files): [CC-BY-NC-SA-4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/), see `LICENSE-docs`.
