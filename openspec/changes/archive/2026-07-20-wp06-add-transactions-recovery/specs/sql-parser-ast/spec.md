# sql-parser-ast delta (WP06 transactions)

## MODIFIED Requirements

### Requirement: Transaction statement ASTs

`BEGIN`, `COMMIT`, and `ROLLBACK` SHALL be parsed into frozen, positioned AST nodes `BeginStatement`, `CommitStatement`, and `RollbackStatement` inside `tinydb.parser`. Each of the three AST nodes SHALL have an empty field set (only the inherited `span` field). None of the three AST types SHALL be added to the `tinydb` package-root public exports. The parser MUST reject `BEGIN TRANSACTION`, `COMMIT WORK`, `ROLLBACK WORK`, `START TRANSACTION`, and any other alias for the three keywords with a `SQLDiagnostic(category="syntax")`. The parser MUST also reject any trailing token after `BEGIN` / `COMMIT` / `ROLLBACK` (other than `;` / EOF / whitespace) with the same diagnostic. The parser SHALL continue to NOT accept `SAVEPOINT`, nested-transaction keywords, or any other transaction-control variant.

#### Scenario: BEGIN is represented as BeginStatement
- **WHEN** the parser tokenizes and parses `BEGIN`
- **THEN** the resulting AST node is a `BeginStatement` carrying only the position span

#### Scenario: COMMIT is represented as CommitStatement
- **WHEN** the parser tokenizes and parses `COMMIT`
- **THEN** the resulting AST node is a `CommitStatement` carrying only the position span

#### Scenario: ROLLBACK is represented as RollbackStatement
- **WHEN** the parser tokenizes and parses `ROLLBACK`
- **THEN** the resulting AST node is a `RollbackStatement` carrying only the position span

#### Scenario: BEGIN with trailing semicolon parses
- **WHEN** the parser tokenizes and parses `BEGIN;`
- **THEN** the resulting AST node is a `BeginStatement` and the trailing `;` is consumed

#### Scenario: COMMIT with trailing semicolon parses
- **WHEN** the parser tokenizes and parses `COMMIT;`
- **THEN** the resulting AST node is a `CommitStatement` and the trailing `;` is consumed

#### Scenario: ROLLBACK with trailing semicolon parses
- **WHEN** the parser tokenizes and parses `ROLLBACK;`
- **THEN** the resulting AST node is a `RollbackStatement` and the trailing `;` is consumed

#### Scenario: BEGIN TRANSACTION is rejected
- **WHEN** the parser tokenizes and parses `BEGIN TRANSACTION`
- **THEN** the parser raises a `SQLDiagnostic(category="syntax")` and no AST node is produced

#### Scenario: COMMIT WORK is rejected
- **WHEN** the parser tokenizes and parses `COMMIT WORK`
- **THEN** the parser raises a `SQLDiagnostic(category="syntax")` and no AST node is produced

#### Scenario: ROLLBACK WORK is rejected
- **WHEN** the parser tokenizes and parses `ROLLBACK WORK`
- **THEN** the parser raises a `SQLDiagnostic(category="syntax")` and no AST node is produced

#### Scenario: START TRANSACTION is rejected
- **WHEN** the parser tokenizes and parses `START TRANSACTION`
- **THEN** the parser raises a `SQLDiagnostic(category="syntax")` and no AST node is produced

#### Scenario: BEGIN followed by an unexpected token is rejected
- **WHEN** the parser tokenizes and parses `BEGIN x` (or any other non-`;` / EOF / whitespace trailing token)
- **THEN** the parser raises a `SQLDiagnostic(category="syntax")` and no AST node is produced

#### Scenario: COMMIT followed by an unexpected token is rejected
- **WHEN** the parser tokenizes and parses `COMMIT x`
- **THEN** the parser raises a `SQLDiagnostic(category="syntax")` and no AST node is produced

#### Scenario: ROLLBACK followed by an unexpected token is rejected
- **WHEN** the parser tokenizes and parses `ROLLBACK x`
- **THEN** the parser raises a `SQLDiagnostic(category="syntax")` and no AST node is produced

#### Scenario: Transaction AST nodes are not exported from the package root
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** `BeginStatement`, `CommitStatement`, and `RollbackStatement` are not declared as public exports