"""setup_ml.py: picks uv for installs when it is on PATH, else pip."""

from __future__ import annotations

import sys
import unittest
from unittest import mock

import setup_ml


class InstallerTests(unittest.TestCase):
    def test_uses_uv_for_this_python_when_on_path(self):
        with mock.patch.object(setup_ml.shutil, "which", return_value=r"C:\bin\uv.exe"):
            cmd = setup_ml.installer()
        self.assertEqual(cmd, [r"C:\bin\uv.exe", "pip", "install", "--python", sys.executable])
        self.assertTrue(setup_ml.shown(cmd).startswith("uv pip install --python "))

    def test_falls_back_to_pip_without_uv(self):
        with mock.patch.object(setup_ml.shutil, "which", return_value=None):
            cmd = setup_ml.installer()
        self.assertEqual(cmd, [sys.executable, "-m", "pip", "install"])

    def test_pip_flag_skips_uv(self):
        with mock.patch.object(setup_ml.shutil, "which", return_value="/usr/bin/uv") as which:
            cmd = setup_ml.installer(use_uv=False)
        which.assert_not_called()
        self.assertEqual(cmd[1:], ["-m", "pip", "install"])

    def test_install_runs_both_steps_with_the_chosen_tool(self):
        calls: list[list[str]] = []

        def fake_call(cmd):
            calls.append(cmd)
            return 0

        with (
            mock.patch.object(setup_ml.shutil, "which", return_value="/usr/bin/uv"),
            mock.patch.object(setup_ml.subprocess, "call", side_effect=fake_call),
            mock.patch("builtins.print"),
        ):
            setup_ml.install()
        self.assertEqual(len(calls), 2)
        for cmd in calls:
            self.assertEqual(cmd[:5], ["/usr/bin/uv", "pip", "install", "--python", sys.executable])
        self.assertEqual(calls[0][5:], ["cython", "numpy"])
        self.assertEqual(calls[1][5], "-r")
        self.assertTrue(calls[1][6].endswith("requirements-ml.txt"))

    def test_failure_hints_name_the_same_tool(self):
        printed: list[str] = []
        with (
            mock.patch.object(setup_ml.shutil, "which", return_value="/usr/bin/uv"),
            mock.patch.object(setup_ml.subprocess, "call", return_value=1),
            mock.patch("builtins.print", side_effect=lambda *a, **_k: printed.append(" ".join(map(str, a)))),
        ):
            setup_ml.install()
        text = "\n".join(printed)
        self.assertIn("uv pip install --python", text)
        self.assertIn("--no-deps BeatNet", text)
        self.assertIn("--pip", text)


if __name__ == "__main__":
    unittest.main()
