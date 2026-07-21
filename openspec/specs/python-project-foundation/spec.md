# Python Project Foundation Specification

## Purpose

Define the installable Python project, zero-runtime-dependency constraint, internal module boundaries, side-effect-free foundation behavior, and baseline documentation and test entry point for tinydb.

## Requirements

### Requirement: Installable Python package foundation
The project SHALL provide an installable Python package named `tinydb` and SHALL require only the Python standard library at runtime. Development and test tooling MUST NOT be declared as runtime dependencies.

#### Scenario: Install and import in a clean runtime environment
- **WHEN** the project is installed in a supported Python environment without third-party runtime packages
- **THEN** importing `tinydb` succeeds without requiring any non-standard-library module

#### Scenario: Runtime dependency metadata is inspected
- **WHEN** a user inspects the package's declared runtime dependencies
- **THEN** no external runtime dependency is declared

### Requirement: Project structure and test entry point
The project SHALL include the `tinydb` package, a separate automated test directory, and a documented command that runs the foundation contract tests. Running those tests MUST NOT require a working SQL parser, database file, storage engine, index, transaction manager, or CLI.

#### Scenario: Foundation tests are run
- **WHEN** a contributor follows the documented test command in a clean development checkout
- **THEN** the package and public foundation contracts are tested without exercising database functionality

### Requirement: Internal module responsibilities
The package SHALL establish distinct internal boundaries for `parser`, `catalog`, `storage`, `executor`, `index`, `transaction`, and `cli`, with responsibilities documented as follows:

- `parser` converts SQL text into syntax representations.
- `catalog` owns schema and metadata models.
- `storage` owns database-file, page, and record persistence primitives.
- `executor` coordinates statement execution across the other internal capabilities.
- `index` owns index structures and index access.
- `transaction` owns transaction state, commit, rollback, and recovery coordination.
- `cli` adapts interactive or command-line input to the public `Database` API. The `tinydb.cli` module exposes the `REPL` class plus the `run_repl` / `run_batch` / `main` entry points and the `format_query_result` / `format_tinydb_error` rendering helpers; the `tinydb.__main__` module re-exports `tinydb.cli.main` so `python -m tinydb` works; `pyproject.toml` declares a `[project.scripts]` entry `tinydb = "tinydb.cli:main"` so `pip install .` produces a `tinydb` console script. The CLI MUST NOT parse SQL, MUST NOT hold `Storage` / `Catalog` / `IndexRegistry` / `TransactionManager` references, and MUST route every statement through `Database.execute`. The CLI is the boundary that converts REPL / batch input into `Database` calls and renders `QueryResult` / `TinyDBError` for the user; the database semantics are owned by the other boundaries.

These boundaries SHALL be present as package structure and behavior. The `parser`, `catalog`, `storage`, `executor`, `index`, `transaction`, and `cli` modules SHALL each implement the documented responsibility when the relevant capability change has been applied.

#### Scenario: Contributor locates a future capability boundary
- **WHEN** a contributor consults the package structure and architecture documentation for one of the named internal capabilities
- **THEN** the corresponding module boundary and its responsibility are identifiable

#### Scenario: CLI boundary is documented with its public-API-only import rule
- **WHEN** a contributor consults the `cli` documentation
- **THEN** the documentation states that the CLI imports only the public `tinydb` package surface (`Database`, `QueryResult`, `TinyDBError` + public subclasses) and the Python standard library, and does not import `parser`, `catalog`, `storage`, `executor`, `index`, `transaction`, or `database`

#### Scenario: `python -m tinydb` is wired to the CLI
- **WHEN** a contributor inspects `tinydb.__main__`
- **THEN** the module imports `tinydb.cli.main` and invokes it without re-implementing any CLI behavior

#### Scenario: Console script is declared in pyproject.toml
- **WHEN** a contributor inspects `pyproject.toml`
- **THEN** a `[project.scripts]` section contains `tinydb = "tinydb.cli:main"`

