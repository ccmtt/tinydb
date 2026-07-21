"""CLI boundary: command-line adaptation to the public database API.

This module adapts interactive or batch command-line input to the public
``Database`` API. It does NOT parse SQL, does NOT hold internal ``Storage`` /
``Catalog`` / ``IndexRegistry`` / ``TransactionManager`` references, and does
NOT bypass ``Database.execute`` to reach internal modules.

Allowed imports:
- ``tinydb`` package-root public surface only (``Database``, ``QueryResult``,
  ``TinyDBError`` and its declared subclasses).
- Python standard library (``argparse``, ``cmd``, ``dataclasses``, ``io``,
  ``os``, ``sys``, ``typing``, ``unicodedata``).
"""

from __future__ import annotations

import argparse
import cmd
import dataclasses
import io
import os
import sys
import typing
import unicodedata

from tinydb import (
    ConstraintError,
    Database,
    InputError,
    InternalError,
    QueryResult,
    StateError,
    StorageError,
    TinyDBError,
    UnsupportedOperationError,
)

__all__: list[str] = []


# ---------------------------------------------------------------------------
# Pure rendering helpers
# ---------------------------------------------------------------------------


def _display_width(value: object) -> int:
    """Return the on-screen column width for ``value``.

    Uses :func:`unicodedata.east_asian_width` so that Chinese / Japanese /
    Korean wide characters count as 2 columns and narrow characters as 1.
    Combining marks and zero-width characters are normalized first so they
    don't inflate the width.
    """
    text = str(value)
    normalized = unicodedata.normalize("NFC", text)
    width = 0
    for char in normalized:
        if unicodedata.category(char) in {"Mn", "Mc", "Me"}:
            # Combining mark: zero width for table alignment.
            continue
        if unicodedata.category(char) == "Cf":
            # Format / control char (zero-width joiner, BOM, ...): zero width.
            continue
        ea = unicodedata.east_asian_width(char)
        if ea in ("W", "F"):
            width += 2
        else:
            width += 1
    return width


def _render_value(value: object) -> str:
    """Render a single cell value for ``format_query_result`` output."""
    if value is None:
        return "NULL"
    if value is True:
        return "TRUE"
    if value is False:
        return "FALSE"
    if isinstance(value, (bytes, bytearray)):
        return f"<bytes: {len(value)}>"
    return str(value)


def format_query_result(result: QueryResult) -> str:
    """Render a :class:`QueryResult` as a human-readable text table.

    The output contains a header row (``col1 | col2 | ...``), a separator row
    of dashes (``---+----+---``) whose per-column widths match the header,
    one data row per ``result.rows[i]``, and a trailing summary line:
    ``(empty result)`` when ``result.rows`` is empty and
    ``result.affected_rows == 0``; ``(N rows affected)`` (where ``N`` matches
    ``result.affected_rows``) when ``result.rows`` is empty and
    ``result.affected_rows > 0``; ``(N rows affected)`` (where
    ``N == len(result.rows)``) when ``result.rows`` is non-empty.

    Values are rendered via :func:`_render_value` (``None`` → ``NULL``,
    ``True`` / ``False`` → ``TRUE`` / ``FALSE``, ``bytes`` → ``<bytes: N>``,
    everything else via ``str()``). Column widths are computed from the widest
    of the header or any data cell, with East Asian wide characters counted as
    2 columns.
    """
    rows = result.rows
    if not rows and result.affected_rows == 0:
        return "(empty result)\n"

    columns = result.columns
    rendered_rows = [tuple(_render_value(v) for v in row) for row in rows]

    # Compute per-column display widths.
    widths: list[int] = []
    for index, header in enumerate(columns):
        column_width = _display_width(header)
        for row in rendered_rows:
            column_width = max(column_width, _display_width(row[index]))
        widths.append(column_width)

    lines: list[str] = []

    # Header.
    lines.append(
        " | ".join(header.ljust(widths[index]) for index, header in enumerate(columns))
    )
    # Separator (use ASCII dashes, count = display width since dashes are 1-col).
    lines.append("-+-".join("-" * widths[index] for index in range(len(columns))))
    # Data rows.
    for row in rendered_rows:
        lines.append(
            " | ".join(
                row[index].ljust(widths[index]) for index in range(len(columns))
            )
        )

    if rows:
        summary = f"({len(rows)} rows affected)"
    else:
        summary = f"({result.affected_rows} rows affected)"
    lines.append(summary)
    return "\n".join(lines) + "\n"


