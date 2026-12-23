"""Tests for packaging/exe_entry.py, the single-file build's boot script.

The module is not importable by name (it lives in packaging/, which is not a
package), so it is loaded from its file.
"""

import importlib.util
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENTRY_PATH = ROOT / "packaging" / "exe_entry.py"

spec = importlib.util.spec_from_file_location("exe_entry", ENTRY_PATH)
exe_entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exe_entry)


class SettingsRoundTripTest(unittest.TestCase):
    """The settings the app writes must survive the temporary folder."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.bundle = base / "config"
        self.saved = base / "data" / "config"
        self.bundle.mkdir(parents=True)
        # What the build ships: default config, a preset file, a fixture.
        self.write(self.bundle / "config.json", {"server": {"port": 8000}})
        self.write(self.bundle / "presets.json", {"presets": []})
        (self.bundle / "fixtures").mkdir()
        self.write(self.bundle / "fixtures" / "BEAMSD.R20", "DEVICE BEAMSD")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, path, payload):
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(payload, (dict, list)):
            path.write_text(json.dumps(payload), encoding="utf-8")
        else:
            path.write_text(payload, encoding="utf-8")

    def test_first_run_seeds_the_user_folder_from_the_bundle(self):
        exe_entry.restore_settings(self.bundle, self.saved)
        self.assertEqual(
            sorted(p.relative_to(self.saved).as_posix() for p in self.saved.rglob("*") if p.is_file()),
            ["config.json", "fixtures/BEAMSD.R20", "presets.json"],
        )

    def test_saved_settings_win_over_the_bundled_defaults(self):
        self.write(self.saved / "config.json", {"server": {"port": 9001}})
        self.write(self.saved / "presets.json", {"presets": [{"name": "Wash"}]})
        stamps = exe_entry.restore_settings(self.bundle, self.saved)
        restored = json.loads((self.bundle / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(restored["server"]["port"], 9001)
        # Nothing looked changed, so the mirror has nothing to do.
        self.assertEqual(stamps, {p: exe_entry._stamp(self.bundle / p) for p in stamps})
        self.assertEqual(set(stamps), {"config.json", "presets.json", "fixtures/BEAMSD.R20"})

    def test_a_write_by_the_app_is_mirrored(self):
        stamps = exe_entry.restore_settings(self.bundle, self.saved)
        self.write(self.saved / "config.json", {"server": {"port": 8000}})
        # The app saves: same as app.py writing CONFIG_FILE.
        self.write(self.bundle / "config.json", {"server": {"port": 8123}})
        self.write(self.bundle / "presets.json", {"presets": [{"name": "New"}]})
        exe_entry.mirror_once(self.bundle, self.saved, stamps)
        self.assertEqual(
            json.loads((self.saved / "config.json").read_text(encoding="utf-8"))["server"]["port"],
            8123,
        )
        self.assertEqual(
            json.loads((self.saved / "presets.json").read_text(encoding="utf-8"))["presets"],
            [{"name": "New"}],
        )
        # A second pass copies nothing more (the stamps say it is saved).
        before = (self.saved / "config.json").stat().st_mtime_ns
        exe_entry.mirror_once(self.bundle, self.saved, stamps)
        self.assertEqual((self.saved / "config.json").stat().st_mtime_ns, before)

    def test_the_watcher_thread_picks_a_write_up(self):
        stamps = exe_entry.restore_settings(self.bundle, self.saved)
        thread = threading.Thread(
            target=exe_entry.mirror_settings,
            args=(self.bundle, self.saved, stamps, 0.02),
            daemon=True,
        )
        thread.start()
        self.write(self.bundle / "config.json", {"server": {"port": 8124}})
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            saved = json.loads((self.saved / "config.json").read_text(encoding="utf-8"))
            if saved["server"]["port"] == 8124:
                break
            time.sleep(0.02)
        self.assertEqual(
            json.loads((self.saved / "config.json").read_text(encoding="utf-8"))["server"]["port"],
            8124,
        )

    def test_no_partial_files_are_left_behind(self):
        stamps = exe_entry.restore_settings(self.bundle, self.saved)
        self.write(self.bundle / "config.json", {"server": {"port": 8100}})
        exe_entry.mirror_once(self.bundle, self.saved, stamps)
        leftovers = [p.name for p in self.saved.rglob("*") if p.name.endswith(exe_entry.PART_SUFFIX)]
        self.assertEqual(leftovers, [])

    def test_identical_files_are_left_alone(self):
        """Two of the exe's processes share the bundle folder; no needless writes."""
        exe_entry.restore_settings(self.bundle, self.saved)
        before = (self.bundle / "config.json").stat().st_mtime_ns
        exe_entry.restore_settings(self.bundle, self.saved)
        self.assertEqual((self.bundle / "config.json").stat().st_mtime_ns, before)

    def test_concurrent_copies_of_one_file_all_succeed(self):
        """The engine and web server can copy the same settings file at once."""
        contents = [json.dumps({"server": {"port": port}}) for port in range(9000, 9016)]
        sources = []
        for index, text in enumerate(contents):
            path = self.bundle.parent / f"src{index}.json"
            path.write_text(text, encoding="utf-8")
            sources.append(path)
        errors: list[Exception] = []

        def copy(source):
            try:
                exe_entry._atomic_copy(source, self.saved / "config.json")
            except Exception as exc:  # noqa: BLE001 - the test reports it
                errors.append(exc)

        threads = [threading.Thread(target=copy, args=(source,)) for source in sources]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertIn((self.saved / "config.json").read_text(encoding="utf-8"), contents)
        leftovers = [
            p.name
            for p in list(self.saved.rglob("*")) + list(self.bundle.rglob("*"))
            if p.name.endswith(exe_entry.PART_SUFFIX)
        ]
        self.assertEqual(leftovers, [])


