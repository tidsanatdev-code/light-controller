"""Entry point for the single-file build (``packaging/LightController.spec``).

The frozen app is one ``.exe`` that has to stand in for three commands:

    python run.py                  # supervisor: DMX engine + web server
    python app.py --engine         # child: the DMX engine
    python web.py                  # child: the web server

``run.py`` starts its two children with ``sys.executable``, which inside a
frozen build is this same exe, so the first argument (``app.py``, ``web.py``)
selects the child program. Anything else runs ``run.py`` itself.

The exe passes ``--window`` to ``run.py`` by default, so starting it shows the
app in its own native window instead of opening a browser tab (and the console
starts minimized, like ``Light Controller.bat``). ``LightController.exe
--browser`` keeps the old behaviour; ``--browser`` is handled here and never
reaches ``run.py``, which has no such flag.

No application code is changed. ``run.py``, ``app.py`` and ``web.py`` are
shipped next to the bundle as plain files and executed with ``runpy`` as
``__main__``, so ``Path(__file__).resolve().parent`` still points at the one
folder that holds ``static/`` and ``config/`` for every process.

Settings that must survive
--------------------------
``config/`` (rig settings, saved looks, node graph, ``.R20`` fixtures) is
written at run time, but in a one-file build it lives in the temporary
extraction folder that PyInstaller deletes on exit. Linking it to a per-user
folder is not an option: when the app closes, PyInstaller's cleanup walks
*through* the link and deletes the user's files (verified on Windows).

So the folder is copied instead of linked:

* at start-up the per-user copy is copied into the bundle, so the app always
  reads the settings that were saved last (bundled defaults only fill in files
  that are not there yet);
* while the app runs, a small background thread copies the bundle's files back
  to the per-user folder as soon as the app writes them (atomic replace, so a
  half-written file is never mirrored), and one last pass runs when the
  process shuts down.

The per-user folder is ``%LOCALAPPDATA%\\LightController`` on Windows
(``LC_DATA_DIR`` overrides it). ``models/`` and ``.webview/`` are not mirrored:
the optional ML packages are not part of the build, and the window's profile
only holds browser preferences. The ``.webview`` folder is removed when the
app exits; WebView2's app-container ACL otherwise defeats PyInstaller's
one-file cleanup and leaves the whole extraction folder in ``%TEMP%``.
"""

from __future__ import annotations

import atexit
import itertools
import os
import runpy
import shutil
import sys
import threading
import time
from pathlib import Path

APP_NAME = "LightController"
# Where the temporary copy of the bundle (and static/, config/) lives.
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
# Folder the app writes settings into while it runs.
SETTINGS_DIR = "config"
# Profile pywebview/WebView2 keeps the UI preferences in (`run.py`).
WEBVIEW_DIR = ".webview"
# Any other root script of the build starts too: `LightController.exe
# setup_ml.py` behaves like `python setup_ml.py`.
SCRIPT_SUFFIX = ".py"
# `run.py --window` shows the UI in its own native window. The exe passes it
# by default, so double-clicking does not open a browser tab; `--browser` opts
# out again (and is not passed on: run.py only knows --window/-w).
WINDOW_FLAGS = ("--window", "-w")
BROWSER_FLAG = "--browser"
# How often the settings are copied back while the app runs.
MIRROR_INTERVAL_SEC = 0.25
PART_SUFFIX = ".lctmp"
_PART_COUNTER = itertools.count()


