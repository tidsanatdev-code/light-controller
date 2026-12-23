"""Frameless app window helpers for ``run.py --window`` (pywebview).

The main window has no system title bar. The web UI draws its own minimize,
maximize and close buttons in the top bar and calls :class:`WindowApi`
through ``window.pywebview.api`` for them, for dragging the window by the
top bar and for resizing it from its edges. The Stage pop-out is a second
frameless window with the same custom chrome, driven by :class:`_PopoutWindow`.

Windows-only extras (each is best effort and silently skipped elsewhere):

* an AppUserModelID, so the taskbar shows the app icon instead of grouping
  the window under python.exe;
* maximize to the monitor's work area (a borderless window maximized the
  normal way would cover the taskbar);
* rounded corners on Windows 11;
* window snapping: the window keeps the normal sizing/caption styles (with no
  visible frame), so Win+Arrow snapping, Snap Layouts and drag-to-edge work,
  and dragging the top bar or an edge uses the system move/resize loop.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ICON_ICO = BASE_DIR / "static" / "app-icon.ico"
ICON_PNG = BASE_DIR / "static" / "app-icon.png"
APP_USER_MODEL_ID = "LightController.App"
MIN_WIDTH = 800
MIN_HEIGHT = 500
POPOUT_TITLE = "Stage Visualizer"
POPOUT_WIDTH = 980
POPOUT_HEIGHT = 620
POPOUT_MIN_SIZE = (640, 360)


def icon_path() -> str | None:
    path = ICON_ICO if sys.platform == "win32" else ICON_PNG
    return str(path) if path.is_file() else None


def set_app_user_model_id() -> None:
    """Give the process its own taskbar identity (Windows), so our icon shows."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def _clamp_size(
    width: float, height: float, minimum: tuple[int, int] = (MIN_WIDTH, MIN_HEIGHT)
) -> tuple[int, int]:
    return max(minimum[0], int(width)), max(minimum[1], int(height))


def _window_hwnd(window) -> int | None:
    """Native window handle on Windows (pywebview WinForms), else None."""
    if sys.platform != "win32" or window is None:
        return None
    try:
        from webview.platforms.winforms import BrowserView

        form = BrowserView.instances.get(window.uid)
        return int(form.Handle.ToInt64()) if form is not None else None
    except Exception:
        return None


def _window_scale(window) -> float:
    try:
        from webview.platforms.winforms import BrowserView

        form = BrowserView.instances.get(window.uid)
        return float(getattr(form, "_scale", 1.0) or 1.0)
    except Exception:
        return 1.0


# -- Windows snapping ----------------------------------------------------
WS_CAPTION = 0x00C00000
WS_SYSMENU = 0x00080000
WS_THICKFRAME = 0x00040000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
SNAP_STYLES = WS_CAPTION | WS_SYSMENU | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX
GWL_STYLE = -16
WM_SIZE = 0x0005
WM_STYLECHANGING = 0x007C
WM_NCDESTROY = 0x0082
WM_NCCALCSIZE = 0x0083
WM_NCLBUTTONDOWN = 0x00A1
WM_APP_NATIVE_DRAG = 0x8000 + 0x4C43  # WM_APP + private id
SM_CXFRAME, SM_CYFRAME, SM_CXPADDEDBORDER = 32, 33, 92
SUBCLASS_ID = 0x4C43
# WM_NCLBUTTONDOWN hit-test codes: move by the caption, resize by an edge.
HIT_CODES = {
    "move": 2,  # HTCAPTION
    "w": 10, "e": 11, "n": 12, "nw": 13, "ne": 14, "s": 15, "sw": 16, "se": 17,
}


def snap_style(style: int) -> int:
    """``style`` with the bits Windows needs to snap and maximize a window."""
    return (int(style) & 0xFFFFFFFF) | SNAP_STYLES


def maximized_inset(frame_x: int, frame_y: int, padded: int) -> tuple[int, int]:
    """How far a maximized window hangs past the monitor on each side.

    Windows sizes a maximized sizable window larger than the work area by its
    (invisible) frame; with no frame drawn, the client must be pulled in by
    that much or the top bar and edges are cut off.
    """
    return frame_x + padded, frame_y + padded


