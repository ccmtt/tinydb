"""Parser boundary: SQL text to syntax representations without database access."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional, Tuple


@dataclass(frozen=True)
class SourcePosition:
    """A zero-based source offset with one-based line and column."""

    offset: int
    line: int
    column: int

    def __post_init__(self) -> None:
        if self.offset < 0:
            raise ValueError("offset must be non-negative")
        if self.line < 1:
            raise ValueError("line must be one-based")
        if self.column < 1:
            raise ValueError("column must be one-based")


@dataclass(frozen=True)
class SourceSpan:
    """A half-open interval in SQL source text."""

    start: SourcePosition
    end: SourcePosition

    def __post_init__(self) -> None:
        if self.end.offset < self.start.offset:
            raise ValueError("span end must not precede its start")

    @classmethod
    def point(cls, position: SourcePosition) -> "SourceSpan":
        return cls(start=position, end=position)


class DiagnosticCategory(str, Enum):
    LEXICAL = "lexical"
    SYNTAX = "syntax"


@dataclass(frozen=True)
class SQLDiagnostic(Exception):
    """A structured internal tokenizer or parser failure."""

    category: DiagnosticCategory
    message: str
    span: SourceSpan
    actual: Optional[str] = None
    expected: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.message:
            raise ValueError("diagnostic message must not be empty")
        object.__setattr__(self, "expected", tuple(self.expected))

    def __str__(self) -> str:
        return self.message


class TokenKind(str, Enum):
    IDENTIFIER = "identifier"
    INTEGER = "integer"
    DECIMAL = "decimal"
    STRING = "string"
    CREATE = "CREATE"
    TABLE = "TABLE"
    DROP = "DROP"
    INSERT = "INSERT"
    INTO = "INTO"
    VALUES = "VALUES"
    SELECT = "SELECT"
    FROM = "FROM"
    WHERE = "WHERE"
    UPDATE = "UPDATE"
    SET = "SET"
    DELETE = "DELETE"
    BEGIN = "BEGIN"
    COMMIT = "COMMIT"
    ROLLBACK = "ROLLBACK"
    PRIMARY = "PRIMARY"
    KEY = "KEY"
    NOT = "NOT"
    NULL = "NULL"
    UNIQUE = "UNIQUE"
    INT = "INT"
    FLOAT = "FLOAT"
    TEXT = "TEXT"
    BOOL = "BOOL"
    TRUE = "TRUE"
    FALSE = "FALSE"
    AND = "AND"
    OR = "OR"
    GROUP = "GROUP"
    BY = "BY"
    ORDER = "ORDER"
    LIMIT = "LIMIT"
    OFFSET = "OFFSET"
    ASC = "ASC"
    DESC = "DESC"
    COUNT = "COUNT"
    SUM = "SUM"
    AVG = "AVG"
    HAVING = "HAVING"
    DISTINCT = "DISTINCT"
    UNION = "UNION"
    JOIN = "JOIN"
    AS = "AS"
    INDEX = "INDEX"
    ON = "ON"
    IF = "IF"
    EXISTS = "EXISTS"
    LEFT_PAREN = "("
    RIGHT_PAREN = ")"
    COMMA = ","
    SEMICOLON = ";"
    STAR = "*"
    PLUS = "+"
    MINUS = "-"
    EQUAL = "="
    NOT_EQUAL = "not-equal"
    LESS = "<"
    LESS_EQUAL = "<="
    GREATER = ">"
    GREATER_EQUAL = ">="
    EOF = "eof"


@dataclass(frozen=True)
class Token:
    """An immutable positioned SQL token."""

    kind: TokenKind
    value: Any
    span: SourceSpan


@dataclass(frozen=True)
class AstNode:
    """Base class for immutable positioned syntax values."""

    span: SourceSpan


@dataclass(frozen=True)
class Statement(AstNode):
    """Base class for parsed SQL statements."""


@dataclass(frozen=True)
class Expression(AstNode):
    """Base class for parsed SQL expressions."""


@dataclass(frozen=True)
class Identifier(Expression):
    name: str


@dataclass(frozen=True)
class Literal(Expression):
    value: Any


@dataclass(frozen=True)
class AllColumns(Expression):
    """The `*` projection."""


@dataclass(frozen=True)
class CountStar(Expression):
    """The `COUNT(*)` aggregate projection."""


@dataclass(frozen=True)
class AggregateFunction(Expression):
    """A `COUNT(expr)`, `SUM(expr)`, or `AVG(expr)` aggregate projection."""

    name: str
    argument: Expression
    is_star: bool


@dataclass(frozen=True)
class OrderByItem(AstNode):
    """A single `ORDER BY` key with its sort direction."""

    expression: Identifier
    direction: str


@dataclass(frozen=True)
class UnaryExpression(Expression):
    operator: TokenKind
    operand: Expression


@dataclass(frozen=True)
class ParenthesizedExpression(Expression):
    expression: Expression


@dataclass(frozen=True)
class BinaryExpression(Expression):
    left: Expression
    operator: TokenKind
    right: Expression


@dataclass(frozen=True)
class ColumnDefinition(AstNode):
    name: Identifier
    type_name: TokenKind
    constraints: Tuple[Tuple[TokenKind, ...], ...]


@dataclass(frozen=True)
class CreateTableStatement(Statement):
    table: Identifier
    columns: Tuple[ColumnDefinition, ...]


@dataclass(frozen=True)
class DropTableStatement(Statement):
    table: Identifier


@dataclass(frozen=True)
class CreateIndexStatement(Statement):
    """A single-column index DDL statement.

    Carries the resolved index name, target table, and target column.
    UNIQUE / multi-column / expression / WHERE forms are rejected at
    parse time with a SYNTAX diagnostic and never reach this node.
    """

    name: Identifier
    table_name: Identifier
    column_name: Identifier


@dataclass(frozen=True)
class DropIndexStatement(Statement):
    """Drop a previously-created index by name."""

    name: Identifier


@dataclass(frozen=True)
class InsertStatement(Statement):
    table: Identifier
    columns: Optional[Tuple[Identifier, ...]]
    values: Tuple[Expression, ...]


@dataclass(frozen=True)
class SelectStatement(Statement):
    projections: Tuple[Expression, ...]
    table: Identifier
    where: Optional[Expression] = None
    group_by: Tuple[Identifier, ...] = ()
    order_by: Tuple[OrderByItem, ...] = ()
    limit: Optional[int] = None
    offset: Optional[int] = None


@dataclass(frozen=True)
class Assignment(AstNode):
    column: Identifier
    value: Expression


@dataclass(frozen=True)
class UpdateStatement(Statement):
    table: Identifier
    assignments: Tuple[Assignment, ...]
    where: Optional[Expression]


@dataclass(frozen=True)
class DeleteStatement(Statement):
    table: Identifier
    where: Optional[Expression]


@dataclass(frozen=True)
class BeginStatement(Statement):
    """Syntax-only BEGIN statement."""


@dataclass(frozen=True)
class CommitStatement(Statement):
    """Syntax-only COMMIT statement."""


@dataclass(frozen=True)
class RollbackStatement(Statement):
    """Syntax-only ROLLBACK statement."""


_KEYWORDS = {
    name: TokenKind[name]
    for name in (
        "CREATE",
        "TABLE",
        "DROP",
        "INSERT",
        "INTO",
        "VALUES",
        "SELECT",
        "FROM",
        "WHERE",
        "UPDATE",
        "SET",
        "DELETE",
        "BEGIN",
        "COMMIT",
        "ROLLBACK",
        "PRIMARY",
        "KEY",
        "NOT",
        "NULL",
        "UNIQUE",
        "INT",
        "FLOAT",
        "TEXT",
        "BOOL",
        "TRUE",
        "FALSE",
        "AND",
        "OR",
        "GROUP",
        "BY",
        "ORDER",
        "LIMIT",
        "OFFSET",
        "ASC",
        "DESC",
        "COUNT",
        "SUM",
        "AVG",
        "HAVING",
        "DISTINCT",
        "UNION",
        "JOIN",
        "AS",
        "INDEX",
        "ON",
        "IF",
        "EXISTS",
    )
}
_SINGLE_CHARACTER_TOKENS = {
    "(": TokenKind.LEFT_PAREN,
    ")": TokenKind.RIGHT_PAREN,
    ",": TokenKind.COMMA,
    ";": TokenKind.SEMICOLON,
    "*": TokenKind.STAR,
    "+": TokenKind.PLUS,
    "-": TokenKind.MINUS,
    "=": TokenKind.EQUAL,
    "<": TokenKind.LESS,
    ">": TokenKind.GREATER,
}


def _is_identifier_start(character: str) -> bool:
    return character == "_" or "A" <= character <= "Z" or "a" <= character <= "z"


def _is_identifier_part(character: str) -> bool:
    return _is_identifier_start(character) or "0" <= character <= "9"


class _Tokenizer:
    def __init__(self, source: str) -> None:
        self.source = source
        self.index = 0
        self.line = 1
        self.column = 1

    def tokenize(self) -> Tuple[Token, ...]:
        tokens = []
        while self.index < len(self.source):
            character = self.source[self.index]
            if character.isspace():
                self._advance()
            elif _is_identifier_start(character):
                tokens.append(self._identifier())
            elif "0" <= character <= "9":
                tokens.append(self._number())
            elif character == "'":
                tokens.append(self._string())
            elif character == '"':
                self._raise_lexical("quoted identifiers are not supported")
            elif character == "-" and self._peek() == "-":
                self._raise_lexical("comments are not supported")
            else:
                tokens.append(self._operator_or_punctuation())

        position = self._position()
        tokens.append(Token(TokenKind.EOF, None, SourceSpan.point(position)))
        return tuple(tokens)

    def _position(self) -> SourcePosition:
        return SourcePosition(self.index, self.line, self.column)

    def _advance(self) -> str:
        character = self.source[self.index]
        self.index += 1
        if character == "\n":
            self.line += 1
            self.column = 1
        else:
            self.column += 1
        return character

    def _peek(self) -> Optional[str]:
        next_index = self.index + 1
        if next_index >= len(self.source):
            return None
        return self.source[next_index]

    def _span_from(self, start: SourcePosition) -> SourceSpan:
        return SourceSpan(start=start, end=self._position())

    def _raise_lexical(self, message: str) -> None:
        position = self._position()
        actual = self.source[self.index] if self.index < len(self.source) else "EOF"
        raise SQLDiagnostic(
            category=DiagnosticCategory.LEXICAL,
            message=message,
            span=SourceSpan.point(position),
            actual=actual,
        )

    def _identifier(self) -> Token:
        start = self._position()
        start_index = self.index
        self._advance()
        while self.index < len(self.source) and _is_identifier_part(self.source[self.index]):
            self._advance()
        value = self.source[start_index : self.index]
        keyword = _KEYWORDS.get(value.upper())
        if keyword is TokenKind.TRUE:
            token_value: Any = True
        elif keyword is TokenKind.FALSE:
            token_value = False
        elif keyword is None:
            token_value = value
        else:
            token_value = value.upper()
        return Token(keyword or TokenKind.IDENTIFIER, token_value, self._span_from(start))

    def _number(self) -> Token:
        start = self._position()
        start_index = self.index
        while self.index < len(self.source) and "0" <= self.source[self.index] <= "9":
            self._advance()
        kind = TokenKind.INTEGER
        if self.index < len(self.source) and self.source[self.index] == ".":
            self._advance()
            if (
                self.index >= len(self.source)
                or not "0" <= self.source[self.index] <= "9"
            ):
                self._raise_lexical("malformed decimal literal")
            while (
                self.index < len(self.source)
                and "0" <= self.source[self.index] <= "9"
            ):
                self._advance()
            kind = TokenKind.DECIMAL
        if self.index < len(self.source):
            continuation = self.source[self.index]
            if continuation == "." or _is_identifier_start(continuation):
                self._raise_lexical("malformed numeric literal")
        text = self.source[start_index : self.index]
        value = float(text) if kind is TokenKind.DECIMAL else int(text)
        return Token(kind, value, self._span_from(start))

    def _string(self) -> Token:
        start = self._position()
        self._advance()
        value = []
        while self.index < len(self.source):
            character = self._advance()
            if character != "'":
                value.append(character)
            elif self.index < len(self.source) and self.source[self.index] == "'":
                self._advance()
                value.append("'")
            else:
                return Token(TokenKind.STRING, "".join(value), self._span_from(start))
        raise SQLDiagnostic(
            category=DiagnosticCategory.LEXICAL,
            message="unterminated string literal",
            span=SourceSpan.point(start),
            actual="EOF",
        )

    def _operator_or_punctuation(self) -> Token:
        start = self._position()
        character = self.source[self.index]
        next_character = self._peek()
        if character == "!" and next_character == "=":
            self._advance()
            self._advance()
            return Token(TokenKind.NOT_EQUAL, "!=", self._span_from(start))
        if character == "<" and next_character == ">":
            self._advance()
            self._advance()
            return Token(TokenKind.NOT_EQUAL, "<>", self._span_from(start))
        if character == "<" and next_character == "=":
            self._advance()
            self._advance()
            return Token(TokenKind.LESS_EQUAL, "<=", self._span_from(start))
        if character == ">" and next_character == "=":
            self._advance()
            self._advance()
            return Token(TokenKind.GREATER_EQUAL, ">=", self._span_from(start))
        kind = _SINGLE_CHARACTER_TOKENS.get(character)
        if kind is None:
            self._raise_lexical("invalid character")
        self._advance()
        return Token(kind, character, self._span_from(start))


def tokenize(source: str) -> Tuple[Token, ...]:
    """Tokenize one SQL input string without accessing database state."""
    if not isinstance(source, str):
        raise TypeError("source must be a string")
    return _Tokenizer(source).tokenize()


class _Parser:
    def __init__(self, tokens: Tuple[Token, ...]) -> None:
        self.tokens = tokens
        self.index = 0

    def parse(self) -> Statement:
        statement = self._parse_statement()
        if self._match(TokenKind.SEMICOLON):
            pass
        self._expect(TokenKind.EOF)
        return statement

    def _current(self) -> Token:
        return self.tokens[self.index]

    def _advance(self) -> Token:
        token = self._current()
        if token.kind is not TokenKind.EOF:
            self.index += 1
        return token

    def _match(self, *kinds: TokenKind) -> Optional[Token]:
        if self._current().kind in kinds:
            return self._advance()
        return None

    def _expect(self, *kinds: TokenKind) -> Token:
        token = self._match(*kinds)
        if token is None:
            expected = tuple(kind.value for kind in kinds)
            self._raise_syntax(f"expected {' or '.join(expected)}", expected)
        return token

    def _raise_syntax(self, message: str, expected: Tuple[str, ...]) -> None:
        token = self._current()
        actual = "EOF" if token.kind is TokenKind.EOF else str(token.value)
        raise SQLDiagnostic(
            category=DiagnosticCategory.SYNTAX,
            message=message,
            span=token.span,
            actual=actual,
            expected=expected,
        )

    def _parse_statement(self) -> Statement:
        if self._current().kind is TokenKind.CREATE:
            return self._parse_create()
        if self._current().kind is TokenKind.DROP:
            return self._parse_drop()
        if self._current().kind is TokenKind.INSERT:
            return self._parse_insert()
        if self._current().kind is TokenKind.SELECT:
            return self._parse_select()
        if self._current().kind is TokenKind.UPDATE:
            return self._parse_update()
        if self._current().kind is TokenKind.DELETE:
            return self._parse_delete()
        if self._current().kind is TokenKind.BEGIN:
            token = self._advance()
            return BeginStatement(span=token.span)
        if self._current().kind is TokenKind.COMMIT:
            token = self._advance()
            return CommitStatement(span=token.span)
        if self._current().kind is TokenKind.ROLLBACK:
            token = self._advance()
            return RollbackStatement(span=token.span)
        self._raise_syntax(
            "expected supported SQL statement",
            (
                TokenKind.CREATE.value,
                TokenKind.DROP.value,
                TokenKind.INSERT.value,
                TokenKind.SELECT.value,
                TokenKind.UPDATE.value,
                TokenKind.DELETE.value,
                TokenKind.BEGIN.value,
                TokenKind.COMMIT.value,
                TokenKind.ROLLBACK.value,
            ),
        )

    def _parse_create(self) -> Statement:
        """Dispatch a CREATE statement: CREATE TABLE or CREATE INDEX."""
        start = self._expect(TokenKind.CREATE).span.start
        # Look ahead one token to decide between TABLE and INDEX.
        if self._current().kind is TokenKind.TABLE:
            return self._parse_create_table(start)
        if self._current().kind is TokenKind.INDEX:
            return self._parse_create_index(start)
        self._raise_syntax(
            "expected TABLE or INDEX after CREATE",
            (TokenKind.TABLE.value, TokenKind.INDEX.value),
        )

    def _parse_drop(self) -> Statement:
        """Dispatch a DROP statement: DROP TABLE or DROP INDEX."""
        start = self._expect(TokenKind.DROP).span.start
        if self._current().kind is TokenKind.TABLE:
            return self._parse_drop_table(start)
        if self._current().kind is TokenKind.INDEX:
            return self._parse_drop_index(start)
        self._raise_syntax(
            "expected TABLE or INDEX after DROP",
            (TokenKind.TABLE.value, TokenKind.INDEX.value),
        )

    def _parse_create_table(
        self, start: Optional[SourcePosition] = None,
    ) -> CreateTableStatement:
        if start is None:
            start = self._expect(TokenKind.CREATE).span.start
        self._expect(TokenKind.TABLE)
        table = self._parse_identifier()
        self._expect(TokenKind.LEFT_PAREN)
        columns = [self._parse_column_definition()]
        while self._match(TokenKind.COMMA):
            columns.append(self._parse_column_definition())
        right_parenthesis = self._expect(TokenKind.RIGHT_PAREN)
        return CreateTableStatement(
            span=SourceSpan(start, right_parenthesis.span.end),
            table=table,
            columns=tuple(columns),
        )

    def _parse_column_definition(self) -> ColumnDefinition:
        name = self._parse_identifier()
        type_token = self._expect(
            TokenKind.INT, TokenKind.FLOAT, TokenKind.TEXT, TokenKind.BOOL
        )
        constraints = []
        end = type_token.span.end
        while True:
            if (primary := self._match(TokenKind.PRIMARY)) is not None:
                key = self._expect(TokenKind.KEY)
                constraints.append((primary.kind, key.kind))
                end = key.span.end
            elif (not_token := self._match(TokenKind.NOT)) is not None:
                null = self._expect(TokenKind.NULL)
                constraints.append((not_token.kind, null.kind))
                end = null.span.end
            elif (unique := self._match(TokenKind.UNIQUE)) is not None:
                constraints.append((unique.kind,))
                end = unique.span.end
            else:
                break
        return ColumnDefinition(
            span=SourceSpan(name.span.start, end),
            name=name,
            type_name=type_token.kind,
            constraints=tuple(constraints),
        )

    def _parse_drop_table(
        self, start: Optional[SourcePosition] = None,
    ) -> DropTableStatement:
        if start is None:
            start = self._expect(TokenKind.DROP).span.start
        self._expect(TokenKind.TABLE)
        table = self._parse_identifier()
        return DropTableStatement(
            span=SourceSpan(start, table.span.end),
            table=table,
        )

    def _parse_create_index(
        self, start: Optional[SourcePosition] = None,
    ) -> CreateIndexStatement:
        """Parse ``CREATE INDEX <name> ON <table>(<column>)``.

        Rejects at parse time: UNIQUE, IF NOT EXISTS, IF EXISTS,
        multi-column lists, expression arguments, WHERE clauses, and
        any post-paren tail.
        """
        if start is None:
            start = self._expect(TokenKind.CREATE).span.start
        self._expect(TokenKind.INDEX)
        # Reject UNIQUE.
        if self._current().kind is TokenKind.UNIQUE:
            self._raise_syntax(
                "UNIQUE indexes are not supported",
                (TokenKind.IDENTIFIER.value,),
            )
        # Reject IF NOT EXISTS (and IF EXISTS at the head of CREATE).
        if self._current().kind is TokenKind.IF:
            self._raise_syntax(
                "IF [NOT] EXISTS is not supported in CREATE INDEX",
                (TokenKind.IDENTIFIER.value,),
            )
        name = self._parse_identifier()
        self._expect(TokenKind.ON)
        table_name = self._parse_identifier()
        self._expect(TokenKind.LEFT_PAREN)
        # Reject multi-column lists: parse exactly one column.
        if self._current().kind is TokenKind.STAR:
            self._raise_syntax(
                "expression arguments are not supported in CREATE INDEX",
                (TokenKind.IDENTIFIER.value,),
            )
        column_name = self._parse_identifier()
        # If a comma follows, the user is asking for a multi-column index
        # — explicitly rejected.
        if self._current().kind is TokenKind.COMMA:
            self._raise_syntax(
                "multi-column indexes are not supported",
                (TokenKind.RIGHT_PAREN.value,),
            )
        right_parenthesis = self._expect(TokenKind.RIGHT_PAREN)
        # Reject WHERE clauses trailing CREATE INDEX.
        if self._current().kind is TokenKind.WHERE:
            self._raise_syntax(
                "WHERE clauses are not supported in CREATE INDEX",
                (TokenKind.EOF.value,),
            )
        return CreateIndexStatement(
            span=SourceSpan(start, right_parenthesis.span.end),
            name=name,
            table_name=table_name,
            column_name=column_name,
        )

    def _parse_drop_index(
        self, start: Optional[SourcePosition] = None,
    ) -> DropIndexStatement:
        """Parse ``DROP INDEX <name>``.

        Rejects IF EXISTS and any post-name trailing tokens.
        """
        if start is None:
            start = self._expect(TokenKind.DROP).span.start
        self._expect(TokenKind.INDEX)
        if self._current().kind is TokenKind.IF:
            self._raise_syntax(
                "IF EXISTS is not supported in DROP INDEX",
                (TokenKind.IDENTIFIER.value,),
            )
        name = self._parse_identifier()
        if self._current().kind is TokenKind.ON:
            self._raise_syntax(
                "DROP INDEX does not accept an ON clause",
                (TokenKind.EOF.value,),
            )
        if self._current().kind is TokenKind.WHERE:
            self._raise_syntax(
                "WHERE clauses are not supported in DROP INDEX",
                (TokenKind.EOF.value,),
            )
        return DropIndexStatement(
            span=SourceSpan(start, name.span.end),
            name=name,
        )

    def _parse_insert(self) -> InsertStatement:
        start = self._expect(TokenKind.INSERT).span.start
        self._expect(TokenKind.INTO)
        table = self._parse_identifier()
        columns = None
        if self._match(TokenKind.LEFT_PAREN):
            parsed_columns = [self._parse_identifier()]
            while self._match(TokenKind.COMMA):
                parsed_columns.append(self._parse_identifier())
            self._expect(TokenKind.RIGHT_PAREN)
            columns = tuple(parsed_columns)
        self._expect(TokenKind.VALUES)
        self._expect(TokenKind.LEFT_PAREN)
        values = [self._parse_expression()]
        while self._match(TokenKind.COMMA):
            values.append(self._parse_expression())
        right_parenthesis = self._expect(TokenKind.RIGHT_PAREN)
        return InsertStatement(
            span=SourceSpan(start, right_parenthesis.span.end),
            table=table,
            columns=columns,
            values=tuple(values),
        )

    def _parse_select(self) -> SelectStatement:
        start = self._expect(TokenKind.SELECT).span.start
        if (star := self._match(TokenKind.STAR)) is not None:
            projections: Tuple[Expression, ...] = (AllColumns(span=star.span),)
        else:
            parsed_projections = [self._parse_select_projection()]
            while self._match(TokenKind.COMMA):
                parsed_projections.append(self._parse_select_projection())
            projections = tuple(parsed_projections)
        self._expect(TokenKind.FROM)
        table = self._parse_identifier()
        where = None
        end = table.span.end
        if self._match(TokenKind.WHERE):
            where = self._parse_expression()
            end = where.span.end
        group_by: Tuple[Identifier, ...] = ()
        if self._match(TokenKind.GROUP):
            self._expect(TokenKind.BY)
            group_by = self._parse_identifier_list()
            end = group_by[-1].span.end
        order_by: Tuple[OrderByItem, ...] = ()
        if self._match(TokenKind.ORDER):
            self._expect(TokenKind.BY)
            order_by = self._parse_order_by_list()
            end = order_by[-1].span.end
        limit: Optional[int] = None
        if (limit_token := self._match(TokenKind.LIMIT)) is not None:
            limit = self._parse_unsigned_int_literal(limit_token.span)
            end = limit_token.span.end
        offset: Optional[int] = None
        if (offset_token := self._match(TokenKind.OFFSET)) is not None:
            offset = self._parse_unsigned_int_literal(offset_token.span)
            end = offset_token.span.end
        if any(isinstance(projection, (CountStar, AggregateFunction)) for projection in projections):
            if not group_by:
                token = self._current()
                raise SQLDiagnostic(
                    category=DiagnosticCategory.SYNTAX,
                    message="GROUP BY clause is required when aggregate projections are present",
                    span=token.span,
                    actual=str(token.value),
                    expected=("GROUP",),
                )
        self._reject_unsupported_select_token()
        return SelectStatement(
            span=SourceSpan(start, end),
            projections=projections,
            table=table,
            where=where,
            group_by=group_by,
            order_by=order_by,
            limit=limit,
            offset=offset,
        )

    def _parse_select_projection(self) -> Expression:
        if self._current().kind is TokenKind.COUNT:
            count_token = self._advance()
            self._expect(TokenKind.LEFT_PAREN)
            if self._match(TokenKind.STAR) is not None:
                self._expect(TokenKind.RIGHT_PAREN)
                return CountStar(
                    span=SourceSpan(count_token.span.start, self.tokens[self.index - 1].span.end)
                )
            argument = self._parse_expression()
            right_parenthesis = self._expect(TokenKind.RIGHT_PAREN)
            return AggregateFunction(
                span=SourceSpan(count_token.span.start, right_parenthesis.span.end),
                name="COUNT",
                argument=argument,
                is_star=False,
            )
        if self._current().kind is TokenKind.SUM:
            sum_token = self._advance()
            self._expect(TokenKind.LEFT_PAREN)
            argument = self._parse_expression()
            right_parenthesis = self._expect(TokenKind.RIGHT_PAREN)
            return AggregateFunction(
                span=SourceSpan(sum_token.span.start, right_parenthesis.span.end),
                name="SUM",
                argument=argument,
                is_star=False,
            )
        if self._current().kind is TokenKind.AVG:
            avg_token = self._advance()
            self._expect(TokenKind.LEFT_PAREN)
            argument = self._parse_expression()
            right_parenthesis = self._expect(TokenKind.RIGHT_PAREN)
            return AggregateFunction(
                span=SourceSpan(avg_token.span.start, right_parenthesis.span.end),
                name="AVG",
                argument=argument,
                is_star=False,
            )
        expression = self._parse_expression()
        if isinstance(expression, (CountStar, AggregateFunction)):
            return expression
        if isinstance(expression, Identifier):
            return expression
        if isinstance(expression, AllColumns):
            return expression
        if isinstance(expression, (Literal, UnaryExpression, BinaryExpression, ParenthesizedExpression)):
            return expression
        return expression

    def _parse_identifier_list(self) -> Tuple[Identifier, ...]:
        identifiers = [self._parse_identifier()]
        while self._match(TokenKind.COMMA):
            identifiers.append(self._parse_identifier())
        return tuple(identifiers)

    def _parse_order_by_list(self) -> Tuple[OrderByItem, ...]:
        items = [self._parse_order_by_item()]
        while self._match(TokenKind.COMMA):
            items.append(self._parse_order_by_item())
        return tuple(items)

    def _parse_order_by_item(self) -> OrderByItem:
        identifier = self._parse_identifier()
        direction = "ASC"
        end = identifier.span.end
        if (asc_token := self._match(TokenKind.ASC)) is not None:
            direction = "ASC"
            end = asc_token.span.end
        elif (desc_token := self._match(TokenKind.DESC)) is not None:
            direction = "DESC"
            end = desc_token.span.end
        return OrderByItem(
            span=SourceSpan(identifier.span.start, end),
            expression=identifier,
            direction=direction,
        )

    def _parse_unsigned_int_literal(self, clause_span: SourceSpan) -> int:
        token = self._current()
        if token.kind is not TokenKind.INTEGER:
            actual = "EOF" if token.kind is TokenKind.EOF else str(token.value)
            raise SQLDiagnostic(
                category=DiagnosticCategory.SYNTAX,
                message=(
                    "expected non-negative integer literal after LIMIT or OFFSET clause"
                ),
                span=token.span,
                actual=actual,
                expected=(TokenKind.INTEGER.value,),
            )
        value = token.value
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise SQLDiagnostic(
                category=DiagnosticCategory.SYNTAX,
                message="expected non-negative integer literal after LIMIT or OFFSET clause",
                span=token.span,
                actual=str(value),
                expected=(TokenKind.INTEGER.value,),
            )
        self._advance()
        return value

    def _reject_unsupported_select_token(self) -> None:
        unsupported_kinds = (
            TokenKind.JOIN,
            TokenKind.UNION,
            TokenKind.HAVING,
            TokenKind.DISTINCT,
            TokenKind.AS,
        )
        if self._current().kind in unsupported_kinds:
            token = self._current()
            raise SQLDiagnostic(
                category=DiagnosticCategory.SYNTAX,
                message=f"{token.value} is not supported in SELECT",
                span=token.span,
                actual=str(token.value),
                expected=(TokenKind.EOF.value,),
            )

    def _parse_update(self) -> UpdateStatement:
        start = self._expect(TokenKind.UPDATE).span.start
        table = self._parse_identifier()
        self._expect(TokenKind.SET)
        assignments = [self._parse_assignment()]
        while self._match(TokenKind.COMMA):
            assignments.append(self._parse_assignment())
        where = None
        end = assignments[-1].span.end
        if self._match(TokenKind.WHERE):
            where = self._parse_expression()
            end = where.span.end
        return UpdateStatement(
            span=SourceSpan(start, end),
            table=table,
            assignments=tuple(assignments),
            where=where,
        )

    def _parse_assignment(self) -> Assignment:
        column = self._parse_identifier()
        self._expect(TokenKind.EQUAL)
        value = self._parse_expression()
        return Assignment(
            span=SourceSpan(column.span.start, value.span.end),
            column=column,
            value=value,
        )

    def _parse_delete(self) -> DeleteStatement:
        start = self._expect(TokenKind.DELETE).span.start
        self._expect(TokenKind.FROM)
        table = self._parse_identifier()
        where = None
        end = table.span.end
        if self._match(TokenKind.WHERE):
            where = self._parse_expression()
            end = where.span.end
        return DeleteStatement(
            span=SourceSpan(start, end),
            table=table,
            where=where,
        )

    def _parse_identifier(self) -> Identifier:
        token = self._expect(TokenKind.IDENTIFIER)
        return Identifier(span=token.span, name=str(token.value))

    def _parse_expression(self) -> Expression:
        return self._parse_or()

    def _parse_or(self) -> Expression:
        expression = self._parse_and()
        while (operator := self._match(TokenKind.OR)) is not None:
            right = self._parse_and()
            expression = BinaryExpression(
                span=SourceSpan(expression.span.start, right.span.end),
                left=expression,
                operator=operator.kind,
                right=right,
            )
        return expression

    def _parse_and(self) -> Expression:
        expression = self._parse_comparison()
        while (operator := self._match(TokenKind.AND)) is not None:
            right = self._parse_comparison()
            expression = BinaryExpression(
                span=SourceSpan(expression.span.start, right.span.end),
                left=expression,
                operator=operator.kind,
                right=right,
            )
        return expression

    def _parse_comparison(self) -> Expression:
        expression = self._parse_unary()
        comparison_kinds = (
            TokenKind.EQUAL,
            TokenKind.NOT_EQUAL,
            TokenKind.LESS,
            TokenKind.LESS_EQUAL,
            TokenKind.GREATER,
            TokenKind.GREATER_EQUAL,
        )
        if (operator := self._match(*comparison_kinds)) is not None:
            right = self._parse_unary()
            return BinaryExpression(
                span=SourceSpan(expression.span.start, right.span.end),
                left=expression,
                operator=operator.kind,
                right=right,
            )
        return expression

    def _parse_unary(self) -> Expression:
        if (operator := self._match(TokenKind.PLUS, TokenKind.MINUS)) is not None:
            operand = self._parse_unary()
            return UnaryExpression(
                span=SourceSpan(operator.span.start, operand.span.end),
                operator=operator.kind,
                operand=operand,
            )
        return self._parse_primary()

    def _parse_primary(self) -> Expression:
        token = self._current()
        if token.kind is TokenKind.IDENTIFIER:
            return self._parse_identifier()
        if token.kind in (TokenKind.INTEGER, TokenKind.DECIMAL, TokenKind.STRING):
            self._advance()
            return Literal(span=token.span, value=token.value)
        if token.kind in (TokenKind.TRUE, TokenKind.FALSE):
            self._advance()
            return Literal(span=token.span, value=token.value)
        if (left_parenthesis := self._match(TokenKind.LEFT_PAREN)) is not None:
            expression = self._parse_expression()
            right_parenthesis = self._expect(TokenKind.RIGHT_PAREN)
            return ParenthesizedExpression(
                span=SourceSpan(left_parenthesis.span.start, right_parenthesis.span.end),
                expression=expression,
            )
        self._raise_syntax(
            "expected expression",
            (
                TokenKind.IDENTIFIER.value,
                TokenKind.INTEGER.value,
                TokenKind.DECIMAL.value,
                TokenKind.STRING.value,
                TokenKind.TRUE.value,
                TokenKind.FALSE.value,
                TokenKind.LEFT_PAREN.value,
            ),
        )


def parse(source: str) -> Statement:
    """Parse exactly one supported SQL statement without executing it."""
    return _Parser(tokenize(source)).parse()
