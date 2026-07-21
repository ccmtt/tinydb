"""Public database facade.

``Database`` is the composition root for the package. The
parameterless constructor (``Database()``) is a no-op that does not
open or create any file; callers must use ``Database.open(path)`` to
bind the database to a ``.db`` file on disk.

``Database.execute(sql)`` accepts a SQL string, parses it via
``tinydb.parser``, dispatches the resulting AST through
``tinydb.executor``, and translates internal exceptions to public
``TinyDBError`` categories using ``_map_internal_errors``.
"""

from contextlib import contextmanager
from typing import Iterator, Type

from .catalog import (
    Catalog,
    CatalogError,
    ConstraintConflictError,
    DuplicateTableError,
    InvalidColumnDefinitionError,
    MissingColumnValueError,
    TypeMismatchError,
    UnknownColumnError,
    UnknownIndexError,
    UnknownTableError,
)
from .errors import (
    ConstraintError,
    InputError,
    StateError,
    StorageError as PublicStorageError,
    TinyDBError,
    UnsupportedOperationError,
)
from .index import IndexMaintenanceError, IndexNotFoundError
from .parser import SQLDiagnostic, parse
from .result import QueryResult
from .storage import (
    RowTooLargeError,
    Storage,
    StorageError as InternalStorageError,
)
from .transaction import (
    TransactionConflictError,
    TransactionManager,
    TransactionStateError,
)
from .storage import WALCorruptError