class _SnapFrame:
    """Native snapping for one frameless WinForms window (Windows only).

    WinForms ``FormBorderStyle.None`` drops ``WS_THICKFRAME``/``WS_CAPTION``,
    and Windows will not snap (Win+Arrow, drag to edge, Snap Layouts) a window
    without them. This adds them back and subclasses the window so
    ``WM_NCCALCSIZE`` makes the whole window client area (nothing of the
    system frame is drawn). Everything runs on the window's GUI thread.
    """

    def __init__(self, hwnd: int) -> None:
        import ctypes
        from ctypes import wintypes

        self.hwnd = hwnd
        self.ctypes = ctypes
        self.user32 = ctypes.windll.user32
        self.comctl32 = ctypes.windll.comctl32
        lresult = ctypes.c_ssize_t
        self._proto = ctypes.WINFUNCTYPE(
            lresult, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
            ctypes.c_size_t, ctypes.c_size_t,
        )
        self.comctl32.SetWindowSubclass.argtypes = [wintypes.HWND, self._proto, ctypes.c_size_t, ctypes.c_size_t]
        self.comctl32.SetWindowSubclass.restype = wintypes.BOOL
        self.comctl32.RemoveWindowSubclass.argtypes = [wintypes.HWND, self._proto, ctypes.c_size_t]
        self.comctl32.DefSubclassProc.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        self.comctl32.DefSubclassProc.restype = lresult
        self.user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        self.user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        self.user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        self.user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        self.user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        self.user32.IsZoomed.argtypes = [wintypes.HWND]
        self._proc = self._proto(self._wndproc)  # keep a reference: Windows calls it
        self.active = False

    # -- install (GUI thread) --------------------------------------------
    def install(self) -> bool:
        if not self.comctl32.SetWindowSubclass(self.hwnd, self._proc, SUBCLASS_ID, 0):
            return False
        self.active = True
        style = self.user32.GetWindowLongPtrW(self.hwnd, GWL_STYLE)
        self.user32.SetWindowLongPtrW(self.hwnd, GWL_STYLE, snap_style(style))
        SWP = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020  # NOSIZE|NOMOVE|NOZORDER|NOACTIVATE|FRAMECHANGED
        self.user32.SetWindowPos(self.hwnd, None, 0, 0, 0, 0, SWP)
        return True

    def _inset(self) -> tuple[int, int]:
        try:
            dpi = self.user32.GetDpiForWindow(self.hwnd)
            metric = lambda i: self.user32.GetSystemMetricsForDpi(i, dpi)  # noqa: E731
        except Exception:
            metric = self.user32.GetSystemMetrics
        return maximized_inset(metric(SM_CXFRAME), metric(SM_CYFRAME), metric(SM_CXPADDEDBORDER))

    def _wndproc(self, hwnd, msg, wparam, lparam, _id, _ref):
        try:
            if msg == WM_NCCALCSIZE:
                if wparam and self.user32.IsZoomed(hwnd):
                    from ctypes import wintypes

                    rect = wintypes.RECT.from_address(lparam)
                    dx, dy = self._inset()
                    rect.left += dx
                    rect.top += dy
                    rect.right -= dx
                    rect.bottom -= dy
                return 0  # whole window is client area: no system frame drawn
            if msg == WM_STYLECHANGING and (wparam & 0xFFFFFFFF) == (GWL_STYLE & 0xFFFFFFFF):
                # Keep the snap bits if WinForms recomputes the style.
                # STYLESTRUCT is {DWORD styleOld; DWORD styleNew}.
                styles = (self.ctypes.c_uint32 * 2).from_address(lparam)
                styles[1] = snap_style(styles[1])
            elif msg == WM_APP_NATIVE_DRAG:
                return self._begin_drag(wparam)
            elif msg == WM_NCDESTROY:
                self.comctl32.RemoveWindowSubclass(hwnd, self._proc, SUBCLASS_ID)
                self.active = False
        except Exception:
            pass
        return self.comctl32.DefSubclassProc(hwnd, msg, wparam, lparam)

    def _begin_drag(self, hit: int) -> int:
        """Hand the held mouse button to the system move/resize loop."""
        if not (self.user32.GetAsyncKeyState(0x01) & 0x8000):  # VK_LBUTTON up already
            return 0
        from ctypes import wintypes

        point = wintypes.POINT()
        self.user32.GetCursorPos(self.ctypes.byref(point))
        self.user32.ReleaseCapture()
        lparam = ((point.y & 0xFFFF) << 16) | (point.x & 0xFFFF)
        self.user32.PostMessageW(self.hwnd, WM_NCLBUTTONDOWN, hit, lparam)
        return 1

    # -- from any thread -------------------------------------------------
    def request_drag(self, hit: int) -> bool:
        return bool(self.active and self.user32.PostMessageW(self.hwnd, WM_APP_NATIVE_DRAG, hit, 0))

    def is_zoomed(self) -> bool:
        return bool(self.user32.IsZoomed(self.hwnd))

    def show(self, command: int) -> None:
        self.user32.ShowWindowAsync(self.hwnd, command)


