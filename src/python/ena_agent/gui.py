"""Desktop GUI for the ENA metadata agent (tkinter, part of the Python standard library).

    python -m ena_agent.gui        (or double-click run_gui.bat / the built .exe on Windows)
"""
from __future__ import annotations

import csv
import json
import os
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
import traceback
from contextlib import redirect_stderr
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

from . import batch, llm, pipeline

SETTINGS = Path.home() / ".ena_metadata_agent.json"
ACCESSION = batch.ACCESSION


class Cancelled(BaseException):
    """BaseException so the pipeline's `except Exception` blocks do not swallow it."""


class _QueueWriter:
    def __init__(self, q: queue.Queue, cancel: threading.Event):
        self.q, self.cancel = q, cancel

    def write(self, s: str) -> int:
        if self.cancel.is_set():
            raise Cancelled()
        if s:
            self.q.put(("log", s))
        return len(s)

    def flush(self) -> None:
        pass


def open_path(path: Path) -> None:
    if not path.exists():
        messagebox.showinfo("Not found", f"{path}\ndoes not exist yet. Run the project first.")
        return
    if sys.platform.startswith("win"):
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
        except OSError:  # e.g. no program associated with .json
            subprocess.Popen(["notepad.exe", str(path)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


# ------------------------------------------------------------------------- add-project dialog
class ProjectDialog(tk.Toplevel):
    """Ask for an accession and an optional paper (ID/DOI, file, or pasted text)."""

    def __init__(self, parent, out_dir: Path, initial: dict | None = None):
        super().__init__(parent)
        self.title("Project")
        self.transient(parent)
        self.resizable(True, True)
        self.result: dict | None = None
        self.out_dir = out_dir
        init = initial or {}
        pad = {"padx": 8, "pady": 4}

        ttk.Label(self, text="ENA project accession").grid(row=0, column=0, sticky="w", **pad)
        self.acc = tk.StringVar(value=init.get("accession", ""))
        e = ttk.Entry(self, textvariable=self.acc, width=28)
        e.grid(row=0, column=1, sticky="w", **pad)
        ttk.Label(self, text="e.g. PRJEB47885", foreground="gray").grid(row=0, column=2, sticky="w")

        box = ttk.LabelFrame(self, text="Paper describing the experiment (optional)")
        box.grid(row=1, column=0, columnspan=3, sticky="nsew", padx=8, pady=8)
        self.mode = tk.StringVar(value=init.get("paper_mode", "auto"))
        self.ref = tk.StringVar(value=init.get("paper_ref", ""))
        self.file = tk.StringVar(value=init.get("paper_file", ""))
        modes = [("auto", "Find automatically (ENA link / Europe PMC, open-access papers only)"),
                 ("ref", "PMCID, PMID or DOI:"),
                 ("file", "File (PDF, text or JATS XML), e.g. a paywalled paper you downloaded:"),
                 ("text", "Paste the Methods section:"),
                 ("none", "No paper")]
        r = 0
        for value, label in modes:
            ttk.Radiobutton(box, text=label, value=value, variable=self.mode,
                            command=self._sync).grid(row=r, column=0, columnspan=2, sticky="w", padx=6, pady=2)
            r += 1
            if value == "ref":
                self.ref_entry = ttk.Entry(box, textvariable=self.ref, width=50)
                self.ref_entry.grid(row=r, column=0, columnspan=2, sticky="w", padx=26, pady=2)
                r += 1
            elif value == "file":
                self.file_entry = ttk.Entry(box, textvariable=self.file, width=50)
                self.file_entry.grid(row=r, column=0, sticky="w", padx=26, pady=2)
                self.file_btn = ttk.Button(box, text="Browse…", command=self._browse)
                self.file_btn.grid(row=r, column=1, sticky="w")
                r += 1
            elif value == "text":
                self.text = scrolledtext.ScrolledText(box, width=70, height=10, wrap="word")
                self.text.grid(row=r, column=0, columnspan=2, sticky="nsew", padx=26, pady=2)
                self.text.insert("1.0", init.get("paper_text", ""))
                box.rowconfigure(r, weight=1)
                r += 1
        box.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self.columnconfigure(1, weight=1)

        btns = ttk.Frame(self)
        btns.grid(row=2, column=0, columnspan=3, sticky="e", padx=8, pady=8)
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right", padx=4)
        ttk.Button(btns, text="OK", command=self._ok).pack(side="right")
        self._sync()
        e.focus_set()
        self.grab_set()

    def _sync(self):
        m = self.mode.get()
        self.ref_entry.configure(state="normal" if m == "ref" else "disabled")
        self.file_entry.configure(state="normal" if m == "file" else "disabled")
        self.file_btn.configure(state="normal" if m == "file" else "disabled")
        self.text.configure(state="normal" if m == "text" else "disabled")

    def _browse(self):
        f = filedialog.askopenfilename(parent=self, title="Paper file", filetypes=[
            ("Papers", "*.pdf *.txt *.md *.xml"), ("All files", "*.*")])
        if f:
            self.file.set(f)

    def _ok(self):
        acc = self.acc.get().strip().upper()
        if not ACCESSION.match(acc):
            messagebox.showerror("Accession", "Enter an ENA project accession like PRJEB47885 "
                                              "(or a study accession like ERP132204).", parent=self)
            return
        m = self.mode.get()
        res = {"accession": acc, "paper_mode": m, "paper_ref": self.ref.get().strip(),
               "paper_file": self.file.get().strip(), "paper_text": self.text.get("1.0", "end").strip()}
        if m == "ref" and not res["paper_ref"]:
            return messagebox.showerror("Paper", "Enter a PMCID, PMID or DOI.", parent=self)
        if m == "file" and not Path(res["paper_file"]).is_file():
            return messagebox.showerror("Paper", "Choose an existing file.", parent=self)
        if m == "text" and len(res["paper_text"]) < 50:
            return messagebox.showerror("Paper", "Paste the Methods text (at least a few sentences).", parent=self)
        self.result = res
        self.destroy()


def paper_label(p: dict) -> str:
    return {"auto": "find automatically", "none": "no paper",
            "ref": p.get("paper_ref", ""), "file": Path(p.get("paper_file", "")).name,
            "text": f"pasted text ({len(p.get('paper_text', ''))} chars)"}[p.get("paper_mode", "auto")]


# ------------------------------------------------------------------------- schema review
class VarDialog(tk.Toplevel):
    """Edit one column (variable) of the schema."""

    def __init__(self, parent, kind: str = "factor", var: dict | None = None):
        super().__init__(parent)
        self.title("Column")
        self.transient(parent)
        self.result: tuple[str, dict] | None = None
        v = var or {"name": "", "type": "string", "unit": None, "allowed_values": None, "description": ""}
        pad = {"padx": 8, "pady": 4}
        self.kind = tk.StringVar(value=kind)
        self.name = tk.StringVar(value=v["name"])
        self.vtype = tk.StringVar(value=v["type"])
        self.unit = tk.StringVar(value=v.get("unit") or "")
        self.allowed = tk.StringVar(value=", ".join(v.get("allowed_values") or []))
        rows = [("Kind", ttk.Combobox(self, textvariable=self.kind, state="readonly", width=12,
                                      values=["factor", "constant"]),
                 "factor = differs between samples; constant = same for all samples"),
                ("Name", ttk.Entry(self, textvariable=self.name, width=34),
                 "snake_case; numbers end with the unit, e.g. treatment_temperature_c"),
                ("Type", ttk.Combobox(self, textvariable=self.vtype, state="readonly", width=12,
                                      values=["string", "number"]), ""),
                ("Unit", ttk.Entry(self, textvariable=self.unit, width=20),
                 "numbers only, e.g. h, d, C, umol_m2_s, %"),
                ("Allowed values", ttk.Entry(self, textvariable=self.allowed, width=34),
                 "text factors only, comma-separated, e.g. control, cold")]
        for r, (label, widget, hint) in enumerate(rows):
            ttk.Label(self, text=label).grid(row=r, column=0, sticky="w", **pad)
            widget.grid(row=r, column=1, sticky="w", **pad)
            ttk.Label(self, text=hint, foreground="gray").grid(row=r, column=2, sticky="w", padx=4)
        ttk.Label(self, text="Description").grid(row=5, column=0, sticky="nw", **pad)
        self.desc = tk.Text(self, width=60, height=4, wrap="word")
        self.desc.grid(row=5, column=1, columnspan=2, sticky="we", **pad)
        self.desc.insert("1.0", v.get("description", ""))
        ttk.Label(self, text="Say what it is and, for factors, which value untreated/control samples take.\n"
                             "Do not write the value itself here.", foreground="gray"
                  ).grid(row=6, column=1, columnspan=2, sticky="w", padx=8)
        btns = ttk.Frame(self)
        btns.grid(row=7, column=0, columnspan=3, sticky="e", padx=8, pady=8)
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right", padx=4)
        ttk.Button(btns, text="OK", command=self._ok).pack(side="right")
        self.grab_set()

    def _ok(self):
        name = re.sub(r"[^0-9a-z_]+", "_", self.name.get().strip().lower()).strip("_")
        if not name:
            return messagebox.showerror("Column", "Enter a name.", parent=self)
        allowed = [a.strip() for a in self.allowed.get().split(",") if a.strip()]
        number = self.vtype.get() == "number"
        self.result = (self.kind.get(), {
            "name": name, "description": self.desc.get("1.0", "end").strip(), "type": self.vtype.get(),
            "unit": (self.unit.get().strip() or None) if number else None,
            "allowed_values": allowed if (allowed and not number and self.kind.get() == "factor") else None})
        self.destroy()


class SchemaDialog(tk.Toplevel):
    """Review the columns the model chose, before the per-sample extraction."""

    def __init__(self, parent, accession: str, schema_path: Path):
        super().__init__(parent)
        self.title(f"Review columns — {accession}")
        self.transient(parent)
        self.geometry("980x520")
        self.result = "cancel"
        self.path = schema_path
        self.raw = json.loads(schema_path.read_text(encoding="utf-8"))
        self.rows: list[tuple[str, dict]] = [("factor", v) for v in self.raw.get("factors", [])] + \
                                            [("constant", v) for v in self.raw.get("constants", [])]
        ttk.Label(self, wraplength=940, justify="left", text=(
            f"{accession}: these columns will be filled for every sample. Check that every condition "
            "of the experiment has a column (treatment, time, temperature, genotype, tissue, medium…), "
            "that nothing is duplicated, and that numbers have a unit.\n"
            "Factors differ between samples; constants are the same for all samples. "
            "Double-click a row to edit it.")).pack(fill="x", padx=10, pady=8)
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, padx=10)
        cols = (("kind", "Kind", 70), ("name", "Name", 220), ("type", "Type", 60), ("unit", "Unit", 80),
                ("allowed", "Allowed values", 160), ("desc", "Description", 320))
        self.tree = ttk.Treeview(body, columns=[c for c, _, _ in cols], show="headings")
        for c, label, w in cols:
            self.tree.heading(c, text=label)
            self.tree.column(c, width=w, anchor="w")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda e: self._edit())
        side = ttk.Frame(body)
        side.pack(side="left", fill="y", padx=6)
        for label, cmd in (("Add…", self._add), ("Edit…", self._edit), ("Delete", self._delete),
                           ("Factor ↔ constant", self._toggle)):
            ttk.Button(side, text=label, command=cmd, width=16).pack(pady=2)
        ttk.Button(side, text="Open folder", width=16,
                   command=lambda: open_path(schema_path.parent)).pack(pady=(16, 2))
        btns = ttk.Frame(self)
        btns.pack(fill="x", padx=10, pady=10)
        ttk.Button(btns, text="Continue  ▶", command=self._continue).pack(side="right")
        ttk.Button(btns, text="Skip this project", command=self.destroy).pack(side="right", padx=6)
        self._refresh()
        self.grab_set()

    def _refresh(self):
        self.tree.delete(*self.tree.get_children())
        for i, (kind, v) in enumerate(self.rows):
            self.tree.insert("", "end", iid=str(i), values=(
                kind, v["name"], v["type"], v.get("unit") or "", ", ".join(v.get("allowed_values") or []),
                " ".join(v.get("description", "").split())))

    def _sel(self) -> int | None:
        sel = self.tree.selection()
        return int(sel[0]) if sel else None

    def _add(self):
        d = VarDialog(self)
        self.wait_window(d)
        if d.result:
            self.rows.append(d.result)
            self._refresh()

    def _edit(self):
        i = self._sel()
        if i is None:
            return
        d = VarDialog(self, *self.rows[i])
        self.wait_window(d)
        if d.result:
            self.rows[i] = d.result
            self._refresh()

    def _delete(self):
        i = self._sel()
        if i is not None:
            del self.rows[i]
            self._refresh()

    def _toggle(self):
        i = self._sel()
        if i is not None:
            kind, v = self.rows[i]
            self.rows[i] = ("constant" if kind == "factor" else "factor", v)
            self._refresh()

    def _continue(self):
        names = [v["name"] for _, v in self.rows]
        dup = {n for n in names if names.count(n) > 1}
        if dup:
            return messagebox.showerror("Columns", f"Duplicate names: {', '.join(sorted(dup))}", parent=self)
        if not any(k == "factor" for k, _ in self.rows):
            if not messagebox.askyesno("Columns", "There are no factors (columns that differ between "
                                                  "samples). Continue anyway?", parent=self):
                return
        data = {**self.raw, "factors": [v for k, v in self.rows if k == "factor"],
                "constants": [v for k, v in self.rows if k == "constant"]}
        self.path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        self.result = "continue"
        self.destroy()


