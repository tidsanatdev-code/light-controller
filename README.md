# Light Controller

A Python stage-lighting controller with a browser UI. A FastAPI server (`app.py`)
serves a single-page web UI (`static/index.html`) and drives DMX fixtures.
By default it sends through **QLC+ 5's WebSocket API**. It can also output DMX
itself over Art-Net, sACN or a USB DMX dongle, with no QLC+ needed (see
[DMX output](#dmx-output)).

Features include audio-reactive looks (system audio loopback), manual faders,
presets, moving-head aiming, and a node graph editor.

## Requirements

- Python 3.13 or newer (developed on 3.14)
- One DMX output:
  - [QLC+ 5](https://www.qlcplus.org/) running with its web interface enabled
    (start it with `qlcplus -w`, which listens on `ws://127.0.0.1:9999/qlcplusWS`), or
  - an Art-Net or sACN node on your network, or
  - a USB DMX dongle (ENTTEC DMX USB Pro or compatible, or ENTTEC Open DMX /
    FTDI RS-485 cable)
- For audio-reactive mode: Windows (WASAPI loopback via the `soundcard` package).
  The app still runs without audio.

## Setup

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

python -m pip install -r requirements.txt
```

## Run

1. If you use the default QLC+ output, start QLC+ with the web interface
   enabled (`qlcplus -w`).
2. From the repo root:

   ```bash
   python app.py
   ```

3. The UI opens at <http://127.0.0.1:8000>. Host, port and auto-open live under
   `server` in `config/config.json`.

Extra logging: `python app.py --verbose [LEVEL]` (or `-v`, or set `APP_VERBOSE`).

## Configuration

All runtime data lives in `config/`:

| File | What it holds |
| --- | --- |
| `config/config.json` | Server, QLC+ WebSocket URL, DMX output backend, audio settings, trusses and fixtures (universe, start address, mode) |
| `config/presets.json` | Saved looks |
| `config/nodes.json` | Saved node graph (written by the app when you edit the Node tab) |

Fixture modes: `RGB` (3 ch), `DRGBW` (5 ch), `MOVING` (7 ch). Universes 1 to 4.

## Music analysis (optional ML)

`audio_ml.py` adds model-based analysis next to the built-in onset detector. All
of it is optional: install what you want from `requirements-ml.txt`, and
anything missing shows as "Not installed" in the Audio tab's **Music analysis**
card while the app keeps working as before.

First-time setup, once, from the repo root:

```bash
python setup_ml.py --install   # install requirements-ml.txt (uv if on PATH, else pip), then fetch model weights
python setup_ml.py             # only check packages and fetch/resume the weights
```

It shows a progress bar with speed and time left, so the 327 MB PANNs download
happens up front instead of in the background on the first start. If you skip it,
the app still downloads the weights itself the first time the sound tagger starts,
and the Audio tab shows the progress.

| Part | Backends | What it does |
| --- | --- | --- |
| Beat tracker | BeatNet (causal particle filter, streamed every 20 ms) or madmom (RNN + DBN downbeat tracker on a sliding window) | Beats, downbeats, tempo. Both feed a predictive beat clock, so pulses land on the beat rather than when the tracker reports it. While locked it drives the Kick envelope and the node graph's beat hits |
| Sound tagger | PANNs (Cnn14) or YAMNet | AudioSet tags such as "Techno", "Rock music" or "Speech", every 2 s |
| Auto scenes | Rule based, in the spirit of Oculizer | Picks a look from the tags, tempo and energy |

Settings live under `audio.ml` in `config/config.json` (defaults shown):

```json
"ml": {
  "beat_tracker": "auto",
  "beat_source": "auto",
  "classifier": "auto",
  "device": "cpu",
  "cpu_threads": 1,
  "scenes": { "enabled": false, "min_hold_sec": 20, "confirm_sec": 4, "rules": [ ... ] }
}
```

- `beat_tracker`: `auto` (BeatNet, then madmom), `beatnet`, `madmom` or `off`.
- `beat_source`: `auto` uses ML beats while the tracker found one in the last
  2.5 s and falls back to the onset detector otherwise. `ml` always uses ML
  beats, and `onset` always uses the onset detector.
- `classifier`: `auto` (PANNs, then YAMNet), `panns`, `yamnet` or `off`.
- `device`: `cpu` or `cuda`.
- `cpu_threads`: CPU threads for torch/TensorFlow (1 to 16). Keep it at 1;
  more threads mostly spin, and can push CPU use to 100%.

Each scene rule names a look. A rule can use `look`, with the same keys as a
preset (`audio_mode`, `kick_boost`, `decay`, `beat_decay`, `min_brightness`,
`max_brightness` and so on), or `preset`, the name of a saved preset. A scene
uses only the preset's look settings and never its trusses or fixtures.
Conditions are optional:

```json
{ "name": "Club", "labels_any": ["Techno", "House music"], "min_score": 0.12,
  "bpm_min": 110, "energy_min": 0.4, "look": { "audio_mode": "bass_pulse", "kick_boost": 0.6 } }
```

The first matching rule wins. A new scene must keep winning for `confirm_sec`,
and the current one must have run for `min_hold_sec` before the look changes.
Loading a preset by hand also holds off automatic scenes for `min_hold_sec`.
Tick **Auto scenes** in the Audio tab to turn them on. The default rules cover
speech, club, rock, hip hop, calm and high-energy music.

Unlike Oculizer, which clusters EfficientAT embeddings, the scenes here are
picked by readable rules over AudioSet tags. That way they work without
training data.

Install notes:

- madmom is installed from GitHub and needs Cython and a C compiler. If its
  build fails, run `python -m pip install cython numpy`, then retry with
  `--no-build-isolation`.
- If pip refuses BeatNet's old pins (`numba==0.54.1`), use
  `python -m pip install --no-deps BeatNet`. pyaudio, which BeatNet imports, is
  not needed: the app supplies a stand-in when it is missing.
- PANNs needs 327 MB of weights in `models/` at the repo root (git-ignored).
  `setup_ml.py` (or the app on first start) fetches them from a Hugging Face mirror
  first, because the official host (Zenodo) is often throttled to well under
  1 MB/s, and falls back to Zenodo.
  Either way the file is checked against the MD5 published on the Zenodo record,
  so a bad or altered file is deleted, not loaded. Downloads resume after drops and
  restarts. You can also download `Cnn14_mAP=0.431.pth` yourself and put it in
  that folder.

Measured on a synthetic 120 BPM loop, pulses land within about 10 ms of the
beat with madmom and about 30 ms with BeatNet, which locks after about 2 s
(madmom after about 6 s).

## DMX output

Pick the output with `output.backend` in `config/config.json`. It is read at start-up,
so restart the app after changing it.

| `backend` | Sends to | Settings |
| --- | --- | --- |
| `qlc` (default) | QLC+ 5 over its WebSocket | `qlc.ws_url` |
| `artnet` | Art-Net node, UDP 6454 | `output.artnet.target_ip` (broadcast by default; a node IP is better), `universe_offset` |
| `sacn` | sACN / E1.31 receiver, UDP 5568 | `output.sacn.unicast_ip` (empty = multicast), `universe_offset`, `priority`, `bind_ip` |
| `enttec_pro` | ENTTEC DMX USB Pro or compatible | `output.usb.port`, `output.usb.universe` |
| `open_dmx` | ENTTEC Open DMX or a plain FTDI USB-to-RS-485 cable | `output.usb.port`, `output.usb.universe` |

`output.refresh_hz` (default 40, max 44) sets how often frames are sent.

Example for a USB dongle:

```json
"output": {
  "backend": "enttec_pro",
  "usb": { "port": "COM3", "universe": 1 }
}
```

Notes for USB dongles:

- They need `pyserial` (included in `requirements.txt`).
- `port` is `COM3` style on Windows (see Device Manager, Ports) and
  `/dev/ttyUSB0` style on Linux. Leave it empty to use the first FTDI
  (ENTTEC) device found.
- One dongle drives one DMX line, so only the universe in `usb.universe` goes
  out. The app prints the fixtures on other universes at start-up.
- If the dongle is unplugged, the app keeps running and reconnects every 2 s.
- `open_dmx` generates the DMX timing from the PC, so it can flicker on a busy
  machine. Use `enttec_pro` if your dongle supports it.
- QLC+ and this app cannot both open the same dongle. Close QLC+ first.

With a direct backend the app does not connect to QLC+, so QLC+ read-back
(picking up edits made in QLC+'s Simple Desk) is off.

## Tests

Python unit tests live in `tests/` (standard `unittest`). Run them from the repo root:

```bash
python -m unittest
```

Note: `tests/test_aim.py` regenerates `tests/test_vectors_aim.json` each run, so
that file may show a small diff afterwards. Revert it if you did not mean to change it.

Client-side tests in `tests/js/` run the real UI functions under Node:

```bash
node tests/js/test_client_aim.js
node tests/js/test_client_all_white.js
node tests/js/test_client_node_value.js
node tests/js/test_client_protected_channels.js
```

`tests/js/test_playwright_node_value.cjs` is an optional browser check that needs a
running server and Playwright.

## Project layout

```
light-controller/
├── app.py              FastAPI server, QLC+ bridge, DMX loop, audio capture (entry point)
├── aim.py              Moving-head aiming maths
├── nodegraph.py        Node graph engine
├── spectrum.py         Audio spectrum analysis
├── audio_ml.py         Optional ML beat tracking, sound tagging and auto scenes
├── setup_ml.py         One-time setup for the optional ML (packages, model weights)
├── dmx_output.py       Direct Art-Net, sACN and USB DMX output backends
├── requirements.txt    Runtime dependencies
├── requirements-ml.txt Optional ML packages (BeatNet, madmom, PANNs, YAMNet)
├── README.md           This file
├── AGENTS.md           Rules for AI coding agents working in this repo
├── config/             Runtime data: config.json, presets.json, nodes.json
├── models/             Downloaded ML model weights (git-ignored, created on first use)
├── static/             Web UI (index.html, sw.js); static/vendor/ is third-party, do not edit
├── tests/              Python unit tests and test vectors
│   └── js/             Node client tests and the optional Playwright check
├── tools/              One-off repro and diagnostic scripts
└── docs/
    └── specs/          Feature specs written for phased implementation
```

The Python modules stay at the root so `python app.py` and the flat imports
(`import aim`, `import nodegraph`) keep working without packaging.

### tools/

Developer scripts kept for debugging. Run them from the repo root, for example
`python tools/aim_follow_repro.py`. Each script's header says what it does.
The Playwright ones (`desk_fader_repro.py`, `topbar_layout_check.py`,
`node_tab_probe.py`) need `pip install playwright`.