def _run_on_gui_thread(window, fn) -> bool:
    """Queue ``fn`` on the WinForms GUI thread (the window's owner)."""
    try:
        from System import Action
        from webview.platforms.winforms import BrowserView

        form = BrowserView.instances.get(window.uid)
        if form is None:
            return False
        form.BeginInvoke(Action(fn))
        return True
    except Exception:
        return False


# -- Web MIDI permission ---------------------------------------------------
# WebView2 asks the host app, not the user, for permissions; pywebview leaves
# them unanswered, so Web MIDI would fail or show a prompt in the app window.
# The page is our own loopback UI, so MIDI is granted there and nowhere else.
MIDI_PERMISSION_KINDS = ("MidiSystemExclusiveMessages", "UnknownPermission")


def is_local_origin(uri: str) -> bool:
    """True for an http(s) page on this computer (127.0.0.1, ::1, localhost)."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(str(uri))
        host = (parts.hostname or "").lower()
    except (TypeError, ValueError):
        return False
    if parts.scheme not in ("http", "https") or parts.username or parts.password:
        return False
    if host == "localhost":
        return True
    import ipaddress

    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def should_allow_permission(kind: str, uri: str) -> bool:
    """Grant only MIDI (plain MIDI arrives as Unknown in WebView2) to our page."""
    return str(kind).rsplit(".", 1)[-1] in MIDI_PERMISSION_KINDS and is_local_origin(uri)


def _on_permission_requested(_sender, args) -> None:
    try:
        if should_allow_permission(str(args.PermissionKind), str(args.Uri)):
            from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState

            args.State = CoreWebView2PermissionState.Allow
    except Exception:
        pass


def allow_local_midi(window) -> bool:
    """Answer the window's Web MIDI permission requests (Windows WebView2 only)."""
    if sys.platform != "win32" or window is None:
        return False

    def hook() -> None:
        try:
            from webview.platforms.winforms import BrowserView

            form = BrowserView.instances.get(window.uid)
            core = form.webview.CoreWebView2 if form is not None else None
            if core is None or getattr(form, "_lc_midi_hooked", False):
                return
            core.PermissionRequested += _on_permission_requested
            form._lc_midi_hooked = True
        except Exception:
            pass

    return _run_on_gui_thread(window, hook)


