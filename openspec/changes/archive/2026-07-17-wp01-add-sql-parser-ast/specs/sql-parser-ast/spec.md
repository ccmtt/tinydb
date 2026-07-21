## ADDED Requirements

### Requirement: Positioned SQL tokenization
The SQL frontend SHALL tokenize the supported SQL subset into an ordered token stream ending with an explicit end-of-input token. Each token MUST identify its token category, preserve the value needed to construct the AST, and expose a half-open source span. Span offsets MUST be zero-based; line and column numbers MUST be one-based; and the end-of-input token MUST identify the position immediately after the last input character. SQL keywords MUST be recognized case-insensitively, whitespace MUST NOT produce semantic tokens, and tokenization MUST NOT access database state.

#### Scenario: Mixed-case SQL is tokenized with positions
- **WHEN** the tokenizer receives a supported statement whose keywords use mixed letter case and whose tokens span more than one line
- **THEN** it produces the same keyword categories as the canonical uppercase spelling
- **THEN** every produced token and the end-of-input token identify their positions in the original SQL text

#### Scenario: Identifier and literal values remain distinguishable
- **WHEN** the tokenizer receives identifiers, numeric literals, string literals, operators, and punctuation used by a supported statement
- **THEN** it emits distinct token categories and preserves the values required to represent those elements in the AST

#### Scenario: Invalid character stops tokenization
- **WHEN** the tokenizer encounters a character that cannot begin any token in the supported SQL subset
- **THEN** tokenization fails with a lexical diagnostic at that character instead of skipping it or returning a successful partial token stream

### Requirement: Supported lexical grammar
The tokenizer SHALL recognize unquoted identifiers matching ASCII `[A-Za-z_][A-Za-z0-9_]*`; integer literals matching `[0-9]+`; decimal literals matching `[0-9]+\.[0-9]+`; and single-quoted string literals in which a doubled single quote represents one quote character. It SHALL recognize the case-insensitive keywords `CREATE`, `TABLE`, `DROP`, `INSERT`, `INTO`, `VALUES`, `SELECT`, `FROM`, `WHERE`, `UPDATE`, `SET`, `DELETE`, `BEGIN`, `COMMIT`, `ROLLBACK`, `PRIMARY`, `KEY`, `NOT`, `NULL`, `UNIQUE`, `INT`, `FLOAT`, `TEXT`, `BOOL`, `TRUE`, `FALSE`, `AND`, and `OR`; punctuation `(`, `)`, `,`, `;`, `*`; and operators `+`, `-`, `=`, `!=`, `<>`, `<`, `<=`, `>`, and `>=`. Quoted identifiers, comments, other literal forms, and malformed numeric or string literals MUST fail rather than being normalized or split into multiple otherwise valid tokens. In particular, a digit-started sequence immediately followed by an identifier character, underscore, or additional decimal point—such as `1e2`, `0x10`, `1_000`, or `1.2.3`—MUST fail as one malformed numeric input.

#### Scenario: Exact literal and identifier forms are represented
- **WHEN** the tokenizer receives an ASCII identifier, integer, decimal, escaped single-quoted string, `TRUE`, or `FALSE` used by a supported statement
- **THEN** it emits the required category and decoded or preserved value with the correct source span

#### Scenario: Unsupported lexical form is rejected
- **WHEN** the tokenizer receives a quoted identifier, comment marker, digit-started unsupported numeric form, malformed decimal literal, or unterminated string literal
- **THEN** it fails with a lexical diagnostic at the first invalid or unterminated position and returns no successful token stream

### Requirement: Single-statement parsing contract
The SQL frontend SHALL use a hand-written parser to transform exactly one supported SQL statement into one AST statement node. The parser SHALL accept arbitrary separating whitespace and at most one optional trailing semicolon, and MUST require end-of-input after that semicolon or the completed statement. It MUST NOT silently accept trailing tokens, multiple statements, or a partial parse.

#### Scenario: Statement with optional terminator parses
- **WHEN** a caller parses a supported statement with or without one trailing semicolon
- **THEN** parsing succeeds with one statement AST representing the same SQL statement

#### Scenario: Multiple statements are rejected
- **WHEN** the input contains a second statement after a completed supported statement
- **THEN** parsing fails at the first token after the optional terminator and returns no partial AST

#### Scenario: Repeated terminator is rejected
- **WHEN** the input contains a second semicolon after an otherwise complete statement
- **THEN** parsing fails at the second semicolon and returns no partial AST

