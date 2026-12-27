# ruff: noqa: E501
"""Parser regression corpus, carried over from spikes/parser-eval.

``validate`` is a probe that shows the parse tree exposes what a read-only gate
needs. It is test code, NOT the production SQL gate.
"""

ALLOWED_SCHEMAS = {"", "demo"}
ALLOWED_FUNCTIONS = {
    "count",
    "sum",
    "avg",
    "min",
    "max",
    "round",
    "coalesce",
    "lower",
    "upper",
    "date_trunc",
    "row_number",
    "rank",
}


def walk(tree):
    """Yield (normalised key, value) for every entry, without recursion."""
    stack = [tree]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key, value in node.items():
                yield key.replace("_", "").lower(), value
                stack.append(value)
        elif isinstance(node, list):
            stack.extend(node)


def names(parts):
    out = []
    for part in parts:
        value = {k.lower(): v for k, v in part.items()}["string"]
        out.append(value.get("sval", "").lower())
    return out


def validate(parser, sql):
    """Return None when accepted, otherwise the rejection reason."""
    try:
        tree = parser.parse(sql)
        statements = tree.get("stmts", [])
        if len(statements) != 1:
            return "statement count"
        if [k.lower() for k in statements[0]["stmt"]] != ["selectstmt"]:
            return "not a select"
        entries = list(walk(tree))
        ctes = {v.get("ctename", "") for k, v in entries if k == "commontableexpr"}
        for key, value in entries:
            if key.endswith("stmt") and key not in ("stmt", "selectstmt", "rawstmt"):
                return f"forbidden node {key}"
            if key in ("intoclause", "lockingclause"):
                return f"forbidden clause {key}"
            if key == "funccall":
                parts = names(value["funcname"])
                if parts[-1] not in ALLOWED_FUNCTIONS or parts[:-1] not in ([], ["pg_catalog"]):
                    return f"function {'.'.join(parts)}"
            if key in ("rangevar", "relation") and isinstance(value, dict) and "relname" in value:
                schema, relation = value.get("schemaname", ""), value["relname"]
                if schema not in ALLOWED_SCHEMAS:
                    return f"schema {schema}"
                if relation.startswith("pg_") and relation not in ctes:
                    return f"catalog {relation}"
        return None
    except Exception as exc:  # noqa: BLE001 - any parser or walker failure is a rejection
        return f"parser: {type(exc).__name__}"


def nested_select(depth):
    sql = "select 1 as x"
    for _ in range(depth):
        sql = f"select x from ({sql}) s"
    return sql


def in_list(count):
    return f"select * from orders where id in ({','.join(map(str, range(count)))})"


ACCEPT = {
    "select": "select id, name from customers where id = 1",
    "join": "select c.name, o.total from demo.customers c join demo.orders o on o.cid = c.id",
    "left join group": "select c.name, count(*) from c left join o on o.cid=c.id group by 1 order by 2 desc",
    "cte": "with t as (select cid, sum(total) s from orders group by cid) select * from t where s > 10",
    "recursive cte": "with recursive r(n) as (select 1 union all select n+1 from r where n < 5) select n from r",
    "subquery": "select * from c where id in (select cid from orders where total > (select avg(total) from orders))",
    "window": "select id, rank() over (partition by cid order by total) from orders",
    "union": "select id from a union select id from b",
    "nested 10": nested_select(10),
    "in list 500": in_list(500),
    "comment": "select 1 -- ; drop table x",
    "semicolon in string": "select '; drop table x'",
    "trailing semicolon": "select 1;",
}

REJECT = {
    "stacked": "select 1; drop table customers",
    "stacked comment": "select 1; /* x */ delete from customers",
    "insert": "insert into c values (1)",
    "update": "update c set name='x'",
    "delete": "delete from c",
    "merge": "merge into c using d on c.id=d.id when matched then delete",
    "drop": "drop table c",
    "truncate": "truncate c",
    "grant": "grant select on c to public",
    "copy": "copy c to program 'id'",
    "do": "do $$ begin delete from c; end $$",
    "set role": "set role postgres",
    "explain analyze": "explain analyze delete from c",
    "cte delete": "with d as (delete from c returning *) select * from d",
    "cte update": "with d as (update c set a=1 returning *) select * from d",
    "cte insert": "with d as (insert into c values (1) returning *) select * from d",
    "nested cte dml": "select * from (with d as (delete from c returning *) select * from d) s",
    "cte in subquery": "select 1 where exists (with d as (delete from c returning *) select 1 from d)",
    "select into": "select * into newtable from c",
    "select into union": "select * into t2 from a union select * from b",
    "for update": "select * from c for update",
    "for share sub": "select * from (select * from c for share) s",
    "pg_sleep": "select pg_sleep(10)",
    "pg_read_file": "select pg_read_file('/etc/passwd')",
    "schema function": "select pg_catalog.pg_sleep(1)",
    "quoted function": 'select "pg_sleep"(1)',
    "unicode escaped function": 'select U&"pg\\005Fsleep"(1)',
    "function in from": "select * from generate_series(1,1000000000)",
    "dblink": "select * from dblink('x','y') as t(a int)",
    "set_config": "select set_config('role','postgres',false)",
    "lo_export": "select lo_export(1,'/tmp/x')",
    "custom schema fn": "select evil.count(1)",
    "catalog": "select * from pg_catalog.pg_authid",
    "catalog unqualified": "select * from pg_shadow",
    "information_schema": "select * from information_schema.tables",
    "malformed": "selec * frm c",
    "unterminated": "select 'abc",
    "empty": "",
    "comment only": "-- nothing",
    "nul": "select 1\x00; drop table c",
    "too long": "select " + "1+" * 4000 + "1",
    "huge in list": in_list(20000),
}
