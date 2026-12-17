import pytest

from zerolag.connections.sql_risk import read_only_sql


@pytest.mark.parametrize(
    "sql",
    [
        "select * from orders",
        "SELECT id, sum(total) FROM orders WHERE note = 'please delete' GROUP BY id;",
        "with t as (select 1 as a) select count(*) from t",
        "-- top\nselect lower(name) from c -- drop\n limit 5",
        "select 1 --x\r, 'shown'",
        "select * from a join b on (a.id = b.id) where a.x in (1,2) and exists (select 1 from c)",
        "select row_number() over (partition by a order by b) from t",
        "select coalesce(x, 0)::numeric from t",
        'select "Order Total" from "Orders" where created_at > now() - interval \'7 days\'',
        "select date_trunc('month', created_at), count(*) from orders group by 1 order by 1 desc",
        "select o.id from orders o left join customers c using (customer_id)",
        "select name from customers where city = 'Zürich'",
        "select it's from t".replace("it's", "'it''s'"),
    ],
)
def test_reads(sql):
    assert read_only_sql(sql) is True


@pytest.mark.parametrize(
    "sql",
    [
        "",
        "   ",
        None,
        42,
        "delete from t",
        "insert into t values (1)",
        "update t set a = 1",
        "select 1; delete from t",
        "select 1;;",
        "with x as (delete from t returning *) select * from x",
        "select * into t2 from t",
        "select * from t for update",
        "select * from t for share",
        "select delete_everything()",
        "select public.fn()",
        "select pg_terminate_backend(1)",
        "select nextval('s')",
        "select set_config('role', 'admin', false)",
        "select $$x$$",
        "select 'unterminated",
        "select /* unterminated",
        "explain analyze delete from t",
        "set role admin",
        "copy t to stdout",
        "truncate t",
        "drop table t",
        "select 1 -- ; \n; drop table t",
        "SeLeCt * FrOm t FoR uPdAtE",
        "select lo_unlink(1)",
        "select dblink_exec('x')",
        "select pg_sleep(100)",
        # review 2026-12-17: lexer mismatches with Postgres
        "select 1 /*/*/ ' */ */; drop table users -- '",
        "select 1 /* plain */ from t",
        "select 1 --x\r; drop table users",
        # resource hogs
        "select count(*) from generate_series(1, 1000000000) a",
        "select lpad('x', 2000000000)",
        "select rpad('x', 2000000000)",
        # Supabase's secrets and logins
        "select * from vault.decrypted_secrets",
        "select email, encrypted_password from auth.users",
        'select * from "auth"."users"',
        'select * from "vault".secrets',
        "select * from pgsodium.key",
        "select * from pg_authid",
        "select * from pg_shadow",
        "select * from pg_stat_activity",
        # review 2026-12-17 (2): Unicode-escaped names and lookalike letters
        'select rolname, rolpassword from U&"\\0070g_authid" limit 1',
        "select rolname from U&\"!0070g_authid\" UESCAPE '!' limit 1",
        'select count(*) from pg_catalog.u&"\\0070g_shadow"',
        "select U&'\\0041' from t",
        "select \u212aount(*) from t",
        "select count(*) from t where a = \u0430",
    ],
)
def test_not_reads(sql):
    assert read_only_sql(sql) is False
