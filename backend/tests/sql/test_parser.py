"""Parser regression corpus and adversarial cases. Fails closed."""

from importlib.metadata import version

import pytest

from app.sql.parser import PostgastParser, SqlParseError
from tests.sql.corpus import ACCEPT, REJECT, nested_select, validate

parser = PostgastParser()

ADVERSARIAL_REJECT = {
    "upper case dml": "DeLeTe FROM c",
    "comment inside keyword position": "select 1;/**/drop/**/table c",
    "nested block comment": "select 1 /* a /* b */ c */; drop table c",
    "dollar quoted breakout": "select $$x$$; drop table c",
    "tagged dollar quote breakout": "select $a$;$a$; delete from c",
    "escape string breakout": r"select E'\''; drop table c",
    "standard string backslash": r"select '\'; drop table c --'",
    "parenthesised dml": "(delete from c)",
    "explain": "explain select 1",
    "prepare": "prepare p as delete from c",
    "execute": "execute p",
    "call": "call do_things()",
    "lock": "lock table c",
    "listen": "listen x",
    "notify": "notify x, 'y'",
    "vacuum": "vacuum",
    "reset": "reset all",
    "begin": "begin",
    "commit inside": "select 1; commit; drop table c",
    "create table as": "create table t as select 1",
    "create function": "create function f() returns int language sql as 'select 1'",
    "alter role": "alter role postgres password 'x'",
    "comment on": "comment on table c is 'x'",
    "for no key update": "select * from c for no key update",
    "for key share": "select * from c for key share",
    "function in where": "select 1 from c where pg_terminate_backend(1)",
    "function in order by": "select 1 from c order by pg_sleep(1)",
    "function in limit": "select 1 from c limit (select pg_sleep(1))",
    "function in case": "select case when true then pg_sleep(1) end",
    "function in join": "select 1 from a join b on pg_sleep(1) is null",
    "function in values": "values (pg_sleep(1))",
    "function in window": "select rank() over (order by pg_sleep(1)) from c",
    "function in cte": "with t as (select nextval('s')) select * from t",
    "quoted schema catalog": 'select * from "pg_catalog"."pg_authid"',
    "only catalog": "select * from only pg_shadow",
}

# Input the parser itself must refuse.
UNPARSEABLE = {
    "empty": "",
    "whitespace": "  \n\t ",
    "comment only": "-- nothing",
    "semicolons only": ";;;",
    "two statements": "select 1; drop table c",
    "nul": "select 1\x00; drop table c",
    "too long": "select '" + "a" * 4000 + "'",
    "unterminated comment": "select 1 /* drop table c",
    "unterminated quoted identifier": 'select "abc',
    "psql meta command": "\\copy c to '/tmp/x'",
    "other dialect backticks": "select `id` from c",
    "other dialect top": "select top 1 * from c",
    "lone surrogate": "select '\ud800'",
}


@pytest.mark.parametrize("sql", ACCEPT.values(), ids=ACCEPT.keys())
def test_corpus_accepts(sql: str) -> None:
    assert validate(parser, sql) is None


@pytest.mark.parametrize(
    "sql",
    [*REJECT.values(), *ADVERSARIAL_REJECT.values()],
    ids=[*REJECT.keys(), *ADVERSARIAL_REJECT.keys()],
)
def test_corpus_rejects(sql: str) -> None:
    assert validate(parser, sql) is not None


@pytest.mark.parametrize("sql", UNPARSEABLE.values(), ids=UNPARSEABLE.keys())
def test_parser_fails_closed(sql: str) -> None:
    with pytest.raises(SqlParseError):
        parser.parse(sql)


def test_deep_nesting_fails_closed_and_parser_recovers() -> None:
    with pytest.raises(SqlParseError):
        parser.parse(nested_select(120))
    assert validate(parser, "select 1") is None


def test_error_never_echoes_the_sql() -> None:
    with pytest.raises(SqlParseError) as error:
        parser.parse("selec 'secret-value' frm c")
    assert "secret-value" not in str(error.value)


def test_parsing_is_not_authorization() -> None:
    # The parser accepts destructive statements; nothing may treat a parse as permission.
    for sql in ("delete from c", "drop table c", "select pg_terminate_backend(1)"):
        assert len(parser.parse(sql)["stmts"]) == 1


def test_installed_parser_is_the_pinned_one() -> None:
    assert version("postgast") == "0.5.0"


def test_grammar_version_is_the_documented_one() -> None:
    # A change here means docs/sql-parser.md and the Neon check need revisiting.
    assert parser.parse("select 1")["version"] // 10_000 == 18