def format_tinydb_error(error: TinyDBError) -> str:
    """Render a :class:`TinyDBError` as a single-line human-readable string.

    The output is ``{ClassName}: {str(error)}``. When ``error.__cause__`` is a
    :class:`TinyDBError` subclass, a ``; cause: {CauseClassName}: {str(cause)}``
    suffix is appended recursively. The recursion terminates after at most 3
    ``cause:`` suffixes (so the output contains the primary message plus at
    most 3 cause suffixes), does not recurse into non-``TinyDBError`` causes,
    and does not recurse into cycles (tracked via ``id(error)``).

    The original exception is never mutated.
    """
    parts: list[str] = []
    seen: set[int] = set()
    current: typing.Optional[BaseException] = error
    # We render the primary message + up to 3 cause suffixes.
    for depth in range(4):
        if current is None:
            break
        current_id = id(current)
        if current_id in seen:
            break
        seen.add(current_id)
        if depth == 0:
            parts.append(f"{type(current).__name__}: {current}")
        else:
            parts.append(f"cause: {type(current).__name__}: {current}")
        if not isinstance(current, TinyDBError):
            break
        cause = current.__cause__
        if not isinstance(cause, TinyDBError):
            break
        current = cause
    return "; ".join(parts)


_EXIT_CODES: dict[type[BaseException], int] = {
    InputError: 2,
    StateError: 2,
    ConstraintError: 2,
    StorageError: 3,
    UnsupportedOperationError: 4,
    InternalError: 5,
}


def exit_code_for_error(error: BaseException) -> int:
    """Translate a single :class:`BaseException` to an integer exit code.

    The mapping is the single source of truth for CLI exit codes:
    ``argparse.ArgumentError`` → 2; ``OSError`` → 3;
    ``InputError`` / ``StateError`` / ``ConstraintError`` → 2;
    ``StorageError`` → 3; ``UnsupportedOperationError`` → 4;
    ``InternalError`` → 5; any other ``TinyDBError`` → 5; successful exit → 0
    (the caller checks success first and only calls this on failure).
    """
    if isinstance(error, argparse.ArgumentError):
        return 2
    if isinstance(error, OSError):
        return 3
    for cls, code in _EXIT_CODES.items():
        if isinstance(error, cls):
            return code
    return 5


# ---------------------------------------------------------------------------
# REPL
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class _REPLState:
    """Internal REPL session state."""

    mode: typing.Literal["single", "multi"] = "single"
    buffer: list[str] = dataclasses.field(default_factory=list)