#### Scenario: Trailing unsupported clause is rejected
- **WHEN** a supported statement is followed by tokens for an unsupported clause such as `ORDER BY`, `LIMIT`, `OFFSET`, or `GROUP BY`
- **THEN** parsing fails at the trailing clause instead of omitting it from an otherwise successful AST

#### Scenario: Unsupported top-level statement is rejected
- **WHEN** a caller parses an unsupported top-level statement such as `ALTER TABLE`
- **THEN** parsing fails with a syntax diagnostic at the first unsupported keyword and returns no AST

### Requirement: Explicit immutable and positioned AST
The SQL frontend SHALL represent statements, clauses, expressions, identifiers, literals, column definitions, and assignments with explicit immutable value nodes rather than unstructured mappings or unparsed SQL fragments. Ordered SQL elements MUST preserve source order, optional clauses MUST be structurally distinguishable from present clauses, and every AST node MUST expose a source span covering the syntax represented by that node. Parser and AST types MUST remain internal and MUST NOT be added to the `tinydb` package-root public exports.

#### Scenario: Parsed structure preserves order and spans
- **WHEN** a supported statement contains multiple projections, column definitions, values, or assignments
- **THEN** its AST contains explicit nodes in source order and each node identifies the span of its corresponding SQL text

#### Scenario: Caller attempts to mutate an AST
- **WHEN** a caller attempts to replace an AST node field or mutate an ordered child collection
- **THEN** the operation raises an exception and the original AST remains unchanged

#### Scenario: Public package surface is inspected
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** tokenizer, parser, token, source-span, and AST node types are not declared as package-root public exports

### Requirement: DDL statement ASTs
The parser SHALL produce distinct AST statement nodes for `CREATE TABLE` and `DROP TABLE`. `CREATE TABLE` syntax SHALL be `CREATE TABLE <identifier> (<column-definition> [, ...])`, where a column definition is `<identifier> <type>` followed by zero or more written `PRIMARY KEY`, `NOT NULL`, or `UNIQUE` constraints, and `<type>` is exactly one of `INT`, `FLOAT`, `TEXT`, or `BOOL`. The AST MUST preserve the table name, ordered column definitions, type token, and written constraint sequence. `DROP TABLE` syntax SHALL be `DROP TABLE <identifier>` and its AST MUST preserve the target table name. Parsing MUST NOT determine Catalog-dependent name existence, duplicate or conflicting constraints, or any type or constraint semantics, and MUST NOT create, change, or remove Catalog objects.

#### Scenario: CREATE TABLE is represented
- **WHEN** a caller parses a `CREATE TABLE` statement with multiple `INT`, `FLOAT`, `TEXT`, or `BOOL` column definitions and `PRIMARY KEY`, `NOT NULL`, or `UNIQUE` constraints
- **THEN** the result is a create-table AST containing the table name and all written column components in source order
- **THEN** no table or Catalog metadata is created

#### Scenario: DROP TABLE is represented
- **WHEN** a caller parses a syntactically valid `DROP TABLE` statement
- **THEN** the result is a drop-table AST containing the target table name
- **THEN** no table or persistent state is removed

#### Scenario: CREATE TABLE is incomplete
- **WHEN** a `CREATE TABLE` statement omits its table name, column list, or a required column-definition element
- **THEN** parsing fails at the missing or unexpected syntax and returns no AST

#### Scenario: Unsupported type spelling is rejected syntactically
- **WHEN** a `CREATE TABLE` column definition uses a type spelling other than `INT`, `FLOAT`, `TEXT`, or `BOOL`
- **THEN** parsing fails at that type token without accessing a Catalog

### Requirement: INSERT statement AST
The parser SHALL produce an insert AST for `INSERT` statements. The AST MUST preserve the target table, an optional ordered target-column list, and one ordered row of value expressions. Parsing an insert MUST NOT resolve table or column names, check types or constraints, or write any row.

#### Scenario: INSERT with explicit columns is represented
- **WHEN** a caller parses an `INSERT` statement containing an explicit target-column list and values
- **THEN** the insert AST preserves the table, columns, and values in their written order

#### Scenario: INSERT without explicit columns is represented
- **WHEN** a caller parses a supported `INSERT` statement that omits the target-column list
- **THEN** the insert AST structurally records that no column list was supplied and preserves the values

