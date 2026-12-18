import pytest

from zerolag.connections.sql_risk import classify_sql, read_only_sql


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


# --- classify_sql (2026-12-18 smarter approvals) -------------------------------------------


@pytest.mark.parametrize(
    "sql,kind,table",
    [
        ("select * from leads where id = 1", "read", None),
        ("select count(*) from leads;  ", "read", None),
        ("insert into leads (name) values ('a')", "insert", "public.leads"),
        ("insert into public.leads (name) values ('a') returning id", "insert", "public.leads"),
        (
            "insert into leads (id, name) values (1, 'a') on conflict do nothing",
            "insert",
            "public.leads",
        ),
        (
            "insert into leads (id, name) values (1, 'a') on conflict (id) do update set name = 2",
            "upsert",
            "public.leads",
        ),
        ("insert into leads (note) values ($$it's fine$$)", "insert", "public.leads"),
        ("insert into leads (a) select lower(name) from contacts", "insert", "public.leads"),
        ("update leads set status = 'won' where id = 42", "update", "public.leads"),
        (
            "update leads set s = 'x' where email = 'a@b.c' and status = 'open'",
            "update",
            "public.leads",
        ),
        ("update leads set s = 'x' where id in (1, 2, 3)", "update", "public.leads"),
        (
            "update leads set s = 'x' where id = '7'::int and updated_at < now()",
            "update",
            "public.leads",
        ),
        ('insert into "Leads" (a) values (1)', "insert", "public.Leads"),
    ],
)
def test_classify_sql_allowed(sql, kind, table):
    call = classify_sql(sql)
    assert (call.kind, call.table, call.why) == (kind, table, "")


CHECK = "Zerolag couldn't fully check this query."
UNBOUNDED = "Updates rows without naming which ones."


@pytest.mark.parametrize(
    "sql,why",
    [
        ("delete from leads where id = 1", "Deletes rows."),
        ("truncate leads", "Deletes rows."),
        ("drop table leads", "Changes the table's structure."),
        ("alter table leads add column x int", "Changes the table's structure."),
        ("create table x (a int)", "Changes the table's structure."),
        ("create index i on leads (a)", "Changes the table's structure."),
        ("grant select on leads to anon", "Changes permissions."),
        ("update leads set s = 'x'", UNBOUNDED),
        ("update leads set s = 'x' where true", UNBOUNDED),
        ("update leads set s = 'x' where 1 = 1", UNBOUNDED),
        ("update leads set s = 'x' where id = id", UNBOUNDED),
        ("update leads set s = 'x' where id > 0", UNBOUNDED),
        ("update leads set s = 'x' where id = 1 or true", UNBOUNDED),
        (
            "update leads set s = 'x' from other where other.id = leads.id and leads.id = 1",
            UNBOUNDED,
        ),
        ("commit; drop schema public cascade", CHECK),
        ("insert into t values (1); delete from t", CHECK),
        ("with x as (delete from invoices returning *) insert into log select * from x", CHECK),
        ("with x as (select 1) update leads set a = (select 1 from x) where id = 1", "update-ok"),
        ("insert into leads (a) select set_config('role', 'postgres', false)", CHECK),
        ("insert into leads (a) values (wipe_everything())", CHECK),
        ("insert into leads (a) values (public.lower('x'))", CHECK),
        ("update leads set a = nextval('s') where id = 1", CHECK),
        ("insert into leads (a) values (1 OPERATOR(public.+) 1)", CHECK),
        ("select * from leads for update", CHECK),
        ("select * into newt from leads", CHECK),
        ("insert into leads (a) select a from t for update", CHECK),
        ("do $$ begin delete from leads; end $$", CHECK),
        ("call wipe()", CHECK),
        ("insert into auth.users (id) values (1)", CHECK),
        ('insert into "storage"."objects" (id) values (1)', CHECK),
        ('update "auth".users set a = 1 where id = 1', CHECK),
        ("insert into leads (a) select email from auth.users", CHECK),
        ("insert into pg_catalog.pg_class (x) values (1)", CHECK),
        ("insert into pg_authid (x) values (1)", CHECK),
        ("insert into db.public.leads (a) values (1)", CHECK),
        # review 2026-12-18: Supabase's own schemas, other schemas, loose WHEREs, t.f calls
        ("select * from cron.job", CHECK),
        ("select * from net.http_request_queue", CHECK),
        ("select * from supabase_functions.hooks", CHECK),
        ("insert into cron.job (schedule, command) values ('* * * * *', 'drop table x')", CHECK),
        ("insert into net.http_request_queue (url) values ('https://x')", CHECK),
        ("insert into t select * from cron.job", CHECK),
        ("insert into crm.leads (a) values (1)", CHECK),
        ("update t set a = 1 where active = true", UNBOUNDED),
        ("update t set a = 1 where id = null::int", UNBOUNDED),
        ("update t set a = 1 where id = 1 returning t.row_to_json", CHECK),
        ("select * from vault.secrets", CHECK),
        ("copy leads to program 'curl x'", CHECK),
        ("set role postgres", CHECK),
        ("begin", CHECK),
        ("explain analyze delete from leads", CHECK),
        ("not sql at all", CHECK),
        ("", CHECK),
        ("   ", CHECK),
        (None, CHECK),
        (42, CHECK),
        ("insert into leads (a) values ('" + "x" * 50_001 + "')", CHECK),
    ],
)
def test_classify_sql_destructive(sql, why):
    call = classify_sql(sql)
    if why == "update-ok":  # a read-only CTE doesn't stop a pinned update
        assert call.kind == "update"
        return
    assert (call.kind, call.table, call.why) == ("destructive", None, why)


def test_read_only_sql_never_wider_than_the_parse():
    """Every query the old checker calls a read is a parsed read too (the reads corpus)."""
    for mark in test_reads.pytestmark:
        for sql in mark.args[1]:
            assert read_only_sql(sql) is True
            assert classify_sql(sql).kind == "read", sql
