# AGENTS.md

Guidance for AI coding agents (Claude, Opencode, Codex and similar) working in
this repository. Read `README.md` first for what the app does and how to run it.

## Repo map

| Path | What it is | Notes |
| --- | --- | --- |
| `run.py` | Launcher: starts `app.py --engine` and `web.py`, restarts whichever exits | Entry point (`python run.py`). `--window` shows the UI in a pywebview window (supervisor moves to a thread; pywebview owns the main thread) and falls back to the default browser. `Light Controller.bat` launches it on Windows. |
| `appwindow.py`, `static/app-icon.ico/.png` | Frameless app window for `run.py --window`: `WindowApi` (minimize/maximize/close, drag, edge resize; Windows work-area maximize + taskbar AppUserModelID) and the taskbar icon | The page draws the buttons (`appWindow` script at the end of `index.html`, `body.app-window`). |
| `app.py` | DMX engine: QLC+ bridge, DMX loop, audio capture, `/ws` + `/api` | Also runs alone (`python app.py`). Large file: make targeted edits. |
| `web.py`, `webstatic.py` | Web server that serves the UI and relays `/ws` and `/api/*` to the engine; shared static-file helpers | Must not import `app.py`, so it stays up while the engine restarts. |
| `universe_io.py` | Input/Output tab patch: per-universe output plugin, Art-Net/sACN input, passthrough (`UniverseRouter` wraps one `DirectDmxOutput` per universe) | Config `output.universes`; legacy `output.backend` is read when it is missing. |
| `looks.py` | Built-in Looks: saved channel snapshots recalled with a fade through the Desk layer (`LookPlayer` writes `manual_channels`, stepped in `dmx_loop` before `apply_manual_channels`); works on every output | Stored in `config/looks.json` (git-ignored, atomic writes). ws `save_look`/`go_look`/`update_look`/`move_look`/`delete_look`/`release_look`; UI at the top of the Scenes tab, Shift+1-9 / Shift+0. |
| `chasers.py` | Built-in Chasers: steps played on the beat (beat clock / tap tempo, else own BPM), fade % of each step, Loop/Bounce/Random/Once; quick maker `make_steps` builds steps from lights + pattern + colours | `ChaserPlayer.frame` is laid over the show in `dmx_loop` (`chaser_frame`) before the Look fade and desk, so desk and Looks win. Stored in `config/chasers.json` (git-ignored). ws `make_chaser`/`new_chaser`/`go_chaser`/`stop_chaser`/`update_chaser`/... -> `chaser_result`; UI in the Scenes tab. |
| `beatwave.py` | Beat wave: per-light delay from position (centre out, outside in, left/right, top to down by bar depth, down to top) so a kick or a chaser step travels across the rig | Kick: `refresh_wave_delays` + `wave_beat_bass` in `current_look_values` (clock read exactly, else `History` of beat/bass). Chasers: `chaser_wave_map` -> `ChaserPlayer.wave_map`. Config `lighting.beat_wave` / `beat_wave_ms`; chaser `wave` / `wave_ms`. Key V toggles. |
| `channel_copy.py` | Channel Copy: a channel follows another's final value (`{"from": 8, "to": 7}`), applied last in `dmx_loop` before protected holds | Config top-level `channel_copies`; edited from the Desk (right-click a fader), ws `set_channel_copies`. |
| `aim.py`, `nodegraph.py`, `spectrum.py`, `dmx_output.py`, `audio_ml.py`, `audio_bands.py`, `beatclock.py` | Core modules (`dmx_output.py` holds the Art-Net, sACN and USB DMX backends; `audio_ml.py` the optional BeatNet/madmom/PANNs/YAMNet analysis; `audio_bands.py` the low-latency bass/mid/high analysis; `beatclock.py` the beat clock that kick flashes run on) | Imported flat (`import aim`). Keep them at the root. `audio_ml.py` must only import ML packages inside its worker threads. |
| `static/remote.html` | Phone remote page at `/remote` (Master, Blackout, White, Tap, Flash, Looks) | Off the PC it needs the LAN key (`server.remote_key`, `?key=` once, then an HttpOnly cookie) via `webstatic.RemoteKeyGate`; loopback is always allowed. Settings > Connection turns LAN access on. |
| `version.py` | App version (`__version__`) + short git commit, shown at the right end of the main tab bar | `webstatic.py` fills `__APP_VERSION__` in `index.html`. Bump on release. |
| `setup_ml.py` | One-time ML setup: checks packages, `--install` runs pip, downloads model weights | User-facing command, so it lives at the root. Download logic lives in `audio_ml.fetch_panns`. |
| `config/` | `config.json`, `presets.json`, `nodes.json` | Runtime data the app reads **and writes**. Paths are set in `app.py` (`CONFIG_DIR`). |
| `config/fixtures/` | `.R20` fixture personalities, parsed by `fixture_profiles.py` into extra fixture modes | Read-only for the app. Use `fixture_profiles` helpers for channel offsets; don't assume pan=base, tilt=base+1. |
| `models/` | Downloaded ML model files (PANNs in `models/panns/`, YAMNet cache in `models/tfhub/`) | Git-ignored, created on demand. Paths are set in `audio_ml.py` (`MODELS_DIR`); never write models to the home folder. |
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
