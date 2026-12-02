"""Streamlit entry point:  .venv/bin/streamlit run app.py

This tiny launcher lives at the repo root on purpose. Streamlit only watches
modules inside the script's own folder (or on PYTHONPATH) for changes, so a
script buried in src/planner/ui/ never notices edits to src/planner/*.py and
keeps running stale code after a change. From here, everything under src/ is
watched, so edits show up without restarting the server.
"""

import runpy
import sys
from pathlib import Path

# Hosts that only install requirements.txt (Streamlit Community Cloud, Codespaces) never run
# `pip install -e .`, so make the package under src/ importable from here.
SRC = str(Path(__file__).resolve().parent / "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

runpy.run_module("planner.ui.streamlit_app", run_name="__main__")
