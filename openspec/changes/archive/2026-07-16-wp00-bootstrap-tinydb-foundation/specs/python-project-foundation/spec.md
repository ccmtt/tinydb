## ADDED Requirements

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
- `cli` adapts interactive or command-line input to the public database API.

These boundaries SHALL be present as package structure and documentation only; this change MUST NOT implement their database behavior.

#### Scenario: Contributor locates a future capability boundary
- **WHEN** a contributor consults the package structure and architecture documentation for one of the named internal capabilities
- **THEN** the corresponding module boundary and its responsibility are identifiable

#### Scenario: Bootstrap package is inspected for database behavior
- **WHEN** the foundation artifact is inspected before later capability changes are applied
- **THEN** the internal boundaries contain no functional SQL parsing, catalog mutation, persistence, statement execution, index operation, transaction processing, or CLI interaction

### Requirement: One-way module dependencies
The package SHALL enforce one-way dependencies in which `Database` is the composition root, `cli` depends only on the public database API, and `executor` may coordinate parser, catalog, storage, index, and transaction boundaries. Parser, catalog, storage, index, and transaction modules MUST NOT depend on `Database`, `cli`, or `executor`; parser MUST NOT access catalog, storage, index, or transaction; and storage MUST NOT depend on SQL syntax or query-plan representations.

#### Scenario: Internal imports are checked
- **WHEN** the package's internal imports are examined
- **THEN** no prohibited reverse or cross-boundary dependency is present

#### Scenario: CLI boundary is checked
- **WHEN** the CLI module's imports are examined
- **THEN** it uses the public database API and does not directly import parser, catalog, storage, executor, index, or transaction internals

### Requirement: Foundation operations have no database side effects
Importing `tinydb`, constructing public foundation value objects, and constructing a `Database` instance SHALL NOT create or modify a database file, start a transaction, parse SQL, or load CLI behavior.

#### Scenario: Package is imported in an empty directory
- **WHEN** `tinydb` is imported while the process is in an empty writable directory
- **THEN** the import creates no files and initiates no database operation

#### Scenario: Database object is constructed
- **WHEN** a caller constructs a `Database` object without executing a statement
- **THEN** no database file is created or modified and no transaction is started

### Requirement: Foundation documentation
The project SHALL document installation, the foundation test command, the currently available public API contract, the internal module boundaries, and the fact that SQL, persistence, DDL/DML, indexes, transactions, and CLI behavior are not implemented by this change. Documentation MUST NOT present any SQL statement as successfully executable at this stage.

#### Scenario: User reads the project documentation
- **WHEN** a user reviews the installation and API documentation for this foundation
- **THEN** the documented commands and capability status accurately distinguish the available contracts from the explicitly unimplemented database features
