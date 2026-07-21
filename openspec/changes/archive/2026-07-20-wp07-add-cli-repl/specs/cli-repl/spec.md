# CLI / REPL Specification

## Purpose

Define the internal `tinydb.cli` module that adapts command-line input to the public `Database` API, the `python -m tinydb` and `tinydb` console-script entry points, the interactive REPL with multi-line transaction continuation, the `--sql` batch mode, the `QueryResult` / `TinyDBError` text rendering, the exit-code mapping, and the strict "only the public package surface" import boundary that keeps the CLI from bypassing `Database.execute` to reach internal modules.

## ADDED Requirements

### Requirement: Internal CLI boundary

`tinydb.cli` SHALL be an internal module boundary. Its `REPL` class, `run_repl` / `run_batch` / `main` entry points, `format_query_result` / `format_tinydb_error` helpers, and any helper used to read input, split statements, or render output MUST NOT be part of the `tinydb` package-root public exports and MUST NOT be re-exported by `Database`, `tinydb.__init__`, or any other public surface introduced by this change. The `tinydb.__main__` module is also an internal entry point: it MUST NOT re-export any new public symbol, MUST only call `tinydb.cli.main`, and MUST be reachable as `python -m tinydb`.

#### Scenario: Public package surface excludes CLI symbols
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** no `REPL`, `run_repl`, `run_batch`, `main`, `format_query_result`, or `format_tinydb_error` is declared as a public export

#### Scenario: CLI types are reachable only via the internal module
- **WHEN** a test imports the CLI entry points from `tinydb.cli`
- **THEN** the import succeeds
- **THEN** the same names are not reachable from `tinydb` directly

#### Scenario: `python -m tinydb` entry point exists
- **WHEN** Python loads `tinydb.__main__`
- **THEN** the module calls `tinydb.cli.main()` and exits with the returned status code

### Requirement: CLI dependency isolation

`tinydb.cli` MUST NOT import or call into `tinydb.parser`, `tinydb.catalog`, `tinydb.storage`, `tinydb.executor`, `tinydb.index`, `tinydb.transaction`, or `tinydb.database`. The CLI MUST use only the public `tinydb` package surface (`Database`, `QueryResult`, `TinyDBError`, and the public `TinyDBError` subclasses) plus the Python standard library (`argparse`, `cmd` or an equivalent REPL loop, `sys`, `os`, `dataclasses`, `typing`). The CLI MUST NOT parse SQL, MUST NOT instantiate parser AST nodes, MUST NOT hold a `Storage` / `Catalog` / `IndexRegistry` / `TransactionManager` reference, and MUST NOT bypass `Database.execute` to mutate state directly. The CLI MUST NOT introduce any non-standard-library runtime dependency.

#### Scenario: CLI imports are inspected
- **WHEN** a boundary test enumerates the modules imported by `tinydb.cli`
- **THEN** every imported name belongs to `tinydb` (only `Database` / `QueryResult` / `TinyDBError` + public subclasses), `argparse`, `cmd` (or an equivalent stdlib REPL helper), `sys`, `os`, `dataclasses`, `typing`, or another part of the Python standard library
- **THEN** no imported name belongs to `parser`, `catalog`, `storage`, `executor`, `index`, `transaction`, or `database`

#### Scenario: CLI operations never invoke SQL parsing
- **WHEN** `run_repl` / `run_batch` / `main` runs
- **THEN** no SQL text is tokenized, no parser AST node is constructed, and no internal module other than the public `Database` is invoked to evaluate the statement

#### Scenario: Other internal modules do not import CLI
- **WHEN** a boundary test enumerates the modules imported by `tinydb.executor`, `tinydb.transaction`, `tinydb.parser`, `tinydb.catalog`, `tinydb.storage`, `tinydb.index`, and `tinydb.database`
- **THEN** none of them import `tinydb.cli` or `tinydb.__main__`

### Requirement: Console-script entry point

`pyproject.toml` SHALL declare a `[project.scripts]` entry `tinydb = "tinydb.cli:main"`. After `python -m pip install .`, the `tinydb` console script MUST invoke `tinydb.cli.main` with `argv` set to `sys.argv[1:]`. The `python -m tinydb` entry point MUST invoke the same `tinydb.cli.main` with the same `argv` semantics. Both entry points MUST be observationally identical for every supported command line, including `--version`, `--help`, `<db_path>`, `<db_path> --sql <file>`, and `<db_path> --continue-on-error`.