# ----------------------------------------------------------------------------------- main
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("ENA metadata agent")
        self.geometry("900x720")
        self.minsize(760, 560)
        self.q: queue.Queue = queue.Queue()
        self.cancel = threading.Event()
        self.worker: threading.Thread | None = None
        self.projects: list[dict] = []
        self.reviews: list[tuple[int, list[str]]] = []  # paused projects waiting for review
        self.reruns: list[tuple[int, list[str]]] = []   # reviewed, to run again
        self.reviewing = False
        s = self._load_settings()

        pad = {"padx": 10, "pady": 5}
        # LLM -------------------------------------------------------------------------------
        f = ttk.LabelFrame(self, text="1. Local LLM")
        f.pack(fill="x", **pad)
        self.backend = tk.StringVar(value=s.get("backend", "ollama"))
        self.url = tk.StringVar(value=s.get("url", llm.DEFAULT_URLS[self.backend.get()]))
        self.model = tk.StringVar(value=s.get("model", ""))
        ttk.Label(f, text="Server").grid(row=0, column=0, sticky="w", padx=6, pady=4)
        cb = ttk.Combobox(f, textvariable=self.backend, state="readonly", width=34,
                          values=["ollama", "openai"])
        cb.grid(row=0, column=1, sticky="w")
        cb.bind("<<ComboboxSelected>>", self._backend_changed)
        ttk.Label(f, text="ollama = Ollama;  openai = LM Studio, llama.cpp, vLLM, Jan…",
                  foreground="gray").grid(row=0, column=2, columnspan=2, sticky="w", padx=6)
        ttk.Label(f, text="URL").grid(row=1, column=0, sticky="w", padx=6, pady=4)
        ttk.Entry(f, textvariable=self.url, width=37).grid(row=1, column=1, sticky="w")
        ttk.Label(f, text="Model").grid(row=2, column=0, sticky="w", padx=6, pady=4)
        self.model_box = ttk.Combobox(f, textvariable=self.model, width=34)
        self.model_box.grid(row=2, column=1, sticky="w")
        ttk.Button(f, text="Check / refresh", command=self.refresh_models).grid(row=2, column=2, sticky="w", padx=6)
        self.status = ttk.Label(f, text="")
        self.status.grid(row=2, column=3, sticky="w")

        # Projects --------------------------------------------------------------------------
        f = ttk.LabelFrame(self, text="2. Projects")
        f.pack(fill="x", **pad)
        self.tree = ttk.Treeview(f, columns=("acc", "paper", "state"), show="headings", height=5)
        for col, label, w in (("acc", "Accession", 140), ("paper", "Paper", 420), ("state", "Status", 160)):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=w, anchor="w")
        self.tree.grid(row=0, column=0, rowspan=6, sticky="nsew", padx=6, pady=6)
        self.tree.bind("<Double-1>", lambda e: self.edit_project())
        f.columnconfigure(0, weight=1)
        for i, (label, cmd) in enumerate((("Add…", self.add_project), ("Edit…", self.edit_project),
                                          ("Remove", self.remove_project), ("Import list…", self.import_list),
                                          ("Save list…", self.save_list))):
            ttk.Button(f, text=label, command=cmd, width=12).grid(row=i, column=1, padx=6, pady=2, sticky="n")
        for p in s.get("projects", []):
            self._add_row(p)

        # Output + options --------------------------------------------------------------------
        f = ttk.LabelFrame(self, text="3. Output and options")
        f.pack(fill="x", **pad)
        default_out = Path.home() / "Documents" / "ENA-metadata"
        self.out = tk.StringVar(value=s.get("out", str(default_out)))
        ttk.Label(f, text="Output folder").grid(row=0, column=0, sticky="w", padx=6, pady=4)
        ttk.Entry(f, textvariable=self.out, width=60).grid(row=0, column=1, sticky="we")
        ttk.Button(f, text="Browse…", command=self._browse_out).grid(row=0, column=2, padx=6)
        f.columnconfigure(1, weight=1)
        opts = ttk.Frame(f)
        opts.grid(row=1, column=0, columnspan=3, sticky="w", padx=6, pady=4)
        self.redo_schema = tk.BooleanVar(value=False)
        self.redo_extract = tk.BooleanVar(value=False)
        self.refresh_xml = tk.BooleanVar(value=False)
        self.review = tk.BooleanVar(value=s.get("review", False))
        ttk.Checkbutton(opts, text="Redo schema (ignore saved schema.json)", variable=self.redo_schema).pack(side="left")
        ttk.Checkbutton(opts, text="Redo extraction", variable=self.redo_extract).pack(side="left", padx=12)
        ttk.Checkbutton(opts, text="Re-download XML", variable=self.refresh_xml).pack(side="left")
        ttk.Checkbutton(f, text="Review the columns before extracting (recommended for messy or "
                                "complicated projects)", variable=self.review
                        ).grid(row=2, column=0, columnspan=3, sticky="w", padx=6, pady=(0, 4))

        # Actions ---------------------------------------------------------------------------
        f = ttk.Frame(self)
        f.pack(fill="x", **pad)
        self.run_btn = ttk.Button(f, text="▶  Run", command=self.run)
        self.run_btn.pack(side="left")
        self.stop_btn = ttk.Button(f, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=6)
        ttk.Separator(f, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Label(f, text="Selected project:").pack(side="left")
        for label, name in (("Results table", "tsv"), ("To check", "check"), ("Design summary", "design"),
                            ("Edit schema", "schema"), ("Folder", "folder")):
            ttk.Button(f, text=label, command=lambda n=name: self.open_result(n)).pack(side="left", padx=3)

        self.progress = ttk.Progressbar(self, mode="determinate")
        self.progress.pack(fill="x", padx=10)
        self.log = scrolledtext.ScrolledText(self, height=14, wrap="word", font=("Consolas", 9)
                                             if sys.platform.startswith("win") else ("Menlo", 11))
        self.log.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        self.log.insert("end", "Add a project, pick a model, press Run.\n"
                               "Tip: tick 'Review the columns' to check the columns before the slow "
                               "extraction step.\n")

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._poll)
        self.after(200, self.refresh_models)

    # ---- settings
    def _load_settings(self) -> dict:
        try:
            return json.loads(SETTINGS.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_settings(self):
        data = {"backend": self.backend.get(), "url": self.url.get(), "model": self.model.get(),
                "out": self.out.get(), "projects": self.projects, "review": self.review.get()}
        try:
            SETTINGS.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _on_close(self):
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno("Running", "A run is in progress. Quit anyway?"):
                return
        self._save_settings()
        self.destroy()

    # ---- LLM
    def _backend_changed(self, _=None):
        self.url.set(llm.DEFAULT_URLS[self.backend.get()])
        self.refresh_models()

    def refresh_models(self):
        llm.configure(self.backend.get(), self.url.get().strip() or None)
        try:
            models = llm.list_models()
        except Exception:
            self.status.configure(text="● not reachable", foreground="#b00020")
            self.model_box["values"] = []
            hint = ("Start Ollama (it runs in the system tray) and pull a model, e.g.\n"
                    "    ollama pull ministral-3:8b" if self.backend.get() == "ollama" else
                    "Start your local server (e.g. LM Studio → Developer → Start server) and load a model.")
            self._log(f"\nLLM server not reachable at {self.url.get()}.\n{hint}\n")
            return
        self.status.configure(text=f"● running, {len(models)} models", foreground="#1b7f3b")
        self.model_box["values"] = models
        if models and self.model.get() not in models:
            pref = [m for m in ("ministral-3:8b", "qwen3:8b", "qwen3:14b") if m in models]  # tested best first
            self.model.set(pref[0] if pref else models[0])

    # ---- projects
    def _add_row(self, p: dict, state: str = ""):
        self.projects.append(p)
        self.tree.insert("", "end", iid=str(len(self.projects) - 1),
                         values=(p["accession"], paper_label(p), state))

    def _rebuild(self):
        self.tree.delete(*self.tree.get_children())
        ps, self.projects = self.projects, []
        for p in ps:
            self._add_row(p)

    def _selected(self) -> int | None:
        sel = self.tree.selection()
        if sel:
            return int(sel[0])
        return 0 if self.projects else None

    def add_project(self):
        d = ProjectDialog(self, Path(self.out.get()))
        self.wait_window(d)
        if d.result:
            self._add_row(d.result)
            self._save_settings()

    def edit_project(self):
        i = self._selected()
        if i is None:
            return
        d = ProjectDialog(self, Path(self.out.get()), self.projects[i])
        self.wait_window(d)
        if d.result:
            self.projects[i] = d.result
            self._rebuild()
            self._save_settings()

    def remove_project(self):
        i = self._selected()
        if i is not None:
            del self.projects[i]
            self._rebuild()
            self._save_settings()

    def import_list(self):
        """Add projects from a CSV/TSV/text list (accession, paper, paper_file)."""
        f = filedialog.askopenfilename(title="Project list", filetypes=[
            ("Lists", "*.csv *.tsv *.txt"), ("All files", "*.*")])
        if not f:
            return
        projects, problems = batch.read_list(f)
        if problems:
            msg = "\n".join(problems[:15]) + (f"\n… and {len(problems) - 15} more" if len(problems) > 15 else "")
            if not projects:
                return messagebox.showerror("Project list", msg)
            if not messagebox.askyesno("Project list", f"{msg}\n\nAdd the {len(projects)} project(s) "
                                                       "without problems anyway?"):
                return
        known = {p["accession"]: i for i, p in enumerate(self.projects)}
        added = updated = 0
        for p in projects:
            p = {k: v for k, v in p.items() if k != "line"}
            if p["accession"] in known:  # same project again: take the list's paper setting
                self.projects[known[p["accession"]]] = p
                updated += 1
            else:
                self.projects.append(p)
                added += 1
        self._rebuild()
        self._save_settings()
        self._log(f"\nImported {Path(f).name}: {added} added, {updated} updated.\n")

    def save_list(self):
        """Write the project list as a CSV that 'Import list' (and --list) can read."""
        if not self.projects:
            return messagebox.showinfo("Project list", "There are no projects to save.")
        f = filedialog.asksaveasfilename(title="Save project list", defaultextension=".csv",
                                         initialfile="projects.csv", filetypes=[("CSV", "*.csv")])
        if not f:
            return
        with open(f, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["accession", "paper", "paper_file"])
            for p in self.projects:
                mode = p.get("paper_mode", "auto")
                if mode == "text":  # pasted Methods are saved where the run reads them from
                    t = Path(self.out.get()) / p["accession"] / "paper" / "pasted_methods.txt"
                    t.parent.mkdir(parents=True, exist_ok=True)
                    t.write_text(p.get("paper_text", ""), encoding="utf-8")
                    w.writerow([p["accession"], "", str(t)])
                else:
                    w.writerow([p["accession"], {"none": "none", "ref": p.get("paper_ref", "")}.get(mode, ""),
                                p.get("paper_file", "") if mode == "file" else ""])
        self._log(f"\nSaved {len(self.projects)} project(s) to {f}\n")

    def _browse_out(self):
        d = filedialog.askdirectory(title="Output folder", initialdir=self.out.get())
        if d:
            self.out.set(d)

    def open_result(self, what: str):
        i = self._selected()
        if i is None:
            return
        acc = self.projects[i]["accession"]
        base = Path(self.out.get()) / acc
        open_path({"tsv": base / f"{acc}_samples.tsv", "check": base / f"{acc}_to_check.tsv",
                   "design": base / "design.txt",
                   "schema": base / "schema.json", "folder": base}[what])

    # ---- running
    def _log(self, s: str):
        self.log.insert("end", s)
        self.log.see("end")

    def _set_state(self, idx: int, state: str):
        if str(idx) in self.tree.get_children():
            vals = list(self.tree.item(str(idx), "values"))
            vals[2] = state
            self.tree.item(str(idx), values=vals)

    def _args_for(self, p: dict) -> list[str]:
        out = Path(self.out.get())
        args = [p["accession"], "--model", self.model.get(), "--out", str(out),
                "--backend", self.backend.get(), "--llm-url", self.url.get().strip()]
        mode = p.get("paper_mode", "auto")
        if mode == "none":
            args.append("--no-paper")
        elif mode == "ref":
            args += ["--paper", p["paper_ref"]]
        elif mode == "file":
            args += ["--paper", p["paper_file"]]
        elif mode == "text":
            f = out / p["accession"] / "paper" / "pasted_methods.txt"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(p["paper_text"], encoding="utf-8")
            args += ["--paper", str(f)]
        if self.redo_schema.get():
            args.append("--redo-schema")
        if self.redo_extract.get():
            args.append("--redo-extract")
        if self.refresh_xml.get():
            args.append("--refresh")
        if self.review.get():
            args.append("--review-schema")
        return args

    def run(self):
        if not self.projects:
            return messagebox.showinfo("No projects", "Add at least one project first.")
        if not self.model.get():
            return messagebox.showinfo("No model", "Pick a model (press 'Check / refresh').")
        self._save_settings()
        self._start([(i, self._args_for(p)) for i, p in enumerate(self.projects)])

    def _start(self, jobs):
        for i, _ in jobs:
            self._set_state(i, "queued")
        self.cancel.clear()
        self.run_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.worker = threading.Thread(target=self._work, args=(jobs,), daemon=True)
        self.worker.start()

    def stop(self):
        self.cancel.set()
        self._log("\nStopping after the current step…\n")

    def _work(self, jobs):
        writer = _QueueWriter(self.q, self.cancel)
        for i, args in jobs:
            self.q.put(("state", (i, "running…")))
            self.q.put(("log", f"\n=== {args[0]} ===\n"))
            try:
                with redirect_stderr(writer):
                    rc = pipeline.main(args)
                if rc == pipeline.PAUSED:
                    self.q.put(("state", (i, "review columns…")))
                    self.q.put(("review", (i, args)))
                    continue
                design = Path(args[args.index("--out") + 1]) / args[0] / "design.txt"
                self.q.put(("log", "\n" + design.read_text(encoding="utf-8")))
                self.q.put(("state", (i, "done ✓")))
            except Cancelled:
                self.q.put(("state", (i, "stopped")))
                break
            except (RuntimeError, ValueError, OSError) as ex:  # expected problems: plain message
                self.q.put(("log", f"\nERROR: {ex}\n"))
                self.q.put(("state", (i, "error")))
            except Exception as ex:
                self.q.put(("log", f"\nERROR: {ex}\n{traceback.format_exc()}\n"))
                self.q.put(("state", (i, "error")))
        self.q.put(("finished", None))

    def _next_review(self):
        """Show the review window for the next paused project (one at a time)."""
        if self.reviewing or not self.reviews:
            return
        i, args = self.reviews.pop(0)
        out = Path(args[args.index("--out") + 1]) / args[0]
        self.reviewing = True
        try:
            d = SchemaDialog(self, args[0], out / "schema.json")
            self.wait_window(d)
        finally:
            self.reviewing = False
        if d.result == "continue":
            self.reruns.append((i, args))
            self._set_state(i, "reviewed, queued")
        else:  # not reviewed: make the next run pause again instead of continuing
            try:
                f = out / "schema.json"
                raw = json.loads(f.read_text(encoding="utf-8"))
                raw.pop("review", None)
                f.write_text(json.dumps(raw, indent=2, ensure_ascii=False), encoding="utf-8")
            except (OSError, ValueError):
                pass
            self._set_state(i, "skipped at review")
            self._log(f"\n{args[0]}: skipped at review. Press Run to review it again.\n")
        self._next_review()
        self._start_reruns()

    def _start_reruns(self):
        if self.reruns and not self.reviewing and not (self.worker and self.worker.is_alive()):
            jobs, self.reruns = self.reruns, []
            self._start(jobs)

    def _poll(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "log":
                    self._log(val)
                    m = re.search(r"\[factors\] (\d+)/(\d+)", val)
                    if m:
                        self.progress.configure(maximum=int(m.group(2)), value=int(m.group(1)))
                    elif "[fetch]" in val and "samples" in val:
                        self.progress.configure(value=0)
                elif kind == "state":
                    self._set_state(*val)
                elif kind == "review":
                    self.reviews.append(val)
                    self.after(10, self._next_review)
                elif kind == "finished":
                    self.run_btn.configure(state="normal")
                    self.stop_btn.configure(state="disabled")
                    self.progress.configure(value=self.progress["maximum"])
                    if self.cancel.is_set():  # Stop pressed: do not start reviewed projects
                        self.reruns.clear()
                    self.after(10, self._start_reruns)
        except queue.Empty:
            pass
        self.after(100, self._poll)


def main():
    App().mainloop()


if __name__ == "__main__":
    main()
