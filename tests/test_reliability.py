"""Show-safety: saves survive crashes, broken files are kept, loops keep running."""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import app


class AtomicWriteTests(unittest.TestCase):
    def test_writes_json_and_leaves_no_temp_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            app.write_json_atomic(path, {"a": 1})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"a": 1})
            self.assertEqual(os.listdir(tmp), ["config.json"])

    def test_failed_write_keeps_old_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            app.write_json_atomic(path, {"rig": "real"})
            # A value json cannot encode fails before the old file is touched.
            with self.assertRaises(TypeError):
                app.write_json_atomic(path, {"bad": object()})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"rig": "real"})


class UnreadableConfigTests(unittest.TestCase):
    def test_broken_config_is_set_aside_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text('{"fixtures": [', encoding="utf-8")  # cut off mid-save
            with mock.patch.object(app, "CONFIG_FILE", path), \
                    mock.patch.object(app, "STARTUP_CONFIG_ERROR", None):
                config = app.ensure_config_file()
                error = app.STARTUP_CONFIG_ERROR
            self.assertEqual(config["server"], app.DEFAULT_CONFIG["server"])
            self.assertIn("config.json could not be read", error)
            kept = [name for name in os.listdir(tmp) if name.startswith("config.json.unreadable-")]
            self.assertEqual(len(kept), 1)
            self.assertEqual((Path(tmp) / kept[0]).read_text(encoding="utf-8"), '{"fixtures": [')
            self.assertFalse(path.exists())

    def test_non_object_config_is_set_aside(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text("[1, 2]", encoding="utf-8")
            with mock.patch.object(app, "CONFIG_FILE", path), \
                    mock.patch.object(app, "STARTUP_CONFIG_ERROR", None):
                app.ensure_config_file()
                self.assertIsNotNone(app.STARTUP_CONFIG_ERROR)

    def test_broken_presets_are_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "presets.json"
            path.write_text("{not json", encoding="utf-8")
            with mock.patch.object(app, "PRESETS_FILE", path):
                presets = app.load_presets_from_disk([], [])
            self.assertTrue(presets)
            kept = [name for name in os.listdir(tmp) if name.startswith("presets.json.unreadable-")]
            self.assertEqual(len(kept), 1)
            self.assertTrue(path.exists())  # defaults written in its place


class LoopSurvivesErrorsTests(unittest.TestCase):
    def setUp(self):
        app.LOOP_ERRORS.clear()

    def tearDown(self):
        app.LOOP_ERRORS.clear()

    def test_dmx_loop_keeps_sending_after_a_frame_error(self):
        calls = {"n": 0}
        real_build = app.build_engine_updates

        def flaky_build(now, phase):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("boom")
            return real_build(now, phase)

        async def run():
            task = asyncio.create_task(app.dmx_loop())
            await asyncio.sleep(0.25)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        with mock.patch.object(app, "build_engine_updates", flaky_build), \
                mock.patch("builtins.print"), \
                mock.patch("traceback.print_exception"):
            asyncio.run(run())
        self.assertGreater(calls["n"], 4)
        self.assertEqual(app.LOOP_ERRORS["DMX"]["count"], 1)
        self.assertIn("boom", app.loop_errors_payload()["DMX"]["last"])

    def test_error_log_is_throttled(self):
        with mock.patch("builtins.print") as printed, \
                mock.patch("traceback.print_exception"):
            for _ in range(50):
                app.note_loop_error("DMX", ValueError("x"))
        self.assertEqual(app.LOOP_ERRORS["DMX"]["count"], 50)
        self.assertEqual(printed.call_count, 1)


class ConnectionResetNoiseTests(unittest.TestCase):
    def run_with_handler(self, context):
        import webstatic

        seen = []

        async def go():
            loop = asyncio.get_running_loop()
            loop.set_exception_handler(lambda _loop, ctx: seen.append(ctx))
            webstatic.quiet_connection_resets(loop)
            loop.call_exception_handler(context)

        asyncio.run(go())
        return seen

    def test_windows_peer_reset_is_dropped(self):
        seen = self.run_with_handler({
            "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost()",
            "exception": ConnectionResetError(10054, "forcibly closed"),
        })
        self.assertEqual(seen, [])

    def test_other_errors_still_reported(self):
        seen = self.run_with_handler({"message": "boom", "exception": ValueError("x")})
        self.assertEqual(len(seen), 1)
        seen = self.run_with_handler({"message": "Task exception", "exception": ConnectionResetError()})
        self.assertEqual(len(seen), 1)


if __name__ == "__main__":
    unittest.main()
