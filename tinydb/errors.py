"""Public error categories for tinydb."""


class TinyDBError(Exception):
    """Base class for expected tinydb domain errors."""


class InputError(TinyDBError):
    """Invalid input or SQL syntax."""


class StateError(TinyDBError):
    """Invalid database state."""


class ConstraintError(TinyDBError):
    """Constraint violation."""


class StorageError(TinyDBError):
    """Persistence failure."""


class UnsupportedOperationError(TinyDBError):
    """Requested capability is not available."""


class InternalError(TinyDBError):
    """Unexpected internal failure."""
