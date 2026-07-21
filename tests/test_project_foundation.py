from __future__ import annotations

import importlib
import importlib.metadata
import pathlib
import re
import unittest


PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]


class ProjectFoundationTests(unittest.TestCase):
    def test_package_can_be_imported(self) -> None:
        module = importlib.import_module("tinydb")

        self.assertEqual(module.__name__, "tinydb")

    def test_project_declares_no_runtime_dependencies(self) -> None:
        pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")

        self.assertRegex(pyproject, r'(?m)^name\s*=\s*"tinydb"\s*$')
        dependencies = re.search(
            r"(?ms)^dependencies\s*=\s*\[(.*?)\]", pyproject
        )
        self.assertIsNotNone(dependencies)
        self.assertEqual(dependencies.group(1).strip(), "")

    def test_installed_distribution_declares_no_runtime_dependencies(self) -> None:
        try:
            requirements = importlib.metadata.requires("tinydb")
        except importlib.metadata.PackageNotFoundError:
            self.skipTest("distribution metadata is checked after installation")

        self.assertIn(requirements, (None, []))


if __name__ == "__main__":
    unittest.main()