### Requirement: One-way module dependencies
The package SHALL enforce one-way dependencies in which `Database` is the composition root, `cli` depends only on the public database API, and `executor` may coordinate parser, catalog, storage, index, and transaction boundaries. Parser, catalog, storage, index, and transaction modules MUST NOT depend on `Database`, `cli`, or `executor`; parser MUST NOT access catalog, storage, index, or transaction; and storage MUST NOT depend on SQL syntax or query-plan representations. The `cli` module MUST import only the public `tinydb` package surface (`Database`, `QueryResult`, `TinyDBError` + public subclasses) and the Python standard library; it MUST NOT import `parser`, `catalog`, `storage`, `executor`, `index`, `transaction`, or `database` directly. The `tinydb.__main__` module MUST import only `tinydb.cli` (to invoke `main`) and the Python standard library; it MUST NOT re-implement CLI behavior.

#### Scenario: Internal imports are checked
- **WHEN** the package's internal imports are examined
- **THEN** no prohibited reverse or cross-boundary dependency is present

#### Scenario: CLI boundary is checked
- **WHEN** the CLI module's imports are examined
- **THEN** it uses only the public `tinydb` package surface plus the Python standard library and does not directly import `parser`, `catalog`, `storage`, `executor`, `index`, `transaction`, or `database`

#### Scenario: CLI does not import internal modules
- **WHEN** a boundary test enumerates the modules imported by `tinydb.cli`
- **THEN** every imported name belongs to `tinydb` (only `Database` / `QueryResult` / `TinyDBError` + public subclasses), `argparse`, `cmd` (or an equivalent stdlib REPL helper), `sys`, `os`, `dataclasses`, `typing`, or another part of the Python standard library
- **THEN** no imported name belongs to `parser`, `catalog`, `storage`, `executor`, `index`, `transaction`, or `database`

#### Scenario: Other internal modules do not import CLI
- **WHEN** a boundary test enumerates the modules imported by `tinydb.parser`, `tinydb.catalog`, `tinydb.storage`, `tinydb.executor`, `tinydb.index`, `tinydb.transaction`, and `tinydb.database`
- **THEN** none of them import `tinydb.cli` or `tinydb.__main__`

#### Scenario: `tinydb.__main__` is a thin wrapper
- **WHEN** a test inspects the imports of `tinydb.__main__`
- **THEN** `tinydb.__main__` imports `tinydb.cli.main` (and the Python standard library) and does not implement any CLI behavior of its own

### Requirement: Foundation operations have no database side effects
Importing `tinydb`, constructing public foundation value objects, and constructing a `Database` instance SHALL NOT create or modify a database file, start a transaction, parse SQL, or load CLI behavior. Loading the `tinydb.cli` module SHALL NOT create or modify a database file, parse SQL, or start a transaction; it SHALL NOT open stdin, stdout, or stderr, and SHALL NOT print any output. Loading `tinydb.__main__` SHALL only invoke `tinydb.cli.main()` once Python executes the module as `__main__`; importing `tinydb.__main__` from another module SHALL NOT trigger any side effect beyond the import-time side effects already documented for `tinydb.cli`.

#### Scenario: Package is imported in an empty directory
- **WHEN** `tinydb` is imported while the process is in an empty writable directory
- **THEN** the import creates no files and initiates no database operation

#### Scenario: Database object is constructed
- **WHEN** a caller constructs a `Database` object without executing a statement
- **THEN** no database file is created or modified and no transaction is started

#### Scenario: Loading tinydb.cli has no side effects
- **WHEN** a test imports `tinydb.cli` in an empty writable directory
- **THEN** no database file is created or modified, no SQL is parsed, no transaction is started, and no prompt is printed

#### Scenario: Importing tinydb.__main__ does not invoke main
- **WHEN** a test imports `tinydb.__main__` from another module
- **THEN** `tinydb.cli.main` is not invoked

### Requirement: Foundation documentation
The project SHALL document installation, the foundation test command, the currently available public API contract, the internal module boundaries, and the fact that SQL, persistence, DDL/DML, indexes, transactions, and CLI behavior are not implemented by this change. Documentation MUST NOT present any SQL statement as successfully executable at this stage.

#### Scenario: User reads the project documentation
- **WHEN** a user reviews the installation and API documentation for this foundation
- **THEN** the documented commands and capability status accurately distinguish the available contracts from the explicitly unimplemented database features
