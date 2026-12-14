# AGENTS.md

Guidance for AI coding agents (Claude, Opencode, Codex and similar) working in
this repository. Read `README.md` first for what the app does and how to run it.

## Repo map

| Path | What it is | Notes |
| --- | --- | --- |
| `app.py` | FastAPI server, QLC+ bridge, DMX loop, audio capture | Entry point (`python app.py`). Large file: make targeted edits. |
| `aim.py`, `nodegraph.py`, `spectrum.py`, `dmx_output.py`, `audio_ml.py` | Core modules (`dmx_output.py` holds the Art-Net, sACN and USB DMX backends; `audio_ml.py` the optional BeatNet/madmom/PANNs/YAMNet analysis) | Imported flat (`import aim`). Keep them at the root. `audio_ml.py` must only import ML packages inside its worker threads. |
| `setup_ml.py` | One-time ML setup: checks packages, `--install` runs pip, downloads model weights | User-facing command, so it lives at the root. Download logic lives in `audio_ml.fetch_panns`. |
| `config/` | `config.json`, `presets.json`, `nodes.json` | Runtime data the app reads **and writes**. Paths are set in `app.py` (`CONFIG_DIR`). |
| `models/` | Downloaded ML weights (PANNs Cnn14 and its labels) | Git-ignored. Path is `audio_ml.PANNS_DATA_DIR`. Never commit it. |
| `static/index.html` | The whole web UI in one file | Node tab code stays between the `NODE-UI-START` / `NODE-UI-END` markers. |
| `static/vendor/` | Third-party code | **Never edit.** |
| `tests/` | Python `unittest` suite | Imports the root modules; run from the repo root. |
| `tests/js/` | Node client tests (+ optional Playwright check) | Load `static/index.html` and run its functions. |
| `tools/` | Repro and diagnostic scripts | Not part of the app or the test suite. |
| `docs/specs/` | Phased feature specs | Historical; paths inside may predate the current layout. |

## Rules

- Keep diffs minimal and focused on the task. No drive-by refactors or reformatting.
- Never edit anything under `static/vendor/`.
- When following a spec in `docs/specs/`, do **one phase**, then stop and report.
- Do not commit personal changes to `config/*.json` (local rig, saved looks, node
  graph) unless the task is about those defaults.
- The app must keep starting without the `soundcard` package or an audio device
  (audio shows as N/A). Do not make audio a hard dependency.
- No `eval`, `exec`, `compile` or `__import__` in `app.py` or `nodegraph.py`
  (a test enforces this).
- New tests go in `tests/` (Python) or `tests/js/` (Node). New one-off scripts go
  in `tools/`, and must resolve paths from the repo root, not the current directory.

## Before you finish

Run from the repo root:

```bash
python -m pip install -r requirements.txt   # soundcard is optional on non-Windows
python -m unittest
for f in tests/js/test_client_*.js; do node "$f"; done
```

`tests/test_aim.py` rewrites `tests/test_vectors_aim.json` on every run. Revert it
(`git checkout -- tests/test_vectors_aim.json`) unless you meant to change the vectors.
