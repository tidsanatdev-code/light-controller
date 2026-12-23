# Light Controller

A Python stage-lighting controller with a browser UI. A FastAPI server (`app.py`)
serves a single-page web UI (`static/index.html`) and drives DMX fixtures.
By default it sends through **QLC+ 5's WebSocket API**. It can also output DMX
itself over Art-Net, sACN or a USB DMX dongle, with no QLC+ needed (see
[DMX output](#dmx-output)).

Features include audio-reactive looks (system audio loopback), manual faders,
presets, saved Looks, beat-synced chasers (Scenes tab: pick lights, a pattern
and colours, then Make and go), moving-head aiming, and a node graph editor.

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

## Download (Windows, no Python needed)

GitHub builds `LightController.exe` from the latest code on every push:
**Actions** tab > latest **Build exe** run > **LightController-exe** artifact.
Tagged versions are also on the **Releases** page. See
[packaging/README.md](packaging/README.md) for what the exe does and how to
build it yourself.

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
   python run.py
   ```

3. The UI opens at <http://127.0.0.1:8000>. Host, port and auto-open live under
   `server` in `config/config.json`.

`run.py` starts two processes and restarts whichever one stops:

| Process | Does | Port |
| --- | --- | --- |
| `app.py --engine` (DMX engine) | Audio capture, the show, QLC+ or direct DMX output | `server.engine_port` (8001, local only) |
| `web.py` (web server) | Serves the UI and relays it to the engine | `server.port` (8000) |

Restarting the web server never stops the lights. Restarting the engine (for
example after changing the output) keeps the page open; it shows "DMX engine
restarting" and reconnects. Settings > Connection has a button for each.
Ctrl+C stops both.

`python app.py` still runs everything in one process, as before (no restart
buttons in that mode).

### Own app window

To get the UI in its own window instead of a browser tab (no tabs or address
bar, more screen for the rig):

```bash
python -m pip install pywebview   # once
python run.py --window            # or -w
```

On Windows you can double-click `Light Controller.bat` instead: it starts the
same thing with the console minimized (it uses `.venv` if there is one).
The window has no Windows title bar: minimize, maximize and close sit at the
right end of the app's top bar, drag the top bar to move it (double-click to
maximize) and drag an edge to resize. The taskbar shows the app icon.
The Stage **pop-out** button opens a second frameless window with its own
title bar. The Simple Desk **Faders** page uses all of the window it already
has; it does not resize or maximize the window.
Closing the window stops the engine and web server. The window uses the
Microsoft WebView2 runtime that ships with Windows 10/11. If pywebview or
WebView2 is missing (some debloated Windows installs remove WebView2), it
opens your default browser instead and says why in the console; get WebView2
from <https://developer.microsoft.com/microsoft-edge/webview2/>.

Extra logging: `python run.py --verbose [LEVEL]` (or `-v`, or set `APP_VERBOSE`).

## Configuration

All runtime data lives in `config/`:

| File | What it holds |
| --- | --- |
| `config/config.json` | Server, QLC+ WebSocket URL, DMX output backend, audio settings, trusses and fixtures (universe, start address, mode) |
| `config/presets.json` | Saved looks |
| `config/looks.json`, `config/chasers.json` | Built-in Looks and Chasers (created on first save, git-ignored) |
| `config/nodes.json` | Saved node graph (written by the app when you edit the Node tab) |

Fixture modes: `RGB` (3 ch), `DRGBW` (5 ch), `MOVING` (7 ch), `DIMMER` (1 ch on a
dimmer pack, e.g. a halogen can or profile; previews warm). Universes 1 to 4.

Real fixtures come from Avolites-style `.R20` personality files in
`config/fixtures/` (the format KingKong desks use). Each file adds a mode named
after its `DEVICE` line: `BEAMSD` (SANDY Beam 300W, 18 ch, 16-bit pan/tilt,
colour wheel) and `LEDPAR` (SANDY LED par, 8 ch RGBW) ship with the repo. The
engine drives dimmer, red/green/blue/white and pan/tilt (+ fine) channels and
holds every other channel at the file's ON value (shutter open, wheels home,
lamp and reset idle). Drop another `.R20` in that folder and restart the engine
to add a mode.

## Beat timing

Kick flashes run on a beat clock, the way lighting consoles and DJ lighting
tools sync to a BPM master instead of reacting to each hit (`beatclock.py`).
Kick onsets set the tempo (88-176 BPM) and nudge the phase;
once five of the last eight beats land on the grid, every flash fires on the
predicted beat, so each one has the same timing. The Kick section of the Audio
tab shows `124 BPM locked` while that is on.

- Off-beat bass notes and fills do not flash: they are not on the grid, and
  they are weaker than the kicks the grid was placed on.
- One missed kick (a breakdown starting) and the next grid beat waits for a
  real kick. Through a breakdown the grid is kept for up to 16 s (`hold`), so
  the first two kicks after it lock it again.
- Before the clock locks (song start, no steady beat), kicks flash as they
  are detected, like before.
- Only kick drums count. A hit whose 2-8 kHz "crack" is strong next to its
  bass is a snare or clap; it counts only if its sub bass (below 100 Hz) gets
  as strong as recent clean kicks', or it lands on a running kick grid
  (kick + clap on 2 and 4). A new bass note over a sounding one (808 lines)
  does not count either (`audio_bands.KickDetector`).
- **Light delay** below 0 fires locked beats early, to make up for slow
  fixtures or a slow output path. Above 0 it holds everything back to match a
  speaker or Bluetooth delay.

`python tools/beat_timing_sim.py` runs the real audio loop on a synthetic
track (uneven kicks, off-beat bass, a breakdown; `--pattern clap` adds claps
on 2 and 4, `--pattern halftime` has snares alone on 2 and 4) and prints how
far flashes land from the kicks, and how many land on snares. Direct output (Art-Net, sACN, USB) adds the least extra
jitter; through QLC+ each frame also waits for QLC+'s own 50 Hz timer.

## Music analysis (optional ML)

`audio_ml.py` adds model-based analysis next to the built-in onset detector. All
of it is optional: install what you want from `requirements-ml.txt`, and
anything missing shows as "Not installed" in the Audio tab's **Music analysis**
card while the app keeps working as before.

First-time setup, once, from the repo root:

```bash
python setup_ml.py --install   # pip install requirements-ml.txt, then fetch model weights
python setup_ml.py             # only check packages and fetch/resume the weights
```

It shows a progress bar with speed and time left, so the 327 MB PANNs download
happens up front instead of in the background on the first start. If you skip it,
the app still downloads the weights itself the first time the sound tagger starts,
and the Audio tab shows the progress.

| Part | Backends | What it does |
| --- | --- | --- |
| Beat tracker | BeatNet (causal particle filter, streamed every 20 ms) or madmom (RNN + DBN downbeat tracker on a sliding window) | Beats, downbeats, tempo. Both feed a predictive beat clock, so pulses land on the beat rather than when the tracker reports it. With Kick from set to `Every beat (ML)` it drives the Kick envelope and the node graph's beat hits |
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
- `beat_source`: what triggers kick flashes. `auto` and `onset` use the kick
  detector (real kick hits only). `ml` pulses on every beat the ML tracker
  finds, snare beats and empty beats included, so it suits music with no
  clear kick.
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
- Model files go in `models/` in the project folder (git-ignored): PANNs in
  `models/panns/`, the YAMNet cache in `models/tfhub/` (unless `TFHUB_CACHE_DIR`
  is set). Files an older version left in `~/panns_data` are copied over once,
  so nothing is downloaded again; you can delete that folder afterwards.
- PANNs needs 327 MB of weights in `models/panns/`. `setup_ml.py` (or the app on
  first start) fetches them from a Hugging Face mirror first, because the official
  host (Zenodo) is often throttled to well under 1 MB/s, and falls back to Zenodo.
  Either way the file is checked against the MD5 published on the Zenodo record,
  so a bad or altered file is deleted, not loaded. Downloads resume after drops and
  restarts. You can also download `Cnn14_mAP=0.431.pth` yourself and put it in
  that folder.

Measured on a synthetic 120 BPM loop, pulses land within about 10 ms of the
beat with madmom and about 30 ms with BeatNet, which locks after about 2 s
(madmom after about 6 s).

## DMX output

Patch outputs on the **Input/Output** tab, which works like QLC+'s: one row
per universe (input, universe, output) plus the Global Audio row. Click a row,
then click a device in the right-hand list (or drag it onto the row). The
wrench lists USB dongles with their serial numbers, the eye opens a DMX
monitor, and **P** turns on passthrough. Saving restarts only the DMX engine
when started with `run.py`.

Each universe gets its own output, so two dongles can drive two universes, or
universe 1 can go to USB and universe 2 to an Art-Net node. The patch is saved
as `output.universes` in `config/config.json`:

```json
"universes": [
  { "universe": 1, "name": "FOH",  "output": { "plugin": "dmx_usb", "port": "COM3", "mode": "open" } },
  { "universe": 2, "name": "Back", "output": { "plugin": "artnet", "ip": "2.0.0.10", "universe": 1 },
    "input": { "plugin": "sacn", "universe": 2 }, "passthrough": true }
]
```

- Output plugins: `none`, `qlc` (QLC+ 5 bridge; QLC+ patches its own outputs, so
  it can't be mixed with direct outputs), `artnet` (`ip`, Art-Net `universe`
  from 0), `sacn` (`ip` empty = multicast, `universe` from 1, `priority`),
  `dmx_usb` (`port` empty = auto-detect, `mode` `open` = Open TX for Open DMX /
  FTDI cables (the default), `pro` = Pro TX for DMX USB Pro). `enabled: false` turns an
  output off without unpatching it.
- Input plugins: `none`, `artnet`, `sacn` (DMX from a desk or another
  controller). With `passthrough` the input is merged into the output, highest
  value wins; without it the input only shows in the DMX monitor.
- `audio.device` picks the speaker whose sound Global Audio captures (empty =
  Windows default).

Configs without `output.universes` still use the single `output.backend`
below, sent to every universe (USB: only `usb.universe`).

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
node tests/js/test_client_help_tips.js
```

`tests/js/test_playwright_node_value.cjs` is an optional browser check that needs a
running server and Playwright.

## Project layout

```
light-controller/
├── run.py              Starts the DMX engine and web server, restarts either if it stops (entry point; --window for an app window)
├── Light Controller.bat  Windows double-click launcher for `run.py --window`
├── app.py              DMX engine: QLC+ bridge, DMX loop, audio capture (also runs alone)
├── web.py              Web server: serves the UI and relays it to the engine
├── webstatic.py        Static UI file serving shared by app.py and web.py
├── aim.py              Moving-head aiming maths
├── nodegraph.py        Node graph engine
├── spectrum.py         Audio spectrum analysis
├── audio_ml.py         Optional ML beat tracking, sound tagging and auto scenes
├── audio_bands.py      Low-latency bass/mid/high analysis and the Light delay line
├── beatclock.py        Beat clock: locks tempo and phase so kick flashes land on the beat
├── setup_ml.py         One-time setup for the optional ML (packages, model weights)
├── dmx_output.py       Direct Art-Net, sACN and USB DMX output backends
├── requirements.txt    Runtime dependencies
├── requirements-ml.txt Optional ML packages (BeatNet, madmom, PANNs, YAMNet)
├── README.md           This file
├── AGENTS.md           Rules for AI coding agents working in this repo
├── config/             Runtime data: config.json, presets.json, nodes.json
├── models/             Downloaded ML model files (created on demand, git-ignored)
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
