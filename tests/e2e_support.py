"""Shared end-to-end test harness for the ``wp08-final-e2e-hardening`` capability.

The helpers in this module deliberately operate only on the *public*
``tinydb`` package root plus the Python standard library. They never
import the internal ``tinydb.parser``, ``tinydb.catalog``,
``tinydb.storage``, ``tinydb.executor``, ``tinydb.index``,
``tinydb.transaction``, ``tinydb.database`` or ``tinydb.cli`` modules
— the whole point of the WP08 capability is that end-to-end tests
are black-box proofs of the *public* surface and the
``python -m tinydb`` entry point.

Three categories of helpers are exposed:

* :func:`make_temp_db_path` — return a fresh, isolated ``.db`` path
  under a per-test temporary directory and clean it up afterwards.
* :func:`run_cli_subprocess` — invoke ``python -m tinydb`` in a
  subprocess so the CLI layer (and ``__main__``) is exercised as a
  real process, with assertions limited to stdout, stderr, and the
  exit code.
* :func:`corrupt_wal_bytes` — flip known frame-header / CRC bytes on
  an on-disk ``<db_path>.wal`` to simulate external-observer WAL
  corruption. This is purely file I/O; it never imports an internal
  module.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from dataclasses import dataclass


# On-disk layout constants derived from the public surface only.
#
# * The single-file database companion is the ``<db_path>.wal`` WAL.
# * Its frames are fixed at 4096 bytes (the public WAL format is
#   page-sized; this helper deliberately treats frames as opaque
#   byte chunks so it does not depend on internal offsets beyond
#   the 64-byte frame header which is part of the documented
#   format-version magic + CRC contract).
#
# These constants are the *only* offsets the helper ever touches,
# and they are not derived from internal modules — they are the
# byte-level invariants the public ``StorageError`` contract
# promises to detect and surface.
_PAGE_SIZE: int = 4096
_WAL_FRAME_HEADER_SIZE: int = 64
# Inside the 64-byte WAL frame header, the CRC-32 covers the body.
# The header struct (publicly documented as
# ``<magic:16><u32><u64><u64><u64><u16><crc32:u32><pad:14>``)
# places the CRC at offset 46-49. Flipping any byte in that range
# guarantees a CRC mismatch without requiring knowledge of body
# content or page-internal state.
_WAL_CRC_OFFSET: int = 46
# Magic occupies the first 16 bytes of every frame header.
_WAL_MAGIC_OFFSET: int = 0
_WAL_MAGIC_SIZE: int = 16


@dataclass(frozen=True)
class TempDBPath:
    """A disposable ``.db`` path plus its companion WAL path.

    The directory is created eagerly; ``cleanup()`` removes it. The
    two paths are computed once so callers do not need to repeat the
    companion-file convention.
    """

    directory: str
    db_path: str
    wal_path: str

    def cleanup(self) -> None:
        # Best-effort cleanup: the temporary directory may already be
        # gone if a test triggered an explicit ``os.remove`` or the
        # OS reclaimed it on shutdown. We swallow ``FileNotFoundError``
        # so callers can call ``cleanup()`` defensively.
        import shutil  # local import keeps the helper stdlib-only.

        shutil.rmtree(self.directory, ignore_errors=True)


def make_temp_db_path() -> TempDBPath:
    """Create an isolated directory and return a fresh ``.db`` path.

    The directory is unique per call (using :func:`tempfile.mkdtemp`)
    so concurrent test runs cannot collide, and so the cleanup logic
    never has to reason about pre-existing files. The returned
    :class:`TempDBPath` is a context-manager-free disposable — tests
    are expected to call :meth:`TempDBPath.cleanup` in their
    ``tearDown``.

    Cleanup ordering contract: :meth:`unittest.TestCase.addCleanup`
    is **LIFO**. When a test calls
    ``self.addCleanup(harness.cleanup)`` *after* opening a
    ``Database`` via ``harness.open()``, Python will run
    ``Database.close()`` first and only then remove the temporary
    directory. Registering the harness cleanup *first* (i.e. before
    ``db = harness.open()``) inverts the order and can delete the
    directory while the database still has an open file handle. The
    ``_E2EPersistenceHarness`` /
    ``_E2ERecoveryHarness`` /
    ``_E2EScaleHarness`` helpers all rely on the documented
    ``addCleanup(self._tmp.cleanup)``-then-open ordering.
    """
    directory = tempfile.mkdtemp(prefix="tinydb-e2e-")
    db_path = os.path.join(directory, "test.db")
    wal_path = db_path + ".wal"
    return TempDBPath(directory=directory, db_path=db_path, wal_path=wal_path)


@dataclass(frozen=True)
class CLIResult:
    """Captured output of a ``python -m tinydb`` subprocess run."""

    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def run_cli_subprocess(
    db_path: str,
    sql: str,
    *,
    continue_on_error: bool = False,
) -> CLIResult:
    """Run ``python -m tinydb <db> --sql -`` with ``sql`` on stdin.

    This is the black-box CLI entry point — it never imports
    ``tinydb.cli`` directly. We deliberately route through the
    ``__main__`` module so the entry point used in production
    (``python -m tinydb``) is exactly the one under test.

    ``--sql -`` tells the CLI to read SQL statements from stdin. The
    helper returns the captured ``(returncode, stdout, stderr)``
    triple so callers can assert against the rendered output and
    the documented exit-code mapping.
    """
    argv = [
        sys.executable,
        "-m",
        "tinydb",
        db_path,
        "--sql",
        "-",
    ]
    if continue_on_error:
        argv.append("--continue-on-error")

    completed = subprocess.run(
        argv,
        input=sql,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    return CLIResult(
        returncode=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
    )


def _read_wal_bytes(wal_path: str) -> bytes:
    """Read the raw bytes of an on-disk WAL companion file.

    The helper is intentionally minimal: it returns the bytes
    verbatim or raises :class:`FileNotFoundError` if the WAL has
    not been produced yet. Callers are responsible for knowing
    when the WAL is expected to be non-empty (for example, after
    a hand-abandoned transaction in :func:`corrupt_wal_bytes`).
    """
    with open(wal_path, "rb") as handle:
        return handle.read()


def corrupt_wal_bytes(wal_path: str) -> int:
    """Flip WAL frame-header bytes so the next open surfaces
    :class:`tinydb.StorageError`.

    Strategy: locate the first valid 64-byte frame header in the
    file, flip one byte in the CRC-32 field, and overwrite the file
    in place. Because the CRC covers the frame body, a single
    flipped byte is sufficient to break validation. If the magic
    itself happens to be unreachable (e.g. the WAL is empty), the
    function raises :class:`RuntimeError` so the caller knows the
    precondition failed — tests should treat that as a defect in
    the surrounding simulation rather than as an expected
    StorageError trigger.

    Returns the byte offset that was corrupted so callers can log
    or assert against it. The mutation is idempotent across two
    calls only at different offsets; calling it twice on the same
    header will leave the file already corrupted.
    """
    if not os.path.exists(wal_path):
        raise RuntimeError(f"WAL file does not exist: {wal_path}")

    payload = _read_wal_bytes(wal_path)
    if len(payload) < _PAGE_SIZE:
        raise RuntimeError(
            "WAL is shorter than one frame; cannot locate a valid header. "
            f"size={len(payload)}"
        )

    # The frame header sits at the start of the file. We flip one
    # byte inside the CRC field so the body-level CRC validation
    # fails on reopen. Falling back to the magic field is not
    # necessary here because the CRC field is always present.
    byte_array = bytearray(payload)
    # Flip every byte in the CRC field — XOR with 0xFF gives a
    # deterministic, easily-recognizable corrupt pattern.
    offset = _WAL_CRC_OFFSET
    byte_array[offset] ^= 0xFF
    byte_array[offset + 1] ^= 0xFF
    byte_array[offset + 2] ^= 0xFF
    byte_array[offset + 3] ^= 0xFF

    with open(wal_path, "wb") as handle:
        handle.write(bytes(byte_array))
    return offset


__all__ = [
    "CLIResult",
    "TempDBPath",
    "corrupt_wal_bytes",
    "make_temp_db_path",
    "run_cli_subprocess",
]