"""run.py --window: flag handling and the default-browser fallback."""

from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import run


class WindowFlagTests(unittest.TestCase):
    def test_flag_is_removed_before_engine_args(self):
        args, window = run.split_window_flag(["--window", "-v", "DEBUG"])
        self.assertTrue(window)
        self.assertEqual(args, ["-v", "DEBUG"])
        self.assertEqual(run.split_window_flag(["-v"]), (["-v"], False))
        self.assertEqual(run.split_window_flag(["-w"]), ([], True))

    def test_window_mode_stops_web_opening_a_browser_tab(self):
        engine, web = run.build_children(["-v"], window=True)
        self.assertEqual(engine.args, ["app.py", "--engine", "-v"])
        self.assertEqual(web.env.get("LC_NO_BROWSER"), "1")
        _, web = run.build_children([], window=False)
        self.assertNotIn("LC_NO_BROWSER", web.env)

    def test_child_env_reaches_process(self):
        child = run.Child("t", ["-c", "pass"])
        child.env["LC_NO_BROWSER"] = "1"
        with mock.patch.object(run.subprocess, "Popen") as popen:
            child.start()
        self.assertEqual(popen.call_args.kwargs["env"]["LC_NO_BROWSER"], "1")


class DashboardUrlTests(unittest.TestCase):
    def _url_with(self, server):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config"
            cfg.mkdir()
            if server is not None:
                (cfg / "config.json").write_text(json.dumps({"server": server}), encoding="utf-8")
            with mock.patch.object(run, "BASE_DIR", Path(tmp)):
                return run.dashboard_url()

    def test_reads_port_and_defaults(self):
        self.assertEqual(self._url_with({"port": 8123}), "http://127.0.0.1:8123")
        self.assertEqual(self._url_with(None), "http://127.0.0.1:8000")
        self.assertEqual(self._url_with({"host": "0.0.0.0", "port": 9000}), "http://127.0.0.1:9000")


class FallbackTests(unittest.TestCase):
    def test_fallback_uses_default_browser(self):
        with mock.patch.object(run.webbrowser, "open") as wb_open:
            run.open_default_browser("http://127.0.0.1:8000", "test")
        wb_open.assert_called_once_with("http://127.0.0.1:8000")

    def test_missing_pywebview_gives_reason(self):
        with mock.patch.dict(sys.modules, {"webview": None}):
            webview, reason = run.load_webview()
        self.assertIsNone(webview)
        self.assertIn("pip install pywebview", reason)

    def test_windows_without_webview2_falls_back(self):
        fake = types.ModuleType("webview")
        winforms = types.ModuleType("webview.platforms.winforms")
        winforms.renderer = "mshtml"  # old IE engine: WebView2 runtime missing
        platforms = types.ModuleType("webview.platforms")
        platforms.winforms = winforms
        mods = {"webview": fake, "webview.platforms": platforms, "webview.platforms.winforms": winforms}
        with mock.patch.dict(sys.modules, mods), mock.patch.object(run.sys, "platform", "win32"):
            webview, reason = run.load_webview()
            self.assertIsNone(webview)
            self.assertIn("WebView2", reason)
            winforms.renderer = "edgechromium"
            webview, _ = run.load_webview()
            self.assertIs(webview, fake)


if __name__ == "__main__":
    unittest.main()


