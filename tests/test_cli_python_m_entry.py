"""Tests for the ``python -m tinydb`` module entry point.

The ``tinydb/__main__.py`` module is a thin wrapper around
``tinydb.cli.main``. This test verifies that the wrapper behaves identically
to the documented entry points: ``python -m tinydb --version`` writes the same
banner as the ``tinydb`` console script, and the module body is a single
``SystemExit(main())`` invocation with no extra re-implementation.

Installation-sensitive checks (``python -m pip install .`` + the resulting
``tinydb`` console script) live in
``tests/installed_distribution_contract.py``.
"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest


def _source_tree_env() -> dict:
    """Build an env dict that puts the current source tree first on PYTHONPATH."""
    env = os.environ.copy()
    src = os.path.abspath(os.path.dirname(os.path.dirname(__file__)))
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    return env


class PythonMTinydbVersionTests(unittest.TestCase):
    def test_python_m_tinydb_version_prints_banner(self) -> None:
        result = subprocess.run(
            [sys.executable, "-m", "tinydb", "--version"],
            capture_output=True,
            text=True,
            env=_source_tree_env(),
            timeout=30,
            cwd=os.path.dirname(os.path.dirname(__file__)),
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout, "tinydb 0.1.0\n")
        self.assertEqual(result.stderr, "")


class TinydbMainModuleStructureTests(unittest.TestCase):
    """The ``__main__.py`` file MUST be a thin wrapper, period."""

    def test_tinydb_main_module_is_thin_wrapper(self) -> None:
        path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "tinydb",
            "__main__.py",
        )
        with open(path, "r", encoding="utf-8") as f:
            source = f.read()
        # Required lines.
        self.assertIn("from .cli import main", source)
        self.assertIn("if __name__ == \"__main__\"", source)
        self.assertIn("raise SystemExit(main())", source)
        # No additional imports beyond ``tinydb.cli.main`` + builtin
        # ``SystemExit``.
        for forbidden in ("argparse", "cmd.Cmd", "def ", "class "):
            self.assertNotIn(
                forbidden,
                source,
                f"__main__.py must not contain {forbidden!r}",
            )

    def test_importing_tinydb_main_does_not_invoke_main_in_non_main_context(
        self,
    ) -> None:
        # Importing ``tinydb.__main__`` from a non-__main__ context still
        # executes the module body (Python's design), but the body only
        # calls ``main()`` which requires argv. With no argv, main() would
        # produce a usage error → exit code 2. The acceptance criterion is
        # that importing the module from a non-__main__ context does NOT
        # exit with a usage error in a normal context.
        #
        # The actual correctness check is: when ``tinydb.cli.main`` is
        # patched to a no-op, importing ``tinydb.__main__`` MUST NOT
        # trigger main(). We verify via a subprocess that imports the
        # module with ``main`` patched.
        code = (
            "import unittest.mock as m\n"
            "with m.patch('tinydb.cli.main', return_value=0) as spy:\n"
            "    import tinydb.__main__\n"
            "    assert not spy.called, ('importing tinydb.__main__ '\n"
            "        'in a non-__main__ context must not invoke main()')\n"
            "print('OK')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            env=_source_tree_env(),
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr + result.stdout)
        self.assertIn("OK", result.stdout)


if __name__ == "__main__":
    unittest.main()