class REPL(cmd.Cmd):
    """Interactive REPL that routes every SQL line through ``Database.execute``.

    The REPL maintains two prompt modes. In single-line mode the prompt is
    ``tinydb> `` and each non-empty line is executed immediately. After
    ``Database.execute("BEGIN")`` returns successfully the REPL switches to
    multi-line mode (prompt ``tinydb*> ``) and accumulates input lines until a
    line whose trimmed form is exactly ``COMMIT`` or ``ROLLBACK``. Inside a
    transaction block, a line ending with ``;`` also dispatches the
    accumulated buffer as a single ``Database.execute`` call without leaving
    multi-line mode.

    Successful executions are rendered via :func:`format_query_result` to
    ``output_stream``; failed executions are rendered via
    :func:`format_tinydb_error` to ``error_stream`` and the REPL keeps
    accepting input.
    """

    prompt = "tinydb> "

    def __init__(
        self,
        database: Database,
        output_stream: typing.Optional[typing.TextIO] = None,
        error_stream: typing.Optional[typing.TextIO] = None,
    ) -> None:
        super().__init__(stdin=sys.stdin, stdout=sys.stdout)
        self._database = database
        self._output_stream: typing.TextIO = (
            output_stream if output_stream is not None else sys.stdout
        )
        self._error_stream: typing.TextIO = (
            error_stream if error_stream is not None else sys.stderr
        )
        self._state = _REPLState()
        # Initialize the prompt via the property setter so cmd.Cmd's
        # cmdloop re-reads the current value on each iteration.
        self.prompt = "tinydb> "

    # cmd.Cmd integration: route input via stdin parameter and emit output
    # via stdout (we use ``use_rawinput=False`` so cmd.Cmd reads from the
    # provided stdin and writes prompts to stdout). The ``Database`` results
    # and errors are written to the user-provided streams.

    def default(self, line: str) -> None:  # type: ignore[override]
        # ``cmd.Cmd`` invokes ``default`` with the entire input line (we
        # override ``parseline`` to keep the line intact rather than split on
        # the first identifier). We treat the whole line as a SQL statement.
        if not line.strip():
            # Defensive: emptyline() should swallow these, but be safe.
            return
        if self._state.mode == "single":
            self._execute_single(line)
        else:
            self._execute_multi(line)

    def parseline(self, line: str) -> tuple[str, str, str]:  # type: ignore[override]
        # Override cmd.Cmd's identifier-based parsing: SQL statements are
        # arbitrary text (including ``INSERT INTO ...`` whose first token is
        # an identifier) and must reach ``default`` intact.
        stripped = line.strip()
        if not stripped:
            return "", "", line
        # Recognize the built-in REPL command names so ``do_exit`` /
        # ``do_quit`` / ``do_EOF`` still fire.
        first = stripped.split(None, 1)[0]
        if first in {"exit", "quit", "EOF"}:
            return first, "", line
        return "", "", line

    def emptyline(self) -> None:  # type: ignore[override]
        # Empty lines do NOT repeat the previous command (the cmd.Cmd default
        # re-runs the previous command).
        return

    def cmdloop(self, intro: typing.Optional[str] = None) -> None:  # type: ignore[override]
        # Override cmd.Cmd.cmdloop so that ``KeyboardInterrupt`` (Ctrl-C)
        # during readline aborts the current line and continues the REPL
        # instead of terminating the process. This matches the documented
        # "Ctrl-C continues" behavior.
        while True:
            try:
                return super().cmdloop(intro)
            except KeyboardInterrupt:
                # Drop the partial line and re-prompt.
                continue

    def do_exit(self, arg: str) -> bool:  # type: ignore[override]
        """Exit the REPL (alias for EOF / quit)."""
        del arg  # unused
        return True

    def do_quit(self, arg: str) -> bool:  # type: ignore[override]
        """Exit the REPL (alias for exit / EOF)."""
        del arg  # unused
        return True

    do_EOF = do_exit  # type: ignore[assignment]

    # Custom prompt override so cmd.Cmd re-reads ``self.prompt`` on each loop.
    @property
    def prompt(self) -> str:  # type: ignore[override]
        return self._prompt_value

    @prompt.setter
    def prompt(self, value: str) -> None:
        self._prompt_value = value

    # Internal helpers --------------------------------------------------

    def _execute_single(self, line: str) -> None:
        try:
            result = self._database.execute(line)
        except TinyDBError as error:
            self._error_stream.write(format_tinydb_error(error) + "\n")
            self._error_stream.flush()
            return
        self._output_stream.write(format_query_result(result))
        self._output_stream.flush()
        # Switch to multi-line mode if the user opened a transaction.
        stripped = line.strip()
        if (
            stripped.upper() == "BEGIN"
            and result.columns == ()
            and result.rows == ()
            and result.affected_rows == 0
        ):
            self._state.mode = "multi"
            self.prompt = "tinydb*> "

    def _execute_multi(self, line: str) -> None:
        stripped = line.strip()
        if stripped == "COMMIT" or stripped == "ROLLBACK":
            statement = "\n".join(self._state.buffer).strip()
            self._state.buffer = []
            self._state.mode = "single"
            self.prompt = "tinydb> "
            if not statement:
                # Empty buffer at COMMIT/ROLLBACK: send the COMMIT/ROLLBACK
                # itself as the statement so the user can use multi-mode as a
                # visual confirmation only.
                statement = stripped
            try:
                result = self._database.execute(statement)
            except TinyDBError as error:
                self._error_stream.write(format_tinydb_error(error) + "\n")
                self._error_stream.flush()
                return
            self._output_stream.write(format_query_result(result))
            self._output_stream.flush()
            return
        # Accumulate the line. If the line ends with ``;``, dispatch the
        # accumulated buffer as a single statement but stay in multi mode.
        self._state.buffer.append(line)
        if stripped.endswith(";"):
            statement = "\n".join(self._state.buffer).strip()
            statement = statement.rstrip(";").strip()
            self._state.buffer = []
            try:
                result = self._database.execute(statement)
            except TinyDBError as error:
                self._error_stream.write(format_tinydb_error(error) + "\n")
                self._error_stream.flush()
                return
            self._output_stream.write(format_query_result(result))
            self._output_stream.flush()