#### Scenario: Console script is declared in pyproject.toml
- **WHEN** a test reads `pyproject.toml`
- **THEN** a `[project.scripts]` section contains `tinydb = "tinydb.cli:main"`

#### Scenario: `tinydb --version` prints the package version
- **WHEN** a user runs `tinydb --version`
- **THEN** the command writes the `tinydb 0.1.0` banner to stdout and exits with status code `0`

#### Scenario: `python -m tinydb --version` matches `tinydb --version`
- **WHEN** a user runs `python -m tinydb --version` from a process whose working directory is the installed package
- **THEN** the command writes the same `tinydb 0.1.0` banner to stdout and exits with status code `0`

#### Scenario: `tinydb --help` prints usage
- **WHEN** a user runs `tinydb --help`
- **THEN** the command writes a usage line listing the `<db_path>` positional argument and the `--sql` / `--continue-on-error` options, and exits with status code `0`

#### Scenario: Zero third-party runtime dependencies
- **WHEN** a user inspects the installed package's declared runtime dependencies
- **THEN** no third-party runtime dependency is declared (`dependencies = []` in `pyproject.toml`)

### Requirement: QueryResult text rendering

`format_query_result(result: QueryResult) -> str` SHALL render a `QueryResult` as a human-readable table. The output MUST contain a header row listing each `result.columns` entry in order, a separator row of the form `---+----+---` whose width matches the header row, one data row per `result.rows[i]` in order (column values rendered as `str(value)`, with `None` rendered as `NULL`, `True` rendered as `TRUE`, `False` rendered as `FALSE`, and `bytes` rendered as `<bytes: N>` where `N = len(value)`), and a trailing summary line `(empty result)` when `result.rows` is empty and `result.affected_rows == 0` or `(N rows affected)` when `result.rows` is empty and `result.affected_rows > 0`. When `result.rows` is non-empty, the trailing summary line MUST read `(N rows affected)` where `N == len(result.rows)` and the `affected_rows` field of the summary MUST equal `result.affected_rows` for DML-shaped results.

#### Scenario: SELECT result renders header and rows
- **WHEN** `format_query_result` receives a `QueryResult(columns=("id", "name"), rows=((1, "alice"), (2, "bob")), affected_rows=0)`
- **THEN** the output contains the header `id | name`, a separator row, two data rows `1 | alice` and `2 | bob`, and a trailing summary line `(2 rows affected)`

#### Scenario: DML result renders affected_rows summary
- **WHEN** `format_query_result` receives a `QueryResult(columns=(), rows=(), affected_rows=3)`
- **THEN** the output contains the trailing summary line `(3 rows affected)` and no data rows

#### Scenario: Empty SELECT result renders `(empty result)`
- **WHEN** `format_query_result` receives a `QueryResult(columns=("id",), rows=(), affected_rows=0)`
- **THEN** the output contains the trailing summary line `(empty result)`

#### Scenario: NULL values render as `NULL`
- **WHEN** `format_query_result` receives a row containing `None`
- **THEN** the column is rendered as the literal string `NULL`

#### Scenario: Boolean values render as `TRUE` / `FALSE`
- **WHEN** `format_query_result` receives a row containing `True` or `False`
- **THEN** the column is rendered as `TRUE` or `FALSE` respectively

#### Scenario: Bytes values render as `<bytes: N>`
- **WHEN** `format_query_result` receives a row containing `b"\x01\x02\x03"`
- **THEN** the column is rendered as `<bytes: 3>`

### Requirement: TinyDBError text rendering

`format_tinydb_error(error: TinyDBError) -> str` SHALL render a public `TinyDBError` (or any subclass) as `{ErrorClassName}: {str(error)}`. When `error.__cause__` is a `TinyDBError` subclass, the function MUST append a one-line `cause: {CauseClassName}: {str(cause)}` suffix; this recursion MUST terminate after at most three `__cause__` levels deep, MUST NOT recurse into non-`TinyDBError` causes, and MUST NOT recurse into cycles. The function MUST NOT swallow or alter the original exception.

