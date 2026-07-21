"""Entry point for ``python -m tinydb`` invocations.

This module is intentionally a thin wrapper: it delegates to
``tinydb.cli.main`` and exits with the returned code. Adding CLI behavior
here is forbidden — extend ``tinydb.cli`` instead.

The ``if __name__ == "__main__"`` guard ensures that ``import tinydb.__main__``
from a non-script context has no side effect beyond what ``import tinydb.cli``
already documents.
"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())