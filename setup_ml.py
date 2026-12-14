"""One-time setup for the optional ML music analysis (audio_ml.py).

Run it once before the first start, from the repo root:

    python setup_ml.py            # check packages, download the model weights
    python setup_ml.py --install  # also install requirements-ml.txt first
                                  # (with uv when it is on PATH, else pip)

It downloads the PANNs weights (327 MB) with a progress bar, from a fast
mirror first and Zenodo as fallback, and checks the file against the
official MD5. After that the app starts the sound tagger straight from disk
instead of downloading in the background on first use. Running it again is
safe: finished downloads are skipped and interrupted ones resume.
"""

from __future__ import annotations

import argparse
import importlib.util
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import audio_ml  # noqa: E402

# (label, modules it needs, what it is for)
PARTS = [
    ("BeatNet beat tracker", ("BeatNet", "madmom", "torch", "librosa"), "beats"),
    ("madmom beat tracker", ("madmom",), "beats"),
    ("PANNs sound tagger", ("torch", "panns_inference"), "tags"),
    ("YAMNet sound tagger", ("tensorflow", "tensorflow_hub"), "tags"),
]


def missing(modules: tuple[str, ...]) -> list[str]:
    out = []
    for name in modules:
        try:
            if importlib.util.find_spec(name) is None:
                out.append(name)
        except (ImportError, ValueError):
            out.append(name)
    return out


def report_packages() -> dict[str, bool]:
    print("Packages:")
    ready: dict[str, bool] = {}
    for label, modules, _kind in PARTS:
        gone = missing(modules)
        ready[label] = not gone
        status = "ok" if not gone else "missing " + ", ".join(gone)
        print(f"  {label:<22} {status}")
    return ready


def installer(use_uv: bool = True) -> list[str]:
    """The install command: ``uv pip install`` when uv is on PATH (much
    faster), else ``python -m pip install``. Either way the packages go into
    the Python running this script, which is the one that runs the app."""
    uv = shutil.which("uv") if use_uv else None
    if uv:
        return [uv, "pip", "install", "--python", sys.executable]
    return [sys.executable, "-m", "pip", "install"]


def shown(cmd: list[str]) -> str:
    """A command as the user would type it (``uv``, not uv's full path)."""
    head = "uv" if Path(cmd[0]).stem.lower() == "uv" else cmd[0]
    return " ".join([head, *cmd[1:]])


def pip(base: list[str], *args: str) -> bool:
    cmd = [*base, *args]
    print("\n$ " + shown(cmd))
    return subprocess.call(cmd) == 0


def install(use_uv: bool = True) -> None:
    if sys.version_info >= (3, 13):
        print(
            f"Note: Python {sys.version_info.major}.{sys.version_info.minor} is newer than some ML "
            "packages support yet. If torch has no wheel for it, use Python 3.12 in a venv."
        )
    base = installer(use_uv)
    print("Installing with " + ("uv" if base[1] == "pip" else "pip") + ".")
    pip(base, "cython", "numpy")
    if pip(base, "-r", str(ROOT / "requirements-ml.txt")):
        return
    cmd = shown(base)
    print(
        "\nThe install stopped on one of the packages. Common fixes (see README, Music analysis):\n"
        f"  madmom build fails:  {cmd} --no-build-isolation "
        "git+https://github.com/CPJKU/madmom.git\n"
        f"  BeatNet pins refused: {cmd} --no-deps BeatNet\n"
        + ("  or try pip instead: python setup_ml.py --install --pip\n" if base[1] == "pip" else "")
        + "Then run python setup_ml.py again."
    )


class Bar:
    """One-line terminal progress bar: [#####-----] 45%  148/327 MB  6.2 MB/s  ETA 0:29"""

    def __init__(self) -> None:
        self.last = 0.0

    def __call__(self, have: int, total: int | None, rate: float) -> None:
        now = time.monotonic()
        if now - self.last < 0.2 and (total is None or have < total):
            return
        self.last = now
        mb = 1_000_000
        if total:
            frac = min(1.0, have / total)
            filled = int(30 * frac)
            line = f"  [{'#' * filled}{'-' * (30 - filled)}] {int(100 * frac):3d}%  {have // mb}/{total // mb} MB"
        else:
            line = f"  {have // mb} MB"
        if rate > 0:
            line += f"  {rate / mb:.1f} MB/s"
            if total:
                eta = int((total - have) / rate)
                line += f"  ETA {eta // 60}:{eta % 60:02d}"
        sys.stdout.write("\r" + line.ljust(78))
        sys.stdout.flush()


def fetch_panns() -> bool:
    print("\nPANNs weights:")
    if audio_ml.panns_ready():
        print(f"  already in {audio_ml.PANNS_DATA_DIR}")
        return True

    def source(url: str) -> None:
        host = url.split("/")[2]
        print(f"  from {host} -> {audio_ml.PANNS_CHECKPOINT}")

    try:
        audio_ml.fetch_panns(on_bytes=Bar(), on_source=source)
    except KeyboardInterrupt:
        print("\n  Paused. Run python setup_ml.py again to resume.")
        return False
    except RuntimeError as exc:
        print(f"\n  Download failed: {exc}")
        print(
            "  You can also download Cnn14_mAP=0.431.pth in a browser from\n"
            f"  {audio_ml.PANNS_CHECKPOINT_URL}\n"
            f"  and put it in {audio_ml.PANNS_DATA_DIR}"
        )
        return False
    print("\n  done, checksum ok")
    return True


def fetch_yamnet() -> bool:
    print("\nYAMNet model:")
    try:
        import tensorflow_hub as hub

        hub.load(audio_ml.YAMNET_URL)
    except Exception as exc:  # noqa: BLE001
        print(f"  failed: {type(exc).__name__}: {exc}")
        return False
    print("  cached")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--install",
        action="store_true",
        help="install requirements-ml.txt first (with uv when it is on PATH, else pip)",
    )
    parser.add_argument("--pip", action="store_true", help="with --install, use pip even when uv is available")
    parser.add_argument("--no-models", action="store_true", help="skip the model downloads")
    args = parser.parse_args()

    if args.install:
        install(use_uv=not args.pip)
        print()
    ready = report_packages()
    ok = True
    if not args.no_models:
        # The PANNs weights are plain files, so they are fetched even before
        # torch is installed; the app finds them once it is.
        ok = fetch_panns()
        if ready["YAMNet sound tagger"]:
            ok = fetch_yamnet() and ok
    if not any(ready.values()):
        print("\nNo ML packages yet. Install them with: python setup_ml.py --install")
    print("\nStart the app with: python app.py" if ok else "")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