#### Scenario: Top-level error renders class and message
- **WHEN** `format_tinydb_error` receives `InputError("bad SQL")`
- **THEN** the output is `InputError: bad SQL`

#### Scenario: Chained cause renders one-line suffix
- **WHEN** `format_tinydb_error` receives `StateError("bad state")` whose `__cause__` is `UnknownTableError("missing")`
- **THEN** the output is `StateError: bad state; cause: UnknownTableError: missing`

#### Scenario: Three-level cause chain renders
- **WHEN** `format_tinydb_error` receives an error whose `__cause__` has a `TinyDBError` subclass `__cause__` whose `__cause__` is another `TinyDBError` subclass
- **THEN** the output contains three `cause:` suffixes in order

#### Scenario: Deep cause chain is capped
- **WHEN** `format_tinydb_error` receives an error with more than three chained `TinyDBError` causes
- **THEN** the output contains at most three `cause:` suffixes

#### Scenario: Non-TinyDBError cause is not recursed
- **WHEN** `format_tinydb_error` receives `StorageError("disk")` whose `__cause__` is `OSError("errno 5")`
- **THEN** the output is `StorageError: disk` with no `cause:` suffix

#### Scenario: Original exception is not swallowed
- **WHEN** `format_tinydb_error` returns
- **THEN** the original exception object is unchanged (its `__cause__`, `args`, and type are preserved)

### Requirement: REPL basic operation

`run_repl(database: Database, *, input_stream=None, output_stream=None, error_stream=None) -> int` SHALL start an interactive REPL that reads SQL statements from `input_stream` and routes each one through `database.execute(sql)`. The REPL MUST display the prompt `tinydb> ` (with a single trailing space) before each statement, MUST write the rendered `QueryResult` for each successful statement to `output_stream` via `format_query_result`, and MUST write the rendered `TinyDBError` to `error_stream` via `format_tinydb_error` for each failed statement and continue accepting the next statement. The REPL MUST exit with status `0` when `input_stream` reaches EOF (i.e., the user presses Ctrl-D or the input stream is exhausted), when the user types `exit` on its own line, or when the user types `quit` on its own line. The REPL MUST NOT catch or replace any exception other than `TinyDBError` from the `database.execute` call; `KeyboardInterrupt` (Ctrl-C) MUST be handled by re-displaying the prompt and accepting the next statement rather than exiting.

#### Scenario: REPL accepts a SELECT and renders the result
- **WHEN** `run_repl` reads `SELECT 1` from `input_stream`
- **THEN** the `QueryResult` rendered by `format_query_result` is written to `output_stream` and the REPL continues reading

#### Scenario: REPL accepts a CREATE TABLE and renders the result
- **WHEN** `run_repl` reads `CREATE TABLE t (id INT PRIMARY KEY)` from `input_stream`
- **THEN** the `QueryResult` rendered by `format_query_result` is written to `output_stream` and the REPL continues reading

#### Scenario: REPL renders an InputError to error_stream
- **WHEN** `run_repl` reads an invalid SQL statement that raises `InputError` from `database.execute`
- **THEN** the error rendered by `format_tinydb_error` is written to `error_stream` and the REPL continues reading the next statement

#### Scenario: REPL exits cleanly on EOF
- **WHEN** `input_stream` reaches EOF
- **THEN** `run_repl` returns `0` and the `Database` handle is left in its current state

#### Scenario: REPL exits on `exit` or `quit`
- **WHEN** `run_repl` reads the line `exit` or `quit`
- **THEN** `run_repl` returns `0` immediately

#### Scenario: REPL handles KeyboardInterrupt without exiting
- **WHEN** a `KeyboardInterrupt` is raised during `input_stream` reading
- **THEN** `run_repl` re-displays the prompt and continues accepting the next statement instead of exiting

### Requirement: REPL multi-line transaction mode

