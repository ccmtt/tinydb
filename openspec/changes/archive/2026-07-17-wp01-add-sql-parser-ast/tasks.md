## 1. Source Positions and Diagnostics

- [x] 1.1 Define immutable source-position and half-open source-span value types with zero-based offsets, one-based lines and columns, and an explicit end-of-input position.
- [x] 1.2 Define the internal structured SQL diagnostic model with `lexical` and `syntax` categories, non-empty message, error span, optional actual token or character, and syntax expectation information.
- [x] 1.3 Add focused end-to-end tests for single-line, multiline, and end-of-input span calculation, immutable diagnostic values, and tokenizer-produced lexical versus parser-produced syntax failures.

## 2. Positioned Tokenizer

- [x] 2.1 Define internal token categories and immutable token values for the exact supported keyword set, ASCII unquoted identifiers, integer/decimal/string/boolean literals, operators, punctuation, and explicit end-of-input token.
- [x] 2.2 Implement standard-library-only tokenization with case-insensitive keywords, `[A-Za-z_][A-Za-z0-9_]*` identifiers, `[0-9]+` and `[0-9]+\.[0-9]+` numbers, doubled-quote single-quoted strings, whitespace skipping, and spans on every token.
- [x] 2.3 Implement tokenizer failures for invalid characters, quoted identifiers, comments, malformed decimals, unsupported digit-started forms such as `1e2`, `0x10`, and `1_000`, and unterminated literals without splitting malformed input or returning a successful partial token stream.
- [x] 2.4 Add tokenizer tests for mixed-case keywords, multiline positions, exact identifier and literal forms, escaping, operators and punctuation, EOF, and every unsupported lexical form including `1e2`, `0x10`, `1_000`, and `1.2.3`.

## 3. Immutable AST Model

- [x] 3.1 Define internal immutable base nodes for positioned statements and expressions, plus explicit identifier, literal, unary, binary, and all-columns projection nodes.
- [x] 3.2 Define immutable DDL nodes for `CREATE TABLE`, ordered column definitions and written constraint syntax, and `DROP TABLE` without importing or constructing Catalog types.
- [x] 3.3 Define immutable DML nodes for `INSERT`, `SELECT`, `UPDATE`, and `DELETE`, including ordered projections, values, assignments, optional column lists, and optional filters.
- [x] 3.4 Define distinct immutable syntax-only nodes for `BEGIN`, `COMMIT`, and `ROLLBACK` with no transaction runtime state.
- [x] 3.5 Add parser-produced AST tests covering immutability, ordered child collections, absent optional clauses, `SELECT *` as `AllColumns`, and exact spans for statements and representative nested projection, column, value, assignment, and expression nodes.

## 4. Parser Core and Expressions

- [x] 4.1 Implement the hand-written single-token-lookahead parser core with token consumption helpers that raise structured positioned diagnostics.
- [x] 4.2 Implement the one-statement entry point with arbitrary separating whitespace through tokenization, one optional trailing semicolon, required EOF, and rejection of trailing or multiple statements.
- [x] 4.3 Implement identifiers; integer, decimal, string, and boolean literals; parentheses; and unary `+`/`-` without name binding, type checking, constant evaluation, or data access.
- [x] 4.4 Implement `=`/`!=`/`<>`/`<`/`<=`/`>`/`>=` comparisons and `AND`/`OR`, with unary operators tighter than comparisons, comparisons tighter than `AND`, `AND` tighter than `OR`, and parentheses overriding precedence.
- [x] 4.5 Add parser-core and expression tests for normal and parenthesized precedence, unknown identifiers without Catalog access, optional and repeated semicolons, trailing tokens, multiple statements, incomplete input, and unsupported top-level syntax; diagnostic assertions must include actual token or EOF, exact span, expected syntax, and absence of a returned partial AST.

## 5. DDL Statement Parsing

