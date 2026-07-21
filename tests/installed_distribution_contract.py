from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

import tinydb


PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]


class InstalledDistributionContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._temporary_directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._temporary_directory.cleanup)
        temporary_root = pathlib.Path(cls._temporary_directory.name)
        source_copy = temporary_root / "source"
        source_copy.mkdir()
        shutil.copy2(PROJECT_ROOT / "pyproject.toml", source_copy)
        shutil.copy2(PROJECT_ROOT / "README.md", source_copy)
        shutil.copytree(PROJECT_ROOT / "tinydb", source_copy / "tinydb")

        cls._venv = temporary_root / "venv"
        created = subprocess.run(
            [sys.executable, "-m", "venv", str(cls._venv)],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        if created.returncode != 0:
            raise AssertionError(created.stderr or created.stdout)

        executable_directory = "Scripts" if os.name == "nt" else "bin"
        python_name = "python.exe" if os.name == "nt" else "python"
        cls._venv_bin = cls._venv / executable_directory
        cls._venv_python = cls._venv_bin / python_name
        cls._console_script = cls._venv_bin / (
            "tinydb.exe" if os.name == "nt" else "tinydb"
        )
        cls._isolated_env = os.environ.copy()
        cls._isolated_env.pop("PYTHONPATH", None)
        cls._isolated_env["PATH"] = os.pathsep.join(
            (str(cls._venv_bin), cls._isolated_env.get("PATH", ""))
        )

        root_artifacts_before = cls._root_build_artifacts()
        installed = subprocess.run(
            [
                str(cls._venv_python),
                "-m",
                "pip",
                "install",
                str(source_copy),
            ],
            cwd=temporary_root,
            env=cls._isolated_env,
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
        )
        if installed.returncode != 0:
            raise AssertionError(installed.stderr or installed.stdout)
        if cls._root_build_artifacts() != root_artifacts_before:
            raise AssertionError("isolated installation modified project-root artifacts")

    @staticmethod
    def _root_build_artifacts() -> set[pathlib.Path]:
        artifacts = set(PROJECT_ROOT.glob("*.egg-info"))
        build_directory = PROJECT_ROOT / "build"
        if build_directory.exists():
            artifacts.add(build_directory)
        return artifacts
    def test_distribution_has_no_runtime_dependencies(self) -> None:
        completed = subprocess.run(
            [
                str(self._venv_python),
                "-c",
                (
                    "import importlib.metadata as m; "
                    "print(m.version('tinydb')); "
                    "print(m.requires('tinydb'))"
                ),
            ],
            cwd=self._temporary_directory.name,
            env=self._isolated_env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout, "0.1.0\nNone\n")

    def test_public_api_is_available_from_installed_package(self) -> None:
        expected = {
            "ConstraintError",
            "Database",
            "InputError",
            "InternalError",
            "QueryResult",
            "StateError",
            "StorageError",
            "TinyDBError",
            "UnsupportedOperationError",
        }

        self.assertEqual(set(tinydb.__all__), expected)

    def test_installed_contract_has_no_database_behavior(self) -> None:
        before = set(os.listdir("."))
        result = tinydb.QueryResult(columns=["id"], rows=[[1]], affected_rows=0)

        self.assertEqual(result.columns, ("id",))
        self.assertEqual(result.rows, ((1,),))
        with self.assertRaises(tinydb.StorageError):
            tinydb.Database().execute("SELECT 1")
        self.assertEqual(set(os.listdir(".")), before)

    def test_result_shape_validation_is_available_after_install(self) -> None:
        with self.assertRaises(tinydb.InputError):
            tinydb.QueryResult(columns=("id", 2), rows=((1, "Ada"),))
        with self.assertRaises(tinydb.InputError):
            tinydb.QueryResult(columns=("id",), rows=((1, "extra"),))

    def test_error_boundary_maps_and_preserves_internal_failure(self) -> None:
        cause = OSError("disk unavailable")

        with self.assertRaises(tinydb.StorageError) as raised:
            with tinydb.Database()._map_internal_errors(tinydb.StorageError):
                raise cause

        self.assertIs(raised.exception.__cause__, cause)

    def test_console_script_invokes_cli_main(self) -> None:
        resolved = shutil.which("tinydb", path=str(self._venv_bin))
        self.assertIsNotNone(resolved)
        self.assertEqual(
            pathlib.Path(resolved).resolve(),
            self._console_script.resolve(),
        )

        entry_point = subprocess.run(
            [
                str(self._venv_python),
                "-c",
                (
                    "import importlib.metadata as m; "
                    "eps=m.entry_points(); "
                    "eps=(eps.select(group='console_scripts', name='tinydb') "
                    "if hasattr(eps, 'select') else "
                    "[ep for ep in eps.get('console_scripts', ()) "
                    "if ep.name == 'tinydb']); "
                    "print(next(iter(eps)).value)"
                ),
            ],
            cwd=self._temporary_directory.name,
            env=self._isolated_env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(entry_point.returncode, 0, entry_point.stderr)
        self.assertEqual(entry_point.stdout, "tinydb.cli:main\n")

        completed = subprocess.run(
            [str(self._console_script), "--version"],
            cwd=self._temporary_directory.name,
            env=self._isolated_env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout, "tinydb 0.1.0\n")
        self.assertEqual(completed.stderr, "")

    def test_python_m_tinydb_equivalent_to_console_script(self) -> None:
        console_result = subprocess.run(
            [str(self._console_script), "--version"],
            cwd=self._temporary_directory.name,
            env=self._isolated_env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        module_result = subprocess.run(
            [str(self._venv_python), "-m", "tinydb", "--version"],
            cwd=self._temporary_directory.name,
            env=self._isolated_env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(module_result.returncode, console_result.returncode)
        self.assertEqual(module_result.stdout, console_result.stdout)
        self.assertEqual(module_result.stderr, console_result.stderr)
        self.assertEqual(module_result.returncode, 0, module_result.stderr)
        self.assertEqual(module_result.stdout, "tinydb 0.1.0\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