#### Scenario: INSERT has mismatched list lengths
- **WHEN** an `INSERT` statement has different numbers of target columns and values but is otherwise syntactically valid
- **THEN** parsing produces an insert AST without performing the Catalog-dependent arity validation

### Requirement: SELECT statement AST
The parser SHALL produce a select AST for `SELECT (* | <expression> [, ...]) FROM <identifier> [WHERE <expression>]`. It MUST preserve either the all-columns projection or an ordered expression-projection list, exactly one source table, and an optional `WHERE` expression. This change MUST NOT parse JOIN, aliases, ordering, pagination, grouping, or aggregate-specific clauses and MUST NOT read rows or produce a query result.

#### Scenario: SELECT projection and filter are represented
- **WHEN** a caller parses a supported `SELECT` with multiple projections, one source table, and a `WHERE` expression
- **THEN** the select AST preserves the projection order, table name, and filter expression structure

#### Scenario: SELECT all columns is represented
- **WHEN** a caller parses `SELECT *` from one table without a `WHERE` clause
- **THEN** the select AST distinguishes the all-columns projection and records that the filter is absent

#### Scenario: JOIN is rejected
- **WHEN** a `SELECT` statement contains a JOIN clause
- **THEN** parsing fails at the unsupported JOIN syntax and no select AST is returned

### Requirement: UPDATE and DELETE statement ASTs
The parser SHALL produce distinct AST nodes for `UPDATE` and `DELETE`. An update AST MUST preserve the target table, one or more ordered column assignments, and an optional `WHERE` expression. A delete AST MUST preserve the target table and an optional `WHERE` expression. Parsing either statement MUST NOT resolve names, modify rows, enforce constraints, or interact with indexes.

#### Scenario: UPDATE assignments and filter are represented
- **WHEN** a caller parses a supported `UPDATE` with multiple assignments and a `WHERE` expression
- **THEN** the update AST preserves the table, assignment order, assigned expressions, and filter structure

#### Scenario: DELETE without filter is represented
- **WHEN** a caller parses a supported `DELETE` without a `WHERE` clause
- **THEN** the delete AST preserves the target table and structurally records that the filter is absent

#### Scenario: UPDATE has no assignment
- **WHEN** an `UPDATE` statement omits its required assignment after `SET`
- **THEN** parsing fails at the missing assignment and returns no AST

### Requirement: Transaction statement ASTs without transaction behavior
The parser SHALL map `BEGIN`, `COMMIT`, and `ROLLBACK` to three distinct transaction-statement AST node types. These nodes MUST represent syntax only; parsing them MUST NOT start, commit, roll back, inspect, or otherwise alter a transaction.

#### Scenario: BEGIN is represented without starting a transaction
- **WHEN** a caller parses a syntactically valid `BEGIN` statement
- **THEN** the result is a begin-statement AST and no transaction is started

#### Scenario: COMMIT is represented without committing a transaction
- **WHEN** a caller parses a syntactically valid `COMMIT` statement
- **THEN** the result is a commit-statement AST and no transaction state is changed

#### Scenario: ROLLBACK is represented without rolling back a transaction
- **WHEN** a caller parses a syntactically valid `ROLLBACK` statement
- **THEN** the result is a rollback-statement AST and no transaction state is changed

### Requirement: Expression structure and precedence
For expressions used by the supported DML statements, the parser SHALL represent identifiers; integer, decimal, string, and boolean literals; parentheses; unary `+` and `-`; comparison `=`, `!=`, `<>`, `<`, `<=`, `>`, and `>=`; and boolean `AND` and `OR` as explicit AST nodes. Parentheses MUST override normal binding, unary operations MUST bind more tightly than comparisons, comparisons MUST bind more tightly than `AND`, and `AND` MUST bind more tightly than `OR`. Parsing expressions MUST NOT perform name binding, type checking, constant evaluation, aggregate evaluation, or data access.

#### Scenario: Boolean precedence is preserved
- **WHEN** a caller parses a `WHERE` expression containing comparisons joined by both `AND` and `OR` without overriding parentheses
- **THEN** the AST groups comparisons before boolean operations and groups `AND` before `OR`

#### Scenario: Parentheses override precedence
- **WHEN** a caller parses an expression whose parentheses specify a grouping different from normal precedence
- **THEN** the AST preserves the parenthesized grouping

#### Scenario: Expression contains unknown names
- **WHEN** a syntactically valid expression refers to names that no Catalog currently defines
- **THEN** parsing still produces the expression AST without attempting name resolution

