# src/python

The ENA metadata agent. Run everything from this folder; see the top-level README for details.

| Path | What |
|---|---|
| `ena_agent/` | the pipeline (`python3 -m ena_agent.pipeline PRJEB47885`) and the GUI (`python3 -m ena_agent.gui`) |
| `ena_gui.py` | GUI entry point, also used by `build_exe.bat` |
| `run_gui.bat`, `build_exe.bat`, `START_HERE.txt` | Windows: start the GUI, build a single .exe, quick start |
| `eval/` | answer keys (`eval/gold/`) and `score.py` |
| `examples/projects.csv` | an example project list for `--list` / *Import list…* |
| `instantiate_template_repos.py` | from the WIFORCE template: creates a repository from `doc/dataset_description.yml` |
