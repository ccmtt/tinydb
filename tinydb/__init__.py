"""Stable public API for the tinydb foundation package."""

from .database import Database
from .errors import (
    ConstraintError,
    InputError,
    InternalError,
    StateError,
    StorageError,
    TinyDBError,
    UnsupportedOperationError,
)
from .result import QueryResult

__all__ = [
    "ConstraintError",
    "Database",
    "InputError",
    "InternalError",
    "QueryResult",
    "StateError",
    "StorageError",
    "TinyDBError",
    "UnsupportedOperationError",
]