class WindowApiTests(unittest.TestCase):
    """appwindow.WindowApi with a fake pywebview window (non-Windows path)."""

    def setUp(self):
        import appwindow

        self.appwindow = appwindow
        self.win = mock.MagicMock()
        self.api = appwindow.WindowApi()
        self.api._attach(self.win)

    def test_buttons(self):
        self.assertEqual(self.api.window_controls()["maximized"], False)
        self.api.minimize()
        self.win.minimize.assert_called_once()
        self.api.close()
        self.win.destroy.assert_called_once()

    def test_toggle_maximize_and_no_move_while_maximized(self):
        with mock.patch.object(self.appwindow.sys, "platform", "linux"):
            self.assertTrue(self.api.toggle_maximize())
            self.win.maximize.assert_called_once()
            self.api.move(10, 10)
            self.win.move.assert_not_called()
            self.assertFalse(self.api.toggle_maximize())
            self.win.restore.assert_called_once()

    def test_set_bounds_respects_min_size(self):
        with mock.patch.object(self.appwindow.sys, "platform", "linux"):
            self.api.set_bounds(5, 6, 100, 100)
        self.win.resize.assert_called_once_with(self.appwindow.MIN_WIDTH, self.appwindow.MIN_HEIGHT)
        self.win.move.assert_called_once_with(5, 6)

    def test_page_sees_no_private_state(self):
        public = [n for n in dir(self.api) if not n.startswith("_")]
        self.assertNotIn("window", public)
        self.assertIn("toggle_maximize", public)
        self.assertNotIn("set_fullscreen", public)

    def test_window_controls_report_the_main_minimum_size(self):
        info = self.api.window_controls()
        self.assertEqual(
            (info["min_width"], info["min_height"]),
            (self.appwindow.MIN_WIDTH, self.appwindow.MIN_HEIGHT),
        )

    def test_no_native_drag_off_windows(self):
        self.api._on_shown()
        self.assertIsNone(self.api._snap)
        self.assertFalse(self.api.window_controls()["native_drag"])
        self.assertFalse(self.api.begin_native_drag("move"))
        self.assertEqual(self.api.window_state(), {"maximized": False, "native_drag": False})

    def _fake_snap(self, zoomed=False):
        snap = mock.MagicMock()
        snap.active = True
        snap.is_zoomed.return_value = zoomed
        snap.request_drag.return_value = True
        self.api._snap = snap
        return snap

    def test_native_drag_uses_system_hit_codes(self):
        snap = self._fake_snap()
        self.assertTrue(self.api.window_controls()["native_drag"])
        self.assertTrue(self.api.begin_native_drag("move"))
        snap.request_drag.assert_called_with(2)  # HTCAPTION
        self.assertTrue(self.api.begin_native_drag("se"))
        snap.request_drag.assert_called_with(17)  # HTBOTTOMRIGHT
        self.assertFalse(self.api.begin_native_drag("bogus"))

    def test_native_maximize_follows_the_system_state(self):
        snap = self._fake_snap(zoomed=False)
        self.assertTrue(self.api.toggle_maximize())
        snap.show.assert_called_with(3)  # SW_MAXIMIZE
        snap.is_zoomed.return_value = True  # e.g. Win+Up
        self.assertTrue(self.api.is_maximized())
        self.assertFalse(self.api.begin_native_drag("e"))  # no edge resize while maximized
        self.assertFalse(self.api.toggle_maximize())
        snap.show.assert_called_with(9)  # SW_RESTORE
        snap.is_zoomed.return_value = False  # e.g. Win+Left snap
        self.assertEqual(self.api.window_state(), {"maximized": False, "native_drag": True})
        self.win.maximize.assert_not_called()

    def test_snap_style_and_inset(self):
        aw = self.appwindow
        style = aw.snap_style(0x16000000)  # WS_POPUP-ish WinForms borderless
        for bit in (aw.WS_THICKFRAME, aw.WS_CAPTION, aw.WS_MAXIMIZEBOX, aw.WS_MINIMIZEBOX, aw.WS_SYSMENU):
            self.assertTrue(style & bit)
        self.assertTrue(style & 0x16000000)
        self.assertEqual(aw.maximized_inset(4, 4, 4), (8, 8))

    def test_icon_files_exist(self):
        self.assertTrue(self.appwindow.ICON_ICO.is_file())
        self.assertTrue(self.appwindow.ICON_PNG.is_file())

    def test_popout_url_only_accepts_the_local_stage_page(self):
        good = [
            "http://127.0.0.1:8000/?popout=stage",
            "http://127.0.0.1:8123/?popout=stage#stage",
            "https://localhost:9000/?popout=stage&x=1",
            "http://[::1]:8000/?popout=stage",
        ]
        for url in good:
            self.assertEqual(self.appwindow.popout_url(url), url)
        bad = [
            "http://example.com/?popout=stage",
            "file:///C:/x.html?popout=stage",
            "http://127.0.0.1:8000/?popout=other",
            "http://127.0.0.1:8000/other?popout=stage",
            "http://user:pass@127.0.0.1:8000/?popout=stage",
            "/?popout=stage",
            "",
        ]
        for url in bad:
            self.assertIsNone(self.appwindow.popout_url(url), url)

    def _fake_webview(self):
        fake = types.ModuleType("webview")
        popup = mock.MagicMock()
        popup.uid = "child_test"
        fake.create_window = mock.MagicMock(return_value=popup)
        return fake, popup

    def test_open_popout_creates_one_native_window_and_reuses_it(self):
        fake, popup = self._fake_webview()
        url = "http://127.0.0.1:8000/?popout=stage#stage"
        with mock.patch.dict(sys.modules, {"webview": fake}):
            first = self.api.open_popout(url)
            second = self.api.open_popout(url)
        self.assertEqual(first, {"ok": True, "reused": False})
        self.assertEqual(second, {"ok": True, "reused": True})
        fake.create_window.assert_called_once_with(
            self.appwindow.POPOUT_TITLE,
            url,
            js_api=mock.ANY,
            width=self.appwindow.POPOUT_WIDTH,
            height=self.appwindow.POPOUT_HEIGHT,
            min_size=self.appwindow.POPOUT_MIN_SIZE,
            frameless=True,
            easy_drag=False,
            background_color="#0c0c10",
            text_select=True,
        )
        bridge = fake.create_window.call_args.kwargs["js_api"]
        self.assertIsInstance(bridge, self.appwindow._PopoutWindow)
        self.assertIs(bridge._window, popup)
        self.assertIs(bridge._owner, self.api)
        popup.restore.assert_called()
        self.assertIs(self.api._popout, popup)

    def test_open_popout_after_main_closed_does_nothing(self):
        api = self.appwindow.WindowApi()
        api._attach(mock.MagicMock())
        api._on_main_closed()
        fake, _ = self._fake_webview()
        with mock.patch.dict(sys.modules, {"webview": fake}):
            result = api.open_popout("http://127.0.0.1:8000/?popout=stage")
        self.assertFalse(result["ok"])
        fake.create_window.assert_not_called()

    def test_main_closing_during_window_creation_destroys_the_popout(self):
        api = self.appwindow.WindowApi()
        api._attach(mock.MagicMock())
        fake, popup = self._fake_webview()

        def closing_create(*args, **kwargs):
            api._on_main_closed()
            return popup

        fake.create_window = mock.MagicMock(side_effect=closing_create)
        with mock.patch.dict(sys.modules, {"webview": fake}):
            result = api.open_popout("http://127.0.0.1:8000/?popout=stage")
        self.assertFalse(result["ok"])
        popup.destroy.assert_called_once()
        self.assertIsNone(api._popout)

    def test_jump_to_desk_runs_in_the_main_window(self):
        with mock.patch.object(self.appwindow.sys, "platform", "linux"):
            self.assertTrue(self.api.jump_to_desk('fx "1"'))
        self.win.evaluate_js.assert_called_once_with('jumpToDeskForFixtureId("fx \\"1\\"")')
        self.win.restore.assert_called_once()

    def test_jump_to_desk_needs_a_window(self):
        self.assertFalse(self.appwindow.WindowApi().jump_to_desk("fx1"))

    def test_open_popout_rejects_foreign_urls_without_a_window(self):
        fake, _ = self._fake_webview()
        with mock.patch.dict(sys.modules, {"webview": fake}):
            result = self.api.open_popout("https://example.com/?popout=stage")
        self.assertFalse(result["ok"])
        self.assertIn("Stage", result["error"])
        fake.create_window.assert_not_called()

    def test_closing_the_popout_or_the_main_window_clears_it(self):
        fake, popup = self._fake_webview()
        with mock.patch.dict(sys.modules, {"webview": fake}):
            self.api.open_popout("http://127.0.0.1:8000/?popout=stage")
        self.api._on_popout_closed()
        self.assertIsNone(self.api._popout)
        with mock.patch.dict(sys.modules, {"webview": fake}):
            self.api.open_popout("http://127.0.0.1:8000/?popout=stage")
            second = fake.create_window.return_value
        self.api._on_main_closed()
        self.assertIsNone(self.api._popout)
        second.destroy.assert_called_once()