def data_dir() -> Path:
    """Per-user folder that keeps the settings (``LC_DATA_DIR`` overrides)."""
    override = os.environ.get("LC_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    xdg = os.environ.get("XDG_DATA_HOME")
    return (Path(xdg) if xdg else Path.home() / ".local" / "share") / APP_NAME


def settings_dir() -> Path:
    return data_dir() / SETTINGS_DIR


def _files(root: Path) -> dict[str, Path]:
    """Every file under ``root``, keyed by its relative path."""
    found: dict[str, Path] = {}
    if not root.is_dir():
        return found
    for path in root.rglob("*"):
        # .tmp: the app's own atomic-save files (write_json_atomic), only
        # there for a moment and never worth mirroring.
        if path.is_file() and not path.name.endswith((PART_SUFFIX, ".tmp")):
            found[path.relative_to(root).as_posix()] = path
    return found


def _atomic_copy(src: Path, dst: Path) -> None:
    """Copy ``src`` over ``dst`` without ever leaving a partial file behind.

    The temporary name is unique per call: the exe's processes (run.py, the
    engine, the web server) share one bundle folder, so two of them can be
    copying the same file at the same time.
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(f"{dst.name}.{os.getpid()}.{next(_PART_COUNTER)}{PART_SUFFIX}")
    try:
        shutil.copyfile(src, part)
        for attempt in range(5):
            try:
                os.replace(part, dst)
                return
            except OSError:
                # Windows can refuse while another process reads the file.
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass


def _same_content(src: Path, dst: Path) -> bool:
    """True when both files hold the same bytes (avoids needless writes)."""
    try:
        if src.stat().st_size != dst.stat().st_size:
            return False
        return src.read_bytes() == dst.read_bytes()
    except OSError:
        return False


def _stamp(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return (stat.st_mtime_ns, stat.st_size)


def restore_settings(bundle: Path, saved: Path) -> dict[str, tuple[int, int]]:
    """Copy the saved settings into the bundle; return the bundle's file stamps.

    Files the user folder already has always win (they are what was saved
    last). Bundled copies only fill in whatever is missing, so a fresh install
    starts with the shipped config, presets and fixtures.
    """
    stamps: dict[str, tuple[int, int]] = {}
    saved_files = _files(saved)
    for rel, source in saved_files.items():
        target = bundle / rel
        if _same_content(source, target):
            continue
        try:
            _atomic_copy(source, target)
        except OSError as exc:
            print(f"[exe] cannot restore settings/{rel} ({exc})", flush=True)
    bundled = _files(bundle)
    for rel, source in bundled.items():
        if rel in saved_files:
            stamps[rel] = _stamp(source)
            continue
        try:
            _atomic_copy(source, saved / rel)
            stamps[rel] = _stamp(source)
        except OSError as exc:
            print(f"[exe] cannot save settings/{rel} ({exc})", flush=True)
    return stamps


def mirror_once(bundle: Path, saved: Path, stamps: dict[str, tuple[int, int]]) -> None:
    """Copy the files the app wrote since the last pass to the user folder."""
    for rel, source in _files(bundle).items():
        try:
            stamp = _stamp(source)
            if stamps.get(rel) == stamp:
                continue
            target = saved / rel
            if not _same_content(source, target):
                _atomic_copy(source, target)
            stamps[rel] = stamp
        except OSError as exc:
            print(f"[exe] cannot save settings/{rel} ({exc})", flush=True)


def mirror_settings(
    bundle: Path,
    saved: Path,
    stamps: dict[str, tuple[int, int]],
    interval: float = MIRROR_INTERVAL_SEC,
) -> None:
    """Copy files the app writes to the user folder, until the process ends."""
    while True:
        time.sleep(interval)
        try:
            mirror_once(bundle, saved, stamps)
        except OSError:
            continue


def start_mirror(stamps: dict[str, tuple[int, int]]) -> None:
    bundle = BUNDLE_DIR / SETTINGS_DIR
    saved = settings_dir()
    thread = threading.Thread(
        target=mirror_settings,
        args=(bundle, saved, stamps),
        name="settings-mirror",
        daemon=True,
    )
    thread.start()
    # Last word on shutdown (a restart from Settings exits right after saving).
    atexit.register(mirror_once, bundle, saved, stamps)


def show_output_as_it_comes() -> None:
    """Print output right away when it goes to a file or a pipe.

    The frozen interpreter ignores ``PYTHONUNBUFFERED`` (which ``run.py`` sets
    for the engine and the web server), so a captured log stayed empty until
    the buffer filled up. Output to a console was never affected.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None and not stream.isatty():
                stream.reconfigure(line_buffering=True)
        except (AttributeError, ValueError, OSError):
            pass


# ShowWindow() command: minimize without stealing focus from the app window.
SW_SHOWMINNOACTIVE = 7
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _process_image_name(kernel32, pid: int) -> str | None:
    """File name of a running process, or None when it cannot be queried."""
    import ctypes

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        length = ctypes.c_uint32(1024)
        buffer = ctypes.create_unicode_buffer(length.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)):
            return None
        return Path(buffer.value).name
    finally:
        kernel32.CloseHandle(handle)


def console_is_private() -> bool:
    """True when the console window was made for this exe alone.

    Double-clicking the exe gives it a console of its own (a PyInstaller
    one-file build is the bootloader plus the process running this). Started
    from a terminal, the console is shared with the shell, and minimizing it
    would hide the user's own window.
    """
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetConsoleProcessList.argtypes = (wintypes.LPDWORD, wintypes.DWORD)
    kernel32.GetConsoleProcessList.restype = wintypes.DWORD
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        wintypes.LPDWORD,
    )
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL

    pids = (wintypes.DWORD * 64)()
    count = kernel32.GetConsoleProcessList(pids, len(pids))
    if count < 1 or count > len(pids):
        return False
    own_name = Path(sys.executable).name.casefold()
    for pid in pids[:count]:
        if pid == os.getpid():
            continue
        name = _process_image_name(kernel32, pid)
        if name is None or name.casefold() != own_name:
            return False
    return True


def minimize_console() -> None:
    """Start minimized like `Light Controller.bat`, without hiding a terminal.

    The UI is the app window; leaving the console in front of it looks like a
    command prompt that came out of nowhere. When the console belongs to the
    user's terminal it is left alone.
    """
    if sys.platform != "win32":
        return
    try:
        if not console_is_private():
            return
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetConsoleWindow.restype = ctypes.c_void_p
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.ShowWindow.argtypes = (ctypes.c_void_p, ctypes.c_int)
        hwnd = kernel32.GetConsoleWindow()
        if hwnd:
            user32.ShowWindow(hwnd, SW_SHOWMINNOACTIVE)
    except Exception as exc:  # noqa: BLE001 - never stop the app over cosmetics
        print(f"[exe] console stays as it is ({exc})", flush=True)


