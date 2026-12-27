# SQL parser

`backend/app/sql/parser.py` wraps [postgast](https://pypi.org/project/postgast/)
0.5.0 (BSD-2-Clause, libpg_query) behind the `SqlParser` interface. It is a
parser only. **No read-only gate exists yet and nothing executes SQL.**

**Parsing is not authorization.** A successful parse says the text is one
syntactically valid statement. It says nothing about whether the statement is
read-only, which objects or functions it reaches, or who may run it. Statements
such as `DELETE` and `DROP TABLE` parse successfully. A later gate must decide
with an allow-list over the tree, backed by a database role that cannot write.

## Grammar version

The bundled grammar is PostgreSQL 18 (`version` 180006).

All accepted statements in the regression corpus were also sent to real
PostgreSQL 14, 15, 16, 17 and 18 servers; none returned a syntax error.
Newer syntax parses here but fails on older servers:

| Syntax | Server needed |
|---|---|
| `JSON_TABLE`, `MERGE ... RETURNING` | 17 |
| `GENERATED ... VIRTUAL`, `RETURNING old.*, new.*` | 18 |

Neon offers several major versions and the version is fixed per project. Run
`select version();` on the target project before Phase 2. If it is older than
18, the gate must reject or tolerate server-side errors for newer syntax.

## Fails closed

`SqlParseError` is raised, and the SQL must not run, for:

- input over 4000 characters, or containing a NUL byte
- anything but exactly one statement (blank, comments only, or several)
- anything the grammar rejects, including unterminated strings and comments
- nesting beyond the tree conversion limit (about 23 nested `SELECT`s)
- any other failure inside the parser

The error message never contains the SQL. Fields holding their default value are
absent from the returned tree, so a later gate must not read absence as safety.

## Unsupported syntax

- psql meta commands (`\copy`, `\d`)
- client-library placeholders (`:name`, `%s`); `$1` parses
- other dialects: backtick or `[bracket]` identifiers, `TOP n`, `LIMIT a, b`

## Regression corpus

`backend/tests/sql/` holds the accept and reject cases. The `validate` function
there is a probe showing that the tree exposes what a gate needs. It is not the
production gate and must not be imported by application code.