When the REPL is in `single-line` mode (the default after a previous `COMMIT` / `ROLLBACK` / `Database.open` or after a successful autocommit statement), the prompt MUST be `tinydb> ` and each non-empty line MUST be sent to `database.execute` individually. After `database.execute("BEGIN")` returns successfully, the REPL MUST transition to `multi-line` mode where the prompt becomes `tinydb*> ` (with a single trailing space) and input lines are accumulated until a line whose trimmed text equals `COMMIT` or `ROLLBACK` is observed, at which point the accumulated buffer is sent to `database.execute` as a single statement and the REPL returns to `single-line` mode. The multi-line buffer MAY also be terminated by a `;` at the end of a line; in that case the partial statement is sent to `database.execute` and the REPL stays in `multi-line` mode until `COMMIT` or `ROLLBACK` is observed.

#### Scenario: REPL enters multi-line mode after BEGIN
- **WHEN** `run_repl` reads `BEGIN` and the call returns a `QueryResult((), (), 0)`
- **THEN** subsequent reads use the prompt `tinydb*> `

#### Scenario: REPL exits multi-line mode after COMMIT
- **WHEN** the REPL is in `multi-line` mode and reads a line equal to `COMMIT` (after at least one prior accumulated line)
- **THEN** the accumulated buffer is sent to `database.execute` and the REPL returns to `single-line` mode with the prompt `tinydb> `

#### Scenario: REPL exits multi-line mode after ROLLBACK
- **WHEN** the REPL is in `multi-line` mode and reads a line equal to `ROLLBACK` (after at least one prior accumulated line)
- **THEN** the accumulated buffer is sent to `database.execute` and the REPL returns to `single-line` mode with the prompt `tinydb> `

#### Scenario: REPL executes a multi-line INSERT
- **WHEN** the REPL is in `multi-line` mode and reads `INSERT INTO t (id, name) VALUES (1, 'alice')` followed by `COMMIT`
- **THEN** the inserted row is visible to a subsequent `SELECT` issued in `single-line` mode and the REPL returns to `single-line` mode

#### Scenario: REPL rolls back a multi-line INSERT
- **WHEN** the REPL is in `multi-line` mode and reads `INSERT INTO t (id, name) VALUES (2, 'bob')` followed by `ROLLBACK`
- **THEN** the inserted row is not visible to a subsequent `SELECT` issued in `single-line` mode and the REPL returns to `single-line` mode

#### Scenario: REPL autocommit statements stay in single-line mode
- **WHEN** the REPL is in `single-line` mode and reads `INSERT INTO t (id, name) VALUES (3, 'carol')` (no surrounding `BEGIN`)
- **THEN** the statement is executed as an autocommit transaction and the REPL remains in `single-line` mode

### Requirement: Batch mode