class Database:
    """Composition root for tinydb's query and storage pipeline.

    Use :meth:`Database.open` to bind the database to a ``.db`` file.
    The parameterless constructor creates an inert object that does not
    touch the file system.
    """

    def __init__(self) -> None:
        self._catalog: Catalog = Catalog()
        self._storage: Storage = None  # type: ignore[assignment]
        self._closed: bool = True
        self._path: str = ""
        self._txn_manager: TransactionManager = None  # type: ignore[assignment]

    # -- file-level lifecycle ---------------------------------------------

    @classmethod
    def open(cls, path: str) -> "Database":
        """Open or create the ``.db`` file at ``path`` and bind it to a Database."""
        instance = cls.__new__(cls)
        instance._catalog = Catalog()
        instance._storage = Storage.open(path)
        instance._closed = False
        instance._path = path
        # Build the catalog / index-registry references that the
        # executor and the transaction manager both need, then
        # construct the manager and replay the WAL before any user-
        # visible execute() call touches state.
        from .catalog import (
            ColumnConstraint,
            ColumnDefinition,
            ColumnType,
            IndexRegistry,
            TableSchema,
        )

        columns = []
        for table_name in instance._storage.list_tables():
            specs = instance._storage.get_table_specs(table_name)
            table_columns = []
            for name, type_name in specs:
                table_columns.append(
                    ColumnDefinition(
                        name=name,
                        type=ColumnType[type_name],
                        constraints=(),
                    )
                )
            schema = TableSchema(name=table_name, columns=tuple(table_columns))
            instance._catalog._tables[table_name] = schema  # noqa: SLF001
            instance._catalog._order.append(table_name)  # noqa: SLF001

        registry = IndexRegistry(
            catalog=instance._catalog, storage=instance._storage,
        )
        instance._txn_manager = TransactionManager(
            storage=instance._storage,
            catalog=instance._catalog,
            index_registry=registry,
        )
        try:
            instance._txn_manager.recover()
        except WALCorruptError as error:
            # Recovery encountered a corrupt WAL: close the storage
            # handle and re-raise so the caller sees a public
            # ``StorageError`` with ``__cause__`` set.
            instance._storage.close()
            instance._closed = True
            raise PublicStorageError(
                f"recovery: WAL corruption detected: {error}"
            ) from error
        return instance

    def close(self) -> None:
        """Flush storage and release the file handle. Idempotent."""
        if self._closed:
            return
        if self._storage is not None:
            self._storage.close()
        self._closed = True

    # -- context manager --------------------------------------------------

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # -- execute pipeline -------------------------------------------------

    @contextmanager
    def _map_internal_errors(
        self, category: Type[TinyDBError]
    ) -> Iterator[None]:
        """Map a private failure to a public category without losing its cause."""
        if not issubclass(category, TinyDBError):
            raise TypeError("category must inherit from TinyDBError")

        try:
            yield
        except TinyDBError:
            raise
        except Exception as error:
            raise category(str(error)) from error

    _CATALOG_ERROR_MAP = {
        DuplicateTableError: ConstraintError,
        UnknownTableError: StateError,
        UnknownColumnError: InputError,
        InvalidColumnDefinitionError: InputError,
        ConstraintConflictError: ConstraintError,
        TypeMismatchError: ConstraintError,
        MissingColumnValueError: ConstraintError,
        UnknownIndexError: StateError,
    }

    @contextmanager
    def _map_catalog_errors(self) -> Iterator[None]:
        """Translate catalog-internal exceptions to public ``TinyDBError`` subclasses."""
        try:
            yield
        except CatalogError as error:
            public_category = self._CATALOG_ERROR_MAP.get(type(error))
            if public_category is None:
                raise StateError(str(error)) from error
            raise public_category(str(error)) from error

    @contextmanager
    def _map_parser_errors(self) -> Iterator[None]:
        """Translate parser-internal ``SQLDiagnostic`` exceptions to ``InputError``."""
        try:
            yield
        except SQLDiagnostic as error:
            raise InputError(str(error)) from error

    def execute(self, sql: str) -> QueryResult:
        """Parse, dispatch, and execute one SQL statement.

        Returns a :class:`QueryResult` on success. Raises a
        ``TinyDBError`` subclass on failure, with the original internal
        exception preserved as ``__cause__``.
        """
        if not isinstance(sql, str):
            raise InputError("sql must be a str")
        if self._storage is None:
            raise PublicStorageError("database not opened")
        if self._closed:
            raise PublicStorageError("database is closed")

        # The parser does not recognize ``ALTER TABLE`` (out of scope for
        # this change); the parser layer rejects it before any AST is
        # produced. To preserve the public contract that ALTER TABLE is
        # reported as ``UnsupportedOperationError``, the database layer
        # short-circuits the SQL string and raises the same
        # ``UnsupportedStatementError`` sentinel the executor uses for
        # every other unhandled statement type, so ``__cause__``
        # consistently points at the internal category.
        from .executor import (
            AggregateEmptyGroupError,
            AggregateTypeError,
            UnsupportedStatementError,
            WhereEvaluationError,
            execute as executor_execute,
        )

        try:
            stripped = sql.lstrip()
            head = stripped.split(None, 1)
            if head and head[0].upper() == "ALTER":
                raise UnsupportedStatementError(
                    "ALTER TABLE is not supported in this version"
                )
            with self._map_parser_errors():
                statement = parse(sql)
            with self._map_catalog_errors():
                return executor_execute(self, statement)
        except UnsupportedStatementError as error:
            raise UnsupportedOperationError(str(error)) from error
        except WhereEvaluationError as error:
            raise ConstraintError(str(error)) from error
        except AggregateTypeError as error:
            raise ConstraintError(str(error)) from error
        except AggregateEmptyGroupError as error:
            raise ConstraintError(str(error)) from error
        except RowTooLargeError as error:
            raise ConstraintError(str(error)) from error
        except InternalStorageError as error:
            raise PublicStorageError(str(error)) from error
        except IndexMaintenanceError as error:
            raise ConstraintError(str(error)) from error
        except IndexNotFoundError as error:
            raise ConstraintError(str(error)) from error
        except TransactionStateError as error:
            raise StateError(str(error)) from error
        except TransactionConflictError as error:
            raise StateError(str(error)) from error