# ---------------------------------------------------------------------------
# run_repl
# ---------------------------------------------------------------------------


def run_repl(
    database: Database,
    *,
    input_stream: typing.Optional[typing.TextIO] = None,
    output_stream: typing.Optional[typing.TextIO] = None,
    error_stream: typing.Optional[typing.TextIO] = None,
) -> int:
    """Run the interactive REPL against ``database``.

    Reads from ``input_stream`` (defaults to ``sys.stdin``), writes results
    to ``output_stream`` (defaults to ``sys.stdout``), and errors to
    ``error_stream`` (defaults to ``sys.stderr``). Returns ``0`` on EOF /
    ``exit`` / ``quit``.
    """
    repl = REPL(
        database,
        output_stream=output_stream if output_stream is not None else sys.stdout,
        error_stream=error_stream if error_stream is not None else sys.stderr,
    )
    # cmd.Cmd reads input via ``input(self.prompt)`` by default, which reads
    # from ``sys.stdin``. To support an injected ``input_stream`` we use
    # ``use_rawinput=False`` and pass ``stdin=input_stream`` to cmd.Cmd.
    if input_stream is not None:
        repl.use_rawinput = False
        repl.stdin = input_stream
        # cmd.Cmd writes its prompt to self.stdout before each readline. We
        # route the prompt to the user-provided output_stream (default
        # sys.stdout) so the prompt is NOT read back from input_stream.
        repl.stdout = (
            output_stream if output_stream is not None else sys.stdout
        )
    try:
        repl.cmdloop()
    except KeyboardInterrupt:
        # cmd.Cmd.cmdloop does NOT catch KeyboardInterrupt when
        # use_rawinput is False (the readline path). The REPL.cmdloop
        # override above already swallows KeyboardInterrupt during the
        # loop, but the outer try/except is a defensive net for the rare
        # case it escapes (e.g., during cmdloop setup).
        pass
    return 0


# ---------------------------------------------------------------------------
# Batch statement splitter
# ---------------------------------------------------------------------------


def _split_statements(sql_text: str) -> list[str]:
    """Split ``sql_text`` into individual SQL statements.

    Splits on ``;`` (a line whose stripped form ends with ``;`` triggers a
    boundary), preserves in-statement blank lines (so a multi-line INSERT body
    remains intact), and skips blank lines, whitespace-only lines, and
    whole-line comments (``--`` or ``#``).

    Quoted-string awareness is NOT implemented in WP07: a ``;`` inside a
    quoted string literal will be treated as a statement boundary. This is a
    documented limitation.
    """
    statements: list[str] = []
    current: list[str] = []
    for raw_line in sql_text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped:
            # Blank line: skip unless mid-statement (preserve internal blank).
            if current:
                current.append("")
            continue
        if stripped.startswith("--") or stripped.startswith("#"):
            # Whole-line comment.
            continue
        current.append(line)
        if line.rstrip().endswith(";"):
            joined = "\n".join(current).strip()
            joined = joined.rstrip(";").strip()
            if joined:
                statements.append(joined)
            current = []
    if current:
        joined = "\n".join(current).strip()
        if joined:
            statements.append(joined)
    return statements


