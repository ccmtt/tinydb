"""Public result value returned by future database operations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Tuple

from .errors import InputError


@dataclass(frozen=True, init=False)
class QueryResult:
    """Immutable, implementation-neutral result data."""

    columns: Tuple[str, ...]
    rows: Tuple[Tuple[Any, ...], ...]
    affected_rows: int

    def __init__(
        self,
        columns: Iterable[str] = (),
        rows: Iterable[Iterable[Any]] = (),
        affected_rows: int = 0,
    ) -> None:
        if not isinstance(affected_rows, int) or isinstance(affected_rows, bool):
            raise InputError("affected_rows must be an integer")
        if affected_rows < 0:
            raise InputError("affected_rows must be non-negative")

        normalized_columns = tuple(columns)
        if any(not isinstance(column, str) for column in normalized_columns):
            raise InputError("column names must be strings")

        normalized_rows = tuple(tuple(row) for row in rows)
        if any(len(row) != len(normalized_columns) for row in normalized_rows):
            raise InputError("each row must contain one value per column")

        object.__setattr__(self, "columns", normalized_columns)
        object.__setattr__(self, "rows", normalized_rows)
        object.__setattr__(self, "affected_rows", affected_rows)