def _release_webview_dacls(profile: Path) -> None:
    """Let every process delete the window profile (owner has WRITE_DAC).

    WebView2 gives ``EBWebView\\Default\\Cache`` and its contents a DACL for
    its app-container SID only, protected from inheritance. Replacing each
    folder's DACL with a NULL DACL makes the disposable profile deletable.
    """
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.SetNamedSecurityInfoW.argtypes = (
        wintypes.LPWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    )
    advapi32.SetNamedSecurityInfoW.restype = ctypes.c_long
    se_file_object = 1
    dacl_security_information = 0x00000004

    def release(path: Path) -> None:
        result = advapi32.SetNamedSecurityInfoW(
            str(path), se_file_object, dacl_security_information, None, None, None, None
        )
        if result:
            raise OSError(result, f"cannot open up {path}")

    def walk(path: Path) -> None:
        try:
            release(path)
            entries = list(os.scandir(path))
        except OSError as exc:
            print(f"[exe] cannot clean the window profile ({exc})", flush=True)
            return
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                walk(Path(entry.path))

    walk(profile)


def remove_webview_profile() -> None:
    """Remove the window profile, so PyInstaller can remove its temp folder.

    A one-file build unpacks into ``%TEMP%\\_MEI...`` and deletes that folder
    on exit. The profile inside it cannot be deleted with the ACL WebView2
    gives it, which used to leave the whole (large) folder behind after every
    run in window mode. The profile only holds UI preferences, so it is
    removed here instead of being kept.
    """
    if not getattr(sys, "frozen", False):
        return
    profile = BUNDLE_DIR / WEBVIEW_DIR
    if not profile.is_dir():
        return
    try:
        _release_webview_dacls(profile)
    except Exception as exc:  # noqa: BLE001 - cleanup must not fail the app
        print(f"[exe] window profile stays behind ({exc})", flush=True)
        return
    for attempt in range(4):
        shutil.rmtree(profile, ignore_errors=True)
        if not profile.exists():
            return
        time.sleep(0.25 * (attempt + 1))
    print(f"[exe] window profile stays behind: {profile}", flush=True)


def run_py_args(argv: list[str]) -> list[str]:
    """run.py arguments for the exe: the app window is the default.

    ``--browser`` is an exe-only switch (run.py does not know it): it asks for
    the old behaviour, a browser tab. When both kinds of flag are given, the
    explicit browser request wins.
    """
    if BROWSER_FLAG in argv:
        return [a for a in argv if a != BROWSER_FLAG and a not in WINDOW_FLAGS]
    if any(a in WINDOW_FLAGS for a in argv):
        return list(argv)
    return [*argv, WINDOW_FLAGS[0]]


def script_and_args(argv: list[str]) -> tuple[Path, list[str]]:
    """The root script this process should execute, and its own arguments.

    ``run.py`` by default; ``run.py`` starts the other two processes as
    ``<this exe> app.py --engine`` and ``<this exe> web.py``, which lands
    here. Any other bundled root script (``setup_ml.py``) works too.
    """
    target = BUNDLE_DIR / "run.py"
    rest = list(argv)
    if argv and argv[0].endswith(SCRIPT_SUFFIX):
        wanted = BUNDLE_DIR / argv[0]
        if wanted.is_file():
            target, rest = wanted, list(argv[1:])
    if target.name == "run.py":
        rest = run_py_args(rest)
    return target, rest


def window_requested(target: Path, args: list[str]) -> bool:
    """True when run.py is about to show the app window (not a browser tab)."""
    return target.name == "run.py" and any(a in WINDOW_FLAGS for a in args)


def main() -> None:
    show_output_as_it_comes()
    bundle = BUNDLE_DIR / SETTINGS_DIR
    saved = settings_dir()
    try:
        bundle.mkdir(parents=True, exist_ok=True)
        saved.mkdir(parents=True, exist_ok=True)
        stamps = restore_settings(bundle, saved)
    except OSError as exc:
        # Runs anyway; only the settings then live in the temporary folder.
        print(f"[exe] settings cannot be saved to {saved} ({exc})", flush=True)
        stamps = {}
    start_mirror(stamps)

    target, rest = script_and_args(sys.argv[1:])
    # Same argv as `python <script> <rest>`, so argparse sees the real flags.
    sys.argv = [str(target), *rest]
    flags = f" [{' '.join(rest)}]" if rest else ""
    print(f"[exe] {target.name}{flags} (settings: {saved})", flush=True)
    if window_requested(target, rest):
        minimize_console()
    try:
        runpy.run_path(str(target), run_name="__main__")
    finally:
        remove_webview_profile()


if __name__ == "__main__":
    main()