def run_batch(
    database: Database,
    sql_text: str,
    *,
    continue_on_error: bool,
    output_stream: typing.Optional[typing.TextIO] = None,
    error_stream: typing.Optional[typing.TextIO] = None,
) -> int:
    """Execute a multi-statement batch from ``sql_text``.

    Splits ``sql_text`` via :func:`_split_statements`, executes each statement
    via ``database.execute``, writes successful results to ``output_stream``
    (followed by a blank line) and failed statements' errors to
    ``error_stream`` (followed by a blank line). When ``continue_on_error`` is
    ``False`` (default), the first failed statement terminates batch
    processing and the function returns ``exit_code_for_error(error)``. When
    ``continue_on_error`` is ``True``, all statements are executed and the
    function returns ``exit_code_for_error(first_error)`` (or ``0`` if no
    error occurred).
    """
    out: typing.TextIO = output_stream if output_stream is not None else sys.stdout
    err: typing.TextIO = error_stream if error_stream is not None else sys.stderr

    first_error: typing.Optional[BaseException] = None
    for statement in _split_statements(sql_text):
        try:
            result = database.execute(statement)
        except TinyDBError as error:
            err.write(format_tinydb_error(error) + "\n\n")
            err.flush()
            if first_error is None:
                first_error = error
            if not continue_on_error:
                return exit_code_for_error(first_error)
            continue
        out.write(format_query_result(result) + "\n")
        out.flush()
    if first_error is not None:
        return exit_code_for_error(first_error)
    return 0


# ---------------------------------------------------------------------------
# main() argparse entry point
# ---------------------------------------------------------------------------


def main(argv: typing.Optional[typing.Sequence[str]] = None) -> int:
    """Command-line entry point shared by ``tinydb`` and ``python -m tinydb``.

    Dispatches to either REPL mode (``tinydb <db_path>``) or batch mode
    (``tinydb <db_path> --sql <file>``). See ``cli-repl`` spec for the full
    argument matrix.
    """
    parser = argparse.ArgumentParser(
        prog="tinydb",
        description="tinydb interactive REPL and batch mode",
    )
    parser.add_argument(
        "db_path",
        nargs="?",
        help="Path to the .db file",
    )
    parser.add_argument(
        "--sql",
        metavar="FILE",
        help="Run statements from FILE (- for stdin) instead of REPL",
    )
    parser.add_argument(
        "--continue-on-error",
        action="store_true",
        help="Continue batch processing after an error",
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="Print the tinydb version and exit",
    )

    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit:
        # argparse raised SystemExit (typically code 2 on usage error).
        # We re-raise so the process exit code matches argparse's convention.
        raise

    out: typing.TextIO = sys.stdout
    err: typing.TextIO = sys.stderr

    if args.version:
        out.write("tinydb 0.1.0\n")
        out.flush()
        return 0

    # Missing path / sql: argparse has already produced a usage error and
    # raised SystemExit(2). The remaining branches require db_path.

    if args.db_path is None:
        parser.error("the following arguments are required: db_path")
        # parser.error raises SystemExit; the line below is unreachable.
        return exit_code_for_error(SystemExit(2))  # pragma: no cover

    # Open the database, then dispatch.
    try:
        database = Database.open(args.db_path)
    except StorageError as error:
        err.write(format_tinydb_error(error) + "\n")
        err.flush()
        return exit_code_for_error(error)
    try:
        if args.sql is None:
            return run_repl(database, input_stream=sys.stdin, output_stream=out, error_stream=err)
        # Batch mode.
        if args.sql == "-":
            sql_text = sys.stdin.read()
        else:
            try:
                with open(args.sql, "r", encoding="utf-8") as f:
                    sql_text = f.read()
            except OSError as error:
                err.write(format_tinydb_error(StorageError(str(error))) + "\n")
                err.flush()
                return exit_code_for_error(error)
        return run_batch(
            database,
            sql_text,
            continue_on_error=args.continue_on_error,
            output_stream=out,
            error_stream=err,
        )
    finally:
        database.close()