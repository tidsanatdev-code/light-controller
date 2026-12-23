# Single-file build

`packaging/LightController.spec` builds the whole app into **one**
`LightController.exe` that needs no Python install and no project folder next
to it. The build does not change the application code; everything in this
folder is build tooling.

```powershell
python -m pip install -r requirements.txt      # runtime deps (soundcard is Windows)
python -m pip install pyinstaller
python -m PyInstaller packaging/LightController.spec --noconfirm
```

**Download instead of building:** GitHub builds the exe from every push to
`main` and every pull request (`.github/workflows/build-exe.yml`). Open the
repository's **Actions** tab, pick the latest **Build exe** run and download the
**LightController-exe** artifact (a zip with the exe inside). Pushing a tag such
as `v0.21.0` also publishes a **Release** with the exe attached. The build
starts the exe and checks that it serves the UI before keeping it. The exe is
not committed to git any more, so it is never older than the code.

The result is `dist/LightController.exe` (`build/` holds the intermediate
files). Start it like the scripts it replaces:

| Command | Same as |
| --- | --- |
| `LightController.exe` | `python run.py --window` (own app window, console minimized) |
| `LightController.exe --browser` | `python run.py` (browser tab, console visible) |
| `LightController.exe -v 2` | `python run.py --verbose 2 --window` |
| `LightController.exe setup_ml.py` | `python setup_ml.py` |

Double-clicking the exe opens the app in its own native window, not a browser
tab; the console starts minimized like `Light Controller.bat`, but is left
alone when the exe is started from a terminal. `--browser` is an exe-only flag
(the boot script handles it and does not pass it on) and restores the old
behaviour for troubleshooting.

In the native window the Stage **pop-out** button opens a second native window
(pywebview) instead of a browser pop-up. It is frameless like the main window,
with its own drag bar and minimize/maximize/close buttons. The Simple Desk
**Faders** page uses all of the window it already has; it does not resize or
maximize the window. Both work the same way when the app runs from source.

`run.py` starts the DMX engine and the web server as two child processes so
either can restart without stopping the lights. Inside the exe those children
are the exe itself (`<exe> app.py --engine`, `<exe> web.py`); the boot script
`packaging/exe_entry.py` recognises the script name in `argv` and runs the
matching root script from the bundle, exactly as `python app.py --engine`
would. No app code knows about any of this.

## Where the settings live

One-file builds run from a temporary folder that PyInstaller deletes on exit,
so `config/` there is thrown away. The boot script keeps the settings in a
per-user folder instead:

```
%LOCALAPPDATA%\LightController\config\      (LC_DATA_DIR overrides the folder)
    config.json    rig, output, audio, server settings
    presets.json   saved looks
    nodes.json     node graph
    fixtures\      .R20 fixture personalities (drop new ones here)
```

* On start-up that folder is copied into the bundle, so the app reads what was
  saved last; the copies shipped in the exe only fill in files that are missing
  (first run).
* While the app runs, the boot script copies `config/` back to that folder
  whenever the app writes it, plus once more when the process exits.

To keep the settings next to the exe (e.g. on a USB stick), set
`LC_DATA_DIR` to a folder of your choice before starting it.

## What is not in the exe

* **The optional ML packages** (BeatNet, madmom, PANNs, YAMNet: torch,
  TensorFlow, ...) are not bundled - they are gigabytes. The Audio tab's
  *Music analysis* card reports them as "Not installed", which is the same
  behaviour as a normal install without `requirements-ml.txt`. Everything
  else, including the built-in kick detector and the beat clock, works.
* `models/` and `.webview/` are not kept between runs: `models/` is only used
  by the ML packages, and `.webview/` holds the app window's browser profile
  (UI preferences).
* The app window needs the Microsoft WebView2 runtime. Without it (or without
  a GUI) it falls back to the default browser and says why, as usual.

## Notes

* `run.spec` in the project root is the plain `pyinstaller run.py` spec from an
  earlier attempt; it only packs the launcher, not the app (no `static/`, no
  `config/`, and the children `run.py` starts would be missing). Use
  `packaging/LightController.spec`.
* `tests/test_exe_entry.py` covers the settings round trip and the script
  dispatch of the boot script.