class PopoutWindowTests(unittest.TestCase):
    """The Stage pop-out drives its own window, never the main one."""

    def setUp(self):
        import appwindow

        self.appwindow = appwindow
        self.owner = appwindow.WindowApi()
        self.owner._attach(mock.MagicMock())
        self.popup = mock.MagicMock()
        self.bridge = appwindow._PopoutWindow(self.owner)
        self.bridge._bind(self.popup)

    def test_popout_gets_the_main_window_look(self):
        """Rounded corners right away (it is already shown) and on later shows."""
        import ctypes

        class Event(list):
            def __iadd__(self, handler):
                self.append(handler)
                return self

        popup = mock.MagicMock()
        popup.events.shown, popup.events.maximized, popup.events.restored = Event(), Event(), Event()
        fake_windll = mock.MagicMock()
        with mock.patch.object(self.appwindow, "_window_hwnd", return_value=1234), \
                mock.patch.object(ctypes, "windll", fake_windll, create=True):
            self.appwindow._PopoutWindow(self.owner)._bind(popup)
            set_attr = fake_windll.dwmapi.DwmSetWindowAttribute
            set_attr.assert_called_once()
            self.assertEqual(set_attr.call_args.args[:2], (1234, 33))
        self.assertEqual(len(popup.events.shown), 1)
        self.assertEqual(len(popup.events.maximized), 1)
        self.assertEqual(len(popup.events.restored), 1)

    def test_window_controls_use_the_popout_minimum(self):
        info = self.bridge.window_controls()
        self.assertEqual(
            (info["min_width"], info["min_height"]),
            self.appwindow.POPOUT_MIN_SIZE,
        )
        self.assertFalse(info["maximized"])

    def test_controls_target_the_popout_window(self):
        with mock.patch.object(self.appwindow.sys, "platform", "linux"):
            self.assertTrue(self.bridge.toggle_maximize())
            self.popup.maximize.assert_called_once()
            self.bridge.move(10, 10)
            self.popup.move.assert_not_called()
            self.assertFalse(self.bridge.toggle_maximize())
            self.popup.restore.assert_called_once()
            self.bridge.set_bounds(5, 6, 100, 100)
        self.popup.resize.assert_called_once_with(*self.appwindow.POPOUT_MIN_SIZE)
        self.popup.move.assert_called_once_with(5, 6)
        self.bridge.minimize()
        self.popup.minimize.assert_called_once()
        self.bridge.close()
        self.popup.destroy.assert_called_once()

    def test_jump_to_desk_runs_in_the_main_window(self):
        self.owner.jump_to_desk = mock.MagicMock(return_value=True)
        self.assertTrue(self.bridge.jump_to_desk("fx1"))
        self.owner.jump_to_desk.assert_called_once_with("fx1")


class MidiPermissionTests(unittest.TestCase):
    def test_only_midi_on_the_local_page_is_granted(self):
        import appwindow

        allow = appwindow.should_allow_permission
        self.assertTrue(allow("MidiSystemExclusiveMessages", "http://127.0.0.1:8000/"))
        self.assertTrue(allow("CoreWebView2PermissionKind.UnknownPermission", "http://localhost:8000/x"))
        self.assertTrue(allow("MidiSystemExclusiveMessages", "http://[::1]:8000/"))
        self.assertFalse(allow("Camera", "http://127.0.0.1:8000/"))
        self.assertFalse(allow("Microphone", "http://127.0.0.1:8000/"))
        self.assertFalse(allow("MidiSystemExclusiveMessages", "https://example.com/"))
        self.assertFalse(allow("MidiSystemExclusiveMessages", "http://127.0.0.1.evil.com/"))
        self.assertFalse(allow("MidiSystemExclusiveMessages", "http://user@127.0.0.1/"))
        self.assertFalse(allow("MidiSystemExclusiveMessages", "file:///C:/x.html"))

    def test_hook_is_a_no_op_off_windows(self):
        import appwindow

        with mock.patch.object(appwindow.sys, "platform", "linux"):
            self.assertFalse(appwindow.allow_local_midi(object()))