class ScriptDispatchTest(unittest.TestCase):
    """`run.py` starts its children as `<exe> app.py --engine` / `<exe> web.py`."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bundle = Path(self.tmp.name)
        for name in ("run.py", "app.py", "web.py", "setup_ml.py"):
            (self.bundle / name).write_text("# stub\n", encoding="utf-8")
        self.original = exe_entry.BUNDLE_DIR
        exe_entry.BUNDLE_DIR = self.bundle

    def tearDown(self):
        exe_entry.BUNDLE_DIR = self.original
        self.tmp.cleanup()

    def test_engine_and_web_children(self):
        self.assertEqual(
            exe_entry.script_and_args(["app.py", "--engine", "-v"]),
            (self.bundle / "app.py", ["--engine", "-v"]),
        )
        self.assertEqual(exe_entry.script_and_args(["web.py"]), (self.bundle / "web.py", []))

    def test_run_py_gets_the_app_window_by_default(self):
        self.assertEqual(exe_entry.script_and_args([]), (self.bundle / "run.py", ["--window"]))
        self.assertEqual(
            exe_entry.script_and_args(["-v", "2"]),
            (self.bundle / "run.py", ["-v", "2", "--window"]),
        )

    def test_an_explicit_window_flag_is_not_duplicated(self):
        for flag in ("--window", "-w"):
            self.assertEqual(
                exe_entry.script_and_args([flag]), (self.bundle / "run.py", [flag])
            )
            self.assertEqual(
                exe_entry.script_and_args(["-v", flag]),
                (self.bundle / "run.py", ["-v", flag]),
            )

    def test_browser_flag_opts_out_and_is_not_passed_on(self):
        self.assertEqual(exe_entry.script_and_args(["--browser"]), (self.bundle / "run.py", []))
        self.assertEqual(
            exe_entry.script_and_args(["run.py", "--browser", "-v"]),
            (self.bundle / "run.py", ["-v"]),
        )

    def test_browser_wins_over_an_explicit_window(self):
        self.assertEqual(
            exe_entry.script_and_args(["--window", "--browser"]),
            (self.bundle / "run.py", []),
        )

    def test_other_scripts_are_left_alone(self):
        self.assertEqual(
            exe_entry.script_and_args(["setup_ml.py", "--install"]),
            (self.bundle / "setup_ml.py", ["--install"]),
        )

    def test_unknown_script_name_stays_an_argument(self):
        self.assertEqual(
            exe_entry.script_and_args(["missing.py"]),
            (self.bundle / "run.py", ["missing.py", "--window"]),
        )

    def test_window_requested_only_for_run_py(self):
        self.assertTrue(exe_entry.window_requested(Path("run.py"), ["--window"]))
        self.assertTrue(exe_entry.window_requested(Path("run.py"), ["-v", "-w"]))
        self.assertFalse(exe_entry.window_requested(Path("run.py"), []))
        self.assertFalse(exe_entry.window_requested(Path("app.py"), ["--window"]))


class ConsoleTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows console API")
    def test_console_check_answers_with_a_bool(self):
        self.assertIsInstance(exe_entry.console_is_private(), bool)

    def test_minimize_console_never_raises(self):
        original = exe_entry.console_is_private
        exe_entry.console_is_private = lambda: False
        try:
            exe_entry.minimize_console()
        finally:
            exe_entry.console_is_private = original


class WebviewProfileTest(unittest.TestCase):
    """A leftover window profile used to block PyInstaller's temp cleanup."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.profile = self.base / ".webview"
        cache = self.profile / "EBWebView" / "Default" / "Cache" / "Cache_Data"
        cache.mkdir(parents=True)
        (cache / "data.bin").write_text("cache", encoding="utf-8")
        self.original_bundle = exe_entry.BUNDLE_DIR
        self.had_frozen = hasattr(exe_entry.sys, "frozen")
        self.original_frozen = getattr(exe_entry.sys, "frozen", None)
        exe_entry.BUNDLE_DIR = self.base

    def tearDown(self):
        exe_entry.BUNDLE_DIR = self.original_bundle
        if self.had_frozen:
            exe_entry.sys.frozen = self.original_frozen
        elif hasattr(exe_entry.sys, "frozen"):
            delattr(exe_entry.sys, "frozen")
        self.tmp.cleanup()

    def test_a_source_checkout_never_deletes_the_profile(self):
        exe_entry.sys.frozen = False
        exe_entry.remove_webview_profile()
        self.assertTrue((self.profile / "EBWebView").is_dir())

    @unittest.skipUnless(sys.platform == "win32", "Windows ACLs")
    def test_the_frozen_profile_is_removed(self):
        exe_entry.sys.frozen = True
        exe_entry.remove_webview_profile()
        self.assertFalse(self.profile.exists())


class DataDirTest(unittest.TestCase):
    def test_override_and_default(self):
        original = exe_entry.os.environ.get("LC_DATA_DIR")
        exe_entry.os.environ["LC_DATA_DIR"] = str(Path(tempfile.gettempdir()) / "lc-test")
        try:
            self.assertEqual(exe_entry.data_dir(), Path(tempfile.gettempdir()) / "lc-test")
        finally:
            if original is None:
                exe_entry.os.environ.pop("LC_DATA_DIR", None)
            else:
                exe_entry.os.environ["LC_DATA_DIR"] = original


if __name__ == "__main__":
    unittest.main()
