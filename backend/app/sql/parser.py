"""PostgreSQL parsing behind a small interface.

This is only the parser. It does not decide whether a statement is safe to run;
that gate belongs to a later phase. It fails closed: anything that cannot be
parsed completely raises ``SqlParseError`` and must not be executed.

See docs/sql-parser.md for the grammar version and unsupported syntax.
"""

from typing import Any, Protocol

import postgast
from google.protobuf.json_format import MessageToDict

MAX_SQL_CHARS = 4000


class SqlParseError(Exception):
    """The input was not parsed. The message never contains the SQL."""


class SqlParser(Protocol):
    def parse(self, sql: str) -> dict[str, Any]:
        """Return the tree (``{"version": ..., "stmts": [one]}``) of one statement.

        Fields holding their default value are absent from the tree.
        """


class PostgastParser:
    """libpg_query through ``postgast``."""

    def parse(self, sql: str) -> dict[str, Any]:
        if len(sql) > MAX_SQL_CHARS:
            raise SqlParseError("SQL is too long")
        # The C library stops at NUL, so text after it would go unchecked.
        if "\x00" in sql:
            raise SqlParseError("SQL contains a NUL byte")
        try:
            tree = MessageToDict(postgast.parse(sql))
        except Exception as exc:  # noqa: BLE001 - every parser failure is a rejection
            raise SqlParseError(f"SQL could not be parsed ({type(exc).__name__})") from None
        if len(tree.get("stmts", [])) != 1:
            raise SqlParseError("Exactly one SQL statement is required")
        return tree