- [x] 5.1 Implement `CREATE TABLE` parsing for a table name and one or more ordered `<identifier> <INT|FLOAT|TEXT|BOOL>` definitions with written `PRIMARY KEY`, `NOT NULL`, and `UNIQUE` constraint sequences retained as AST data only.
- [x] 5.2 Implement `DROP TABLE` parsing as a distinct AST containing only the written target name and source position metadata.
- [x] 5.3 Add DDL parser tests for all four type spellings, the three constraint forms, mixed-case input, unsupported type spellings, missing names, empty or incomplete column lists, and `DROP TABLE`, asserting that no Catalog or persistent state is touched.

## 6. DML Statement Parsing

- [x] 6.1 Implement `INSERT INTO <identifier> [(<identifier> [, ...])] VALUES (<expression> [, ...])` for one values row, without enforcing Catalog-dependent column/value arity, types, or constraints.
- [x] 6.2 Implement `SELECT (* | <expression> [, ...]) FROM <identifier> [WHERE <expression>]` with exactly one table and no aliases.
- [x] 6.3 Implement `UPDATE <identifier> SET <identifier> = <expression> [, ...] [WHERE <expression>]`.
- [x] 6.4 Implement `DELETE FROM <identifier> [WHERE <expression>]`.
- [x] 6.5 Add DML parser tests for all supported optional forms, including direct `SELECT *`/absent-filter assertions, source order, mismatched insert list lengths, missing assignments, and representative malformed statements.
- [x] 6.6 Add negative tests proving JOIN, aliases, `ORDER BY`, `LIMIT`, `OFFSET`, `GROUP BY`, aggregate-specific syntax, `ALTER TABLE`, and all other unsupported top-level syntax are rejected rather than ignored or stored as unparsed fragments.

## 7. Transaction Syntax Parsing

- [x] 7.1 Implement statement dispatch and parsing for distinct `BEGIN`, `COMMIT`, and `ROLLBACK` AST nodes.
- [x] 7.2 Add direct tests for all three transaction statements and verify in an empty environment that parsing does not create files or inspect, start, commit, roll back, or otherwise alter transaction state.

## 8. Isolation and Contract Regression

- [x] 8.1 Keep tokenizer, parser, source-span, diagnostic, and AST types inside the existing parser boundary and add an architecture check that their imports do not target executor, Catalog, Storage, Index, transaction, CLI, or `Database`.
- [x] 8.2 Add a package-surface regression test proving parser-internal types are not exported from the `tinydb` package root.
- [x] 8.3 Add an empty-directory side-effect test proving tokenization and parsing create no files and modify no database state.
- [x] 8.4 Add a public API regression test proving parser-supported SQL passed to `Database.execute(sql)` still raises `UnsupportedOperationError`, returns no `QueryResult`, and causes no side effect.
- [x] 8.5 Update README, architecture documentation, and their regression tests to state that internal SQL parsing is available while public SQL execution and all other out-of-scope database behaviors remain unavailable.

## 9. Coverage and Final Verification

- [x] 9.1 Maintain an explicit mapping from every `sql-parser-ast` Scenario to at least one direct automated test, and verify the suite still contains at least 20 independently collected tests covering all nine statements and every required lexical, span, diagnostic, precedence, side-effect, and unsupported-syntax case.
- [x] 9.2 Run the parser, documentation, installed-distribution, and existing foundation test suites without a configured Catalog, database file, executor, index, transaction manager, or CLI and resolve all failures within this change's scope.
- [x] 9.3 Inspect runtime dependency metadata and SQL frontend imports to verify no third-party runtime dependency, parser generator, or generated runtime artifact is introduced and all out-of-scope subsystem boundaries remain isolated.
- [x] 9.4 Run `openspec validate wp01-add-sql-parser-ast` and perform a final Requirement/Scenario-to-code/test evidence review confirming zero uncovered Scenarios and no unsupported syntax or execution behavior.