### Requirement: Structured syntax diagnostics
Expected tokenizer and parser failures SHALL produce a structured diagnostic with category `lexical` or `syntax`, a non-empty human-readable message, the error source span, the actual token or character when one exists, and expected-token or expected-construct information for syntax failures. The SQL frontend MUST stop at the first determined error, MUST NOT return a partial AST, and MUST NOT expose a raw implementation exception as the only diagnostic. This change MUST NOT connect parser failures to `Database.execute(sql)` or enable successful SQL execution.

#### Scenario: Unexpected token reports its location
- **WHEN** the parser encounters a token that is invalid at the current grammar position
- **THEN** parsing fails with a diagnostic identifying that token, its source position, and the expected syntax
- **THEN** no partial AST is returned

#### Scenario: Missing token at end of input reports EOF
- **WHEN** a statement ends before a required token or construct appears
- **THEN** parsing fails with a diagnostic whose position identifies the end of the original input and describes the missing syntax

#### Scenario: Unterminated literal reports its start
- **WHEN** tokenization encounters a string literal that is not terminated before end-of-input
- **THEN** it fails with a diagnostic locating the unterminated literal and returns no successful token stream or AST

#### Scenario: Lexical and syntax failures are distinguishable
- **WHEN** tokenization fails on an illegal character and parsing separately fails on an unexpected valid token
- **THEN** the diagnostics have categories `lexical` and `syntax` respectively and each has a non-empty message and source span

### Requirement: SQL frontend remains isolated and side-effect free
Tokenizing or parsing SQL SHALL be a deterministic, side-effect-free operation with respect to database state. The SQL frontend MUST NOT import from or call executor, Catalog, Storage, Index, transaction, or CLI components; MUST NOT create or modify files, schemas, rows, indexes, or transactions; and MUST NOT generate an execution plan or `QueryResult`. `Database.execute(sql)` MUST continue to follow the existing unsupported-operation contract until a later execution change explicitly integrates supported statements.

#### Scenario: SQL is parsed in an empty directory
- **WHEN** a supported SQL statement is tokenized and parsed while the process is in an empty writable directory
- **THEN** an AST is produced without creating or modifying a file or database state

#### Scenario: Parser dependencies are inspected
- **WHEN** an architecture test enumerates imports from the tokenizer, parser, AST, span, and diagnostic modules
- **THEN** no imported module is in the executor, Catalog, Storage, Index, transaction, CLI, or `Database` boundaries

#### Scenario: SQL is submitted through Database before execution support
- **WHEN** a caller passes a parser-supported SQL string to `Database.execute(sql)` after this change alone
- **THEN** the call still raises `UnsupportedOperationError`, returns no `QueryResult`, and produces no database side effect

### Requirement: Runtime dependency compatibility
This change SHALL preserve the project requirement that installed tinydb has no third-party runtime dependency. The tokenizer, parser, AST, source-span, and diagnostic modules MUST use only the Python standard library at runtime and MUST NOT introduce a parser generator, generated runtime artifact, or package metadata runtime dependency.

#### Scenario: Runtime dependency metadata and imports are inspected
- **WHEN** package runtime dependency metadata and imports from the SQL frontend modules are inspected
- **THEN** no third-party runtime dependency, parser generator, or generated runtime artifact is required

### Requirement: Parser contract test coverage
The change SHALL provide at least 20 automated parser tests that directly exercise the tokenizer, parser, AST, and syntax-diagnostic contracts without requiring executor, Catalog, Storage, Index, transaction, or CLI behavior. The tests MUST collectively cover `CREATE TABLE`, `DROP TABLE`, `INSERT`, `SELECT`, `UPDATE`, `DELETE`, `BEGIN`, `COMMIT`, and `ROLLBACK`, plus source-position conventions, case, whitespace, escaped strings, optional and repeated semicolons, invalid and malformed literals, unexpected tokens, incomplete input, expression precedence, and unsupported top-level and clause syntax.

#### Scenario: Parser test suite is enumerated
- **WHEN** the automated tests for this change are collected
- **THEN** at least 20 parser tests are present and all nine supported statement types have direct coverage

#### Scenario: Parser tests run without database subsystems
- **WHEN** the parser test suite runs without a configured Catalog, database file, index, transaction manager, executor, or CLI
- **THEN** the suite can validate successful ASTs and syntax failures without invoking those subsystems