def popout_url(url: str) -> str | None:
    """Return ``url`` when it is the local Stage page, otherwise ``None``.

    The page passes its own location; only a loopback Stage view is allowed in
    the floating window, never an arbitrary address.
    """
    from urllib.parse import parse_qs, urlsplit

    try:
        parts = urlsplit(str(url))
    except (TypeError, ValueError):
        return None
    if parts.scheme not in ("http", "https"):
        return None
    if parts.username or parts.password:
        return None
    if (parts.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
        return None
    if (parts.path or "/") not in ("", "/"):
        return None
    if parse_qs(parts.query).get("popout") != ["stage"]:
        return None
    return str(url)


class _FramelessWindow:
    """Window controls shared by the main window and the Stage pop-out.

    pywebview publishes public methods only, so state lives in ``_``-names.
    """

    def __init__(self) -> None:
        self._window = None
        self._maximized = False
        self._restore_bounds: tuple[int, int, int, int] | None = None
        self._min_size: tuple[int, int] = (MIN_WIDTH, MIN_HEIGHT)
        self._snap: _SnapFrame | None = None

    # -- window style (shared by both windows) ---------------------------
    def _attach_window(self, window) -> None:
        """Bind ``window`` and give it the app's frameless look."""
        self._window = window
        try:
            window.events.shown += self._on_shown
            window.events.maximized += self._on_native_maximized
            window.events.restored += self._on_native_restored
        except Exception:
            pass

    def _on_shown(self) -> None:
        self._round_corners()
        self._enable_snap()

    def _enable_snap(self) -> None:
        """Let Windows snap this window (Win+Arrow, drag to a screen edge)."""
        if self._snap is not None:
            return
        hwnd = self._hwnd()
        if not hwnd:
            return
        try:
            frame = _SnapFrame(hwnd)
        except Exception:
            return
        self._snap = frame
        if not _run_on_gui_thread(self._window, frame.install):
            self._snap = None

    def _native(self) -> _SnapFrame | None:
        """The snap helper once it is installed, else None (old code paths)."""
        snap = self._snap
        return snap if snap is not None and snap.active else None

    def _is_max(self) -> bool:
        native = self._native()
        if native is not None:
            self._maximized = native.is_zoomed()
        return self._maximized

    def _round_corners(self) -> None:
        """Windows 11 rounded corners, like a normal window (DWMWCP_ROUND).

        A frameless WinForms window is square by default; the main window
        always got this on ``shown``. Harmless to call more than once.
        """
        hwnd = self._hwnd()
        if hwnd:
            try:
                import ctypes

                pref = ctypes.c_int(2)  # DWMWCP_ROUND
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), 4)
            except Exception:
                pass

    def _on_native_maximized(self) -> None:
        if self._hwnd() is None:
            self._maximized = True

    def _on_native_restored(self) -> None:
        if self._hwnd() is None:
            self._maximized = False

    # -- helpers ---------------------------------------------------------
    def _hwnd(self) -> int | None:
        return _window_hwnd(self._window)

    def _scale(self) -> float:
        return _window_scale(self._window)

    @staticmethod
    def _work_area(hwnd: int) -> tuple[int, int, int, int] | None:
        """(x, y, w, h) in physical pixels of the monitor holding hwnd, minus the taskbar."""
        try:
            import ctypes
            from ctypes import wintypes

            class MONITORINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD),
                ]

            user32 = ctypes.windll.user32
            user32.MonitorFromWindow.restype = wintypes.HMONITOR
            user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
            monitor = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
            info = MONITORINFO()
            info.cbSize = ctypes.sizeof(MONITORINFO)
            if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                return None
            r = info.rcWork
            return r.left, r.top, r.right - r.left, r.bottom - r.top
        except Exception:
            return None

    @staticmethod
    def _window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
        try:
            import ctypes
            from ctypes import wintypes

            rect = wintypes.RECT()
            if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return None
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
        except Exception:
            return None

    @staticmethod
    def _set_rect(hwnd: int, rect: tuple[int, int, int, int]) -> bool:
        try:
            import ctypes

            SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010
            x, y, w, h = rect
            return bool(ctypes.windll.user32.SetWindowPos(hwnd, None, x, y, w, h, SWP_NOZORDER | SWP_NOACTIVATE))
        except Exception:
            return False

    # -- API for the page ------------------------------------------------
    def window_controls(self) -> dict:
        """Tells the page to draw its own title bar buttons and its minimum size."""
        return {
            "maximized": self._is_max(),
            "native_drag": self._native() is not None,
            "platform": sys.platform,
            "min_width": self._min_size[0],
            "min_height": self._min_size[1],
        }

    def minimize(self) -> None:
        if self._window is not None:
            self._window.minimize()

    def close(self) -> None:
        if self._window is not None:
            self._window.destroy()

    def is_maximized(self) -> bool:
        return self._is_max()

    def window_state(self) -> dict:
        """Maximized state and whether drags go to the system (after a snap)."""
        return {"maximized": self._is_max(), "native_drag": self._native() is not None}

    def begin_native_drag(self, edge: str = "move") -> bool:
        """Move ("move") or resize (n/s/e/w/ne/nw/se/sw) with the system loop.

        Called on mouse down in the top bar or on an edge. The system loop
        gives drag-to-edge snapping, Snap Layouts and drag-to-restore.
        Returns False when the page should move the window itself.
        """
        native = self._native()
        hit = HIT_CODES.get(str(edge))
        if native is None or hit is None:
            return False
        if hit != HIT_CODES["move"] and native.is_zoomed():
            return False
        return native.request_drag(hit)

    def toggle_maximize(self) -> bool:
        if self._window is None:
            return False
        native = self._native()
        if native is not None:
            # A real maximize (fits the work area because the window keeps
            # WS_CAPTION), so Win+Down / Win+Up and snapping agree with it.
            zoomed = native.is_zoomed()
            native.show(9 if zoomed else 3)  # SW_RESTORE / SW_MAXIMIZE
            self._maximized = not zoomed
            return self._maximized
        hwnd = self._hwnd()
        if hwnd:
            if self._maximized and self._restore_bounds:
                self._set_rect(hwnd, self._restore_bounds)
                self._maximized = False
            else:
                work = self._work_area(hwnd)
                current = self._window_rect(hwnd)
                if work and current and self._set_rect(hwnd, work):
                    self._restore_bounds = current
                    self._maximized = True
                else:
                    self._window.maximize()
                    self._maximized = True
            return self._maximized
        if self._maximized:
            self._window.restore()
            self._maximized = False
        else:
            self._window.maximize()
            self._maximized = True
        return self._maximized

    def unmaximize_for_drag(self, screen_x: float, ratio: float, client_y: float) -> dict | None:
        """Restore a maximized window so it keeps following the cursor (drag to restore).

        Returns the restored window's logical {x, y, width} or None if it was
        not maximized.
        """
        if not self._is_max() or self._window is None:
            return None
        native = self._native()
        if native is not None:
            native.show(9)  # SW_RESTORE
            self._maximized = False
            return {"x": None, "y": None, "width": self._window.width}
        hwnd = self._hwnd()
        if hwnd and self._restore_bounds:
            x, y, w, h = self._restore_bounds
            scale = self._scale()
            new_x = int(screen_x * scale - w * ratio)
            work = self._work_area(hwnd)
            new_y = work[1] if work else y
            self._set_rect(hwnd, (new_x, new_y, w, h))
            self._maximized = False
            return {"x": new_x / scale, "y": new_y / scale, "width": w / scale}
        self.toggle_maximize()
        return {"x": None, "y": None, "width": self._window.width}

    def move(self, x: float, y: float) -> None:
        if self._window is not None and not self._is_max():
            self._window.move(int(x), int(y))

    def set_bounds(self, x: float, y: float, width: float, height: float) -> None:
        """Move and resize in one step (edge resize from the page). Logical pixels."""
        if self._window is None or self._is_max():
            return
        width, height = _clamp_size(width, height, self._min_size)
        hwnd = self._hwnd()
        if hwnd:
            scale = self._scale()
            rect = (int(x * scale), int(y * scale), int(width * scale), int(height * scale))
            if self._set_rect(hwnd, rect):
                return
        self._window.resize(width, height)
        self._window.move(int(x), int(y))


class WindowApi(_FramelessWindow):
    """Exposed to the main page as ``window.pywebview.api``."""

    def __init__(self) -> None:
        super().__init__()
        self._popout = None
        self._popout_opening = False
        self._main_closed = False
        self._popout_lock = threading.Lock()

    def _attach(self, window) -> None:
        self._attach_window(window)
        try:
            window.events.closed += self._on_main_closed
            # WebView2 is ready once the page loads: MIDI asks come after.
            window.events.loaded += self._on_main_loaded
        except Exception:
            pass

    # -- events ----------------------------------------------------------
    def _on_main_loaded(self) -> None:
        allow_local_midi(self._window)

    def _on_popout_closed(self) -> None:
        with self._popout_lock:
            self._popout = None

    def _on_main_closed(self) -> None:
        """The main window owns the app: close the floating Stage with it."""
        with self._popout_lock:
            self._main_closed = True
            popup = self._popout
            self._popout = None
        if popup is not None:
            try:
                popup.destroy()
            except Exception:
                pass

    def _raise_window(self, window) -> None:
        """Bring a window to the front without changing its maximized state."""
        if sys.platform == "win32":
            try:
                import ctypes

                from webview.platforms.winforms import BrowserView

                form = BrowserView.instances.get(window.uid)
                if form is not None:
                    hwnd = int(form.Handle.ToInt64())
                    if ctypes.windll.user32.IsIconic(hwnd):
                        ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    ctypes.windll.user32.SetForegroundWindow(hwnd)
                    return
            except Exception:
                pass
        try:
            window.restore()
        except Exception:
            pass

    def open_popout(self, url: str) -> dict:
        """Open (or focus) the Stage visualizer in its own native window.

        A browser pop-up is not available here: pywebview's WebView2 backend
        answers ``window.open`` by opening the default browser and returns
        ``null`` to the page (which then thinks it was blocked). A second
        pywebview window gives the same floating Stage view as a browser tab.
        """
        if self._window is None:
            return {"ok": False, "error": "The app window is not ready."}
        target = popout_url(url)
        if target is None:
            return {"ok": False, "error": "Only the local Stage page can float in its own window."}
        with self._popout_lock:
            if self._main_closed:
                return {"ok": False, "error": "The app window is closing."}
            popup = self._popout
            if popup is not None:
                reuse = popup
            elif self._popout_opening:
                return {"ok": True, "reused": True}
            else:
                reuse = None
                self._popout_opening = True
        if reuse is not None:
            self._raise_window(reuse)
            return {"ok": True, "reused": True}

        try:
            import webview
        except Exception as exc:  # no GUI backend available
            with self._popout_lock:
                self._popout_opening = False
            return {"ok": False, "error": f"The window backend is not available ({exc})."}
        bridge = _PopoutWindow(self)
        try:
            # Do not hold the lock here: creating a child window runs on the
            # GUI thread, which may be waiting for the same lock to close the
            # main window.
            popup = webview.create_window(
                POPOUT_TITLE,
                target,
                js_api=bridge,
                width=POPOUT_WIDTH,
                height=POPOUT_HEIGHT,
                min_size=POPOUT_MIN_SIZE,
                frameless=True,
                easy_drag=False,
                background_color="#0c0c10",
                text_select=True,
            )
        except Exception as exc:
            with self._popout_lock:
                self._popout_opening = False
            return {"ok": False, "error": f"Could not open the Stage window ({exc})."}
        if popup is None:
            with self._popout_lock:
                self._popout_opening = False
            return {"ok": False, "error": "Could not open the Stage window."}
        bridge._bind(popup)

        with self._popout_lock:
            self._popout_opening = False
            closing = self._main_closed
            if not closing:
                self._popout = popup
        if closing:
            try:
                popup.destroy()
            except Exception:
                pass
            return {"ok": False, "error": "The app window is closing."}
        try:
            popup.events.closed += self._on_popout_closed
        except Exception:
            pass
        return {"ok": True, "reused": False}

    def jump_to_desk(self, fixture_id: str) -> bool:
        """Show a light's channels on the main window's Simple Desk.

        The Stage pop-out has its own page and no ``window.opener``, so its
        right-click "Show in Simple Desk" comes through here instead.
        """
        if self._window is None:
            return False
        try:
            import json

            argument = json.dumps(str(fixture_id))
            jumped = self._window.evaluate_js(f"jumpToDeskForFixtureId({argument})")
        except Exception:
            return False
        self._raise_window(self._window)
        return bool(jumped)


class _PopoutWindow(_FramelessWindow):
    """Page API for the frameless Stage pop-out.

    The same custom chrome drives this window; "Show in Simple Desk" still
    belongs to the main window, so that one call is forwarded.
    """

    def __init__(self, owner: WindowApi) -> None:
        super().__init__()
        self._owner = owner
        self._min_size = POPOUT_MIN_SIZE

    def _bind(self, window) -> None:
        """Same look as the main window (rounded corners, maximize state).

        On Windows ``create_window`` only returns once the window is shown,
        so the ``shown`` event has already fired: round the corners now too.
        """
        self._attach_window(window)
        self._round_corners()
        self._enable_snap()

    def jump_to_desk(self, fixture_id: str) -> bool:
        return self._owner.jump_to_desk(fixture_id)