`run_batch(database: Database, sql_text: str, *, continue_on_error: bool, output_stream=None, error_stream=None) -> int` SHALL split `sql_text` into individual statements by splitting on `;` (preserving order, skipping empty / whitespace-only / `--` / `#` line-comment statements), and execute each non-empty statement in order by calling `database.execute(statement)`. For each successful statement, the rendered `QueryResult` MUST be written to `output_stream` followed by a blank line. For each failed statement, the rendered `TinyDBError` MUST be written to `error_stream` followed by a blank line. When `continue_on_error` is `False` (the default), the first failed statement MUST terminate batch processing and the function MUST return a non-zero status code (the `exit_code_for_error` translation of the failed error's class). When `continue_on_error` is `True`, batch processing MUST continue past failed statements and the function MUST return the `exit_code_for_error` translation of the first failed statement (or `0` if all statements succeed).

#### Scenario: Batch executes a sequence of statements
- **WHEN** `run_batch` receives `sql_text = "CREATE TABLE t (id INT PRIMARY KEY); INSERT INTO t (id) VALUES (1); SELECT * FROM t;"`
- **THEN** three statements are sent to `database.execute` in order and three rendered results are written to `output_stream`

#### Scenario: Batch terminates on first error by default
- **WHEN** `run_batch` receives `sql_text = "SELECT 1; SELECT * FROM missing; SELECT 2;"` with `continue_on_error=False`
- **THEN** the second statement raises a `TinyDBError` (because the `missing` table does not exist), the function returns a non-zero status code, and the third statement is not executed

#### Scenario: Batch continues on error when continue_on_error is True
- **WHEN** `run_batch` receives `sql_text = "SELECT 1; SELECT * FROM missing; SELECT 2;"` with `continue_on_error=True`
- **THEN** all three statements are sent to `database.execute`, the error from the second is written to `error_stream`, the third statement is still executed, and the function returns the `exit_code_for_error` translation of the first failure

#### Scenario: Batch ignores comments and blank lines
- **WHEN** `run_batch` receives `sql_text = "-- this is a comment\n\n# another comment\nSELECT 1;"`
- **THEN** only the `SELECT 1` statement is sent to `database.execute` and the comment lines are not parsed as statements

#### Scenario: Batch exit code matches the error class
- **WHEN** `run_batch` returns from a failure caused by an `InputError`
- **THEN** the function returns `2` (the documented exit code for `InputError` / `StateError` / `ConstraintError`)

### Requirement: Command-line argument parsing

`main(argv: Optional[Sequence[str]] = None) -> int` SHALL parse `argv` (defaulting to `sys.argv[1:]`) using the Python standard library `argparse` module and dispatch to either REPL mode or batch mode. The supported syntax is `tinydb <db_path> [options]`. The supported flags are:

- `--sql <file>`: when present, switch to batch mode and read SQL from `<file>` (use `--sql -` to read from stdin). If `<file>` is missing, the function MUST write an error to `error_stream` and return `2`. In batch mode the REPL is not started.
- `--continue-on-error`: when present, pass `continue_on_error=True` to `run_batch`. Ignored when not in batch mode.
- `--version`: when present, write the `tinydb 0.1.0` banner to `output_stream` and return `0`. No other action is taken.
- `--help`: when present, write the usage line and option descriptions to `output_stream` and return `0`. No other action is taken.

When `<db_path>` is missing and `--sql` is not present, the function MUST write a usage error to `error_stream` and return `2`. When neither `--version` nor `--help` is present, the function MUST open `<db_path>` via `Database.open(path)`, dispatch to either REPL or batch, and call `Database.close()` on exit.

#### Scenario: REPL mode opens the database and starts the REPL
- **WHEN** `main(["app.db"])` is called
- **THEN** `Database.open("app.db")` is invoked, the REPL runs, and `Database.close()` is called on exit

#### Scenario: Batch mode reads from a SQL file
- **WHEN** `main(["app.db", "--sql", "schema.sql"])` is called and `schema.sql` contains `CREATE TABLE t (id INT PRIMARY KEY)`
- **THEN** `Database.open("app.db")` is invoked, `run_batch` executes the SQL, and `Database.close()` is called on exit

#### Scenario: Batch mode reads from stdin
- **WHEN** `main(["app.db", "--sql", "-"])` is called
- **THEN** the SQL text is read from stdin and dispatched through `run_batch`

#### Scenario: Missing path returns 2
- **WHEN** `main([])` is called
- **THEN** a usage error is written to `error_stream` and the function returns `2`

#### Scenario: Missing --sql file returns 3
- **WHEN** `main(["app.db", "--sql", "missing.sql"])` is called and `missing.sql` does not exist
- **THEN** an error is written to `error_stream` and the function returns `3`

#### Scenario: --continue-on-error propagates to run_batch
- **WHEN** `main(["app.db", "--sql", "schema.sql", "--continue-on-error"])` is called
- **THEN** `run_batch` is called with `continue_on_error=True`

#### Scenario: --version short-circuits other actions
- **WHEN** `main(["--version"])` is called
- **THEN** the `tinydb 0.1.0` banner is written to `output_stream` and the function returns `0` without opening any database

#### Scenario: --help short-circuits other actions
- **WHEN** `main(["--help"])` is called
- **THEN** the usage line is written to `output_stream` and the function returns `0` without opening any database

### Requirement: Exit code mapping

`main` and `run_batch` SHALL map `TinyDBError` subclasses and `OSError` to a documented exit code:

- `InputError`, `StateError`, `ConstraintError`, and `argparse.ArgumentError` → `2`
- `StorageError` and any `OSError` (including `FileNotFoundError` from a missing `--sql` file) → `3`
- `UnsupportedOperationError` → `4`
- `InternalError` → `5`
- All other `TinyDBError` subclasses (including any future subclass not listed above) → `5`
- Successful exit → `0`

The mapping MUST be exposed by the CLI module as a documented function (e.g., `exit_code_for_error(error: BaseException) -> int`) that returns the integer exit code for a given exception. The mapping MUST be the single source of truth for exit codes; `main` and `run_batch` MUST NOT maintain their own exit-code literals.

#### Scenario: InputError returns 2
- **WHEN** `run_batch` is processing a statement that raises `InputError`
- **THEN** the batch function returns `2`

#### Scenario: StateError returns 2
- **WHEN** `run_batch` is processing a statement that raises `StateError`
- **THEN** the batch function returns `2`

#### Scenario: StorageError returns 3
- **WHEN** `main(["app.db"])` is called and `Database.open` raises `StorageError`
- **THEN** the error is written to `error_stream` and `main` returns `3`

#### Scenario: UnsupportedOperationError returns 4
- **WHEN** `run_batch` is processing a statement that raises `UnsupportedOperationError`
- **THEN** the batch function returns `4`

#### Scenario: Successful REPL returns 0
- **WHEN** `run_repl` exits cleanly via `exit`, `quit`, or EOF
- **THEN** the function returns `0`

#### Scenario: InternalError returns 5
- **WHEN** `run_batch` is processing a statement that raises `InternalError`
- **THEN** the batch function returns `5`

#### Scenario: exit_code_for_error is the single source of truth
- **WHEN** a test inspects the `main` and `run_batch` source for numeric exit-code literals
- **THEN** the literals `2`, `3`, `4`, `5` appear only inside `exit_code_for_error` and not inside `main` or `run_batch`

### Requirement: CLI does not modify the public package surface

The `tinydb` package-root public export set MUST remain `Database`, `QueryResult`, `TinyDBError`, `InputError`, `StateError`, `ConstraintError`, `StorageError`, `UnsupportedOperationError`, and `InternalError` after the CLI change. The CLI MUST NOT add a new public symbol to `tinydb.__init__.__all__`. The CLI MUST NOT modify `Database`, `QueryResult`, or any `TinyDBError` subclass. The CLI MUST NOT modify the public `Database.execute` or `Database.open` signatures. The CLI MUST NOT add a new public exception class to the `tinydb` package root.

#### Scenario: Public package surface is unchanged
- **WHEN** a test compares `tinydb.__all__` before and after the CLI change
- **THEN** the two sets are equal

#### Scenario: CLI does not add a new public symbol
- **WHEN** a test inspects `tinydb.__init__.__all__`
- **THEN** no CLI entry point (`REPL`, `run_repl`, `run_batch`, `main`, `format_query_result`, `format_tinydb_error`) is in the public set

### Requirement: CLI test coverage

The change SHALL provide automated CLI tests that directly exercise: the `format_query_result` rendering (header, separator, rows, NULL, TRUE / FALSE, `<bytes: N>`, empty `rows`, and both `(empty result)` / `(N rows affected)` summary lines); the `format_tinydb_error` rendering (top-level, one / two / three-level `__cause__` chains, depth cap, non-`TinyDBError` causes, original exception preserved); the `run_repl` prompt, `database.execute` routing, error / result stream separation, EOF / `exit` / `quit` exit, `KeyboardInterrupt` handling, and multi-line transaction continuation through `BEGIN` ... `COMMIT` / `ROLLBACK`; the `run_batch` statement split, comment handling, default fail-fast vs. `--continue-on-error`, and exit-code mapping; the `main` argparse parsing (REPL mode, batch mode with `--sql` / `--continue-on-error`, `--version`, `--help`, missing path, missing `--sql` file); the `python -m tinydb` and `tinydb` console-script equivalence; the boundary isolation of `tinydb.cli` (no parser, no catalog, no storage, no executor, no index, no transaction, no Database, no package root). Each test SHALL provide direct evidence for at least one scenario's `THEN` clause in this specification.

#### Scenario: CLI test suite is enumerated
- **WHEN** the automated CLI tests for this change are collected
- **THEN** the suite includes format, REPL, batch, `main`, `python -m tinydb` / console-script, and boundary-isolation tests

#### Scenario: CLI tests run without parser or internal storage
- **WHEN** the CLI test suite runs without a configured parser, catalog, storage, index, transaction, or internal `Database` module
- **THEN** the suite passes using only the public `tinydb` package surface plus the Python standard library
