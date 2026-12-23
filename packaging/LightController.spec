# -*- mode: python ; coding: utf-8 -*-
"""One-file build of the Light Controller.

    python -m PyInstaller packaging/LightController.spec --noconfirm

What ends up in the exe
-----------------------
* ``packaging/exe_entry.py`` is the boot script: it works out whether this run
  is ``run.py`` (supervisor), ``app.py --engine`` or ``web.py`` (the two
  children ``run.py`` starts with ``sys.executable``), sets up the writable
  folders and then runs the matching root script with ``runpy``.
* ``run.py``, ``app.py``, ``web.py`` and the other root scripts are shipped as
  data files next to the bundle, so ``Path(__file__).parent`` still finds
  ``static/`` and ``config/`` in the same folder for every process.
* ``static/`` (the whole UI) and ``config/`` (default config, saved presets,
  node graph and the ``.R20`` fixture personalities) are bundled as data.
* The optional ML stack (torch, TensorFlow, PANNs, BeatNet, madmom, docling,
  ...) is deliberately excluded: it is several GB and the app reports those
  parts as "Not installed" in the Audio tab, exactly as it does without them.

Building needs the runtime requirements installed (``requirements.txt``) plus
PyInstaller: ``python -m pip install pyinstaller``.
"""

import sys
from pathlib import Path

SPEC_DIR = Path(SPECPATH).resolve()
ROOT = SPEC_DIR.parent  # repository root

# Root scripts: exe_entry.py runs these, and any of them can be started
# directly (LightController.exe setup_ml.py --install).
SCRIPT_NAMES = ["run.py", "app.py", "web.py", "setup_ml.py"]
for extra in sorted(p.name for p in ROOT.glob("*.py")):
    if extra not in SCRIPT_NAMES:
        SCRIPT_NAMES.append(extra)

datas = [
    (str(ROOT / "static"), "static"),
    (str(ROOT / "config"), "config"),
]
datas += [(str(ROOT / name), ".") for name in SCRIPT_NAMES if (ROOT / name).is_file()]

# The root modules are flat-imported (`import aim`); the hidden imports make
# sure PyInstaller analyses them even though exe_entry.py only loads the
# scripts at run time.
# Every root module, found by glob: a hand-kept list missed new ones (aim,
# looks, universe_io, channel_copy).
hiddenimports = [Path(name).stem for name in SCRIPT_NAMES if name != "setup_ml.py"] + [
    # app.py imports segno only when a QR code is drawn.
    "segno",
    # uvicorn picks these by string, so static analysis cannot see them.
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "websockets.legacy",
    "websockets.legacy.server",
    # USB DMX dongles (absent on machines without pyserial: the app then just
    # reports the USB backends as unavailable).
    "serial",
    "serial.tools.list_ports",
    # The app window (--window): pywebview loads its Windows backend by name.
    "webview.platforms.winforms",
    "clr",
]

# Optional / heavy packages the app works without. torch, tensorflow and the
# rest of the ML stack are imported inside audio_ml's worker functions, so
# leaving them out only means those analysis modes report "Not installed".
excludes = [
    "torch",
    "torchaudio",
    "torchvision",
    "torchlibrosa",
    "tensorflow",
    "tensorflow_hub",
    "tensorflow_io",
    "keras",
    "tf_keras",
    "panns_inference",
    "madmom",
    "BeatNet",
    "librosa",
    "resampy",
    "soundfile",
    "numba",
    "llvmlite",
    "matplotlib",
    "IPython",
    "pandas",
    "h5py",
    "docling",
    "docling_core",
    "docling_ibm_models",
    "docling_parse",
    "onnxruntime",
    "sklearn",
    "sympy",
    "networkx",
    "tkinter",
    "_tkinter",
    "customtkinter",
    "PyQt5",
    "PyQt6",
    "PySide2",
    "PySide6",
    "pytest",
    "tests",
]

a = Analysis(
    [str(SPEC_DIR / "exe_entry.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="LightController",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "static" / "app-icon.ico"),
)
