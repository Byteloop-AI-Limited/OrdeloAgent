"""Build the bc1b86a test schema locally, without importing conftest or any app config."""

import argparse
import ast
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
MIGRATION = ROOT / "ordelo_datamodels/migrations/restaurant_mode_p1.sql"
REV = "bc1b86a"
LOCAL = "postgresql://postgres@localhost:5544"


def local_env():
    """Do not let PGHOSTADDR, service files, or other libpq env vars redirect psql."""
    return {**{k: v for k, v in os.environ.items() if not k.startswith("PG")},
            "PGHOSTADDR": "127.0.0.1", "PGSSLMODE": "disable"}


def local_uri(dbname):
    if len(dbname) > 63 or not re.fullmatch(r"postgres|ordelo_wp_a4|ordelo_rehearsal(?:_[a-z0-9_]+)?", dbname):
        raise ValueError("Expected a local rehearsal database name, not a URI")
    return f"{LOCAL}/{dbname}"


def connect(dbname):
    return psycopg.connect(local_uri(dbname), hostaddr="127.0.0.1", sslmode="disable", autocommit=True)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True,
                                   env={**os.environ, "GIT_NO_LAZY_FETCH": "1"})


@lru_cache(maxsize=1)
def baseline_commands():
    """Take the migration list, shims and dispatch snippet from the pinned fixture."""
    def old(path):
        return git("show", f"{REV}:{path}")

    constants = {}
    for stmt in ast.parse(old("tests/sql/conftest.py")).body:
        if isinstance(stmt, ast.Assign) and isinstance(stmt.targets[0], ast.Name):
            name = stmt.targets[0].id
            if name in {"MIGRATION_FILES", "_GEN_RANDOM_BYTES_STUB", "_PG_CRON_STUB",
                        "_PG_NET_STUB", "_PGCRYPTO_STATEMENT"}:
                constants[name] = ast.literal_eval(stmt.value)
    paths = git("ls-tree", "-r", "--name-only", REV, "ordelo_datamodels").splitlines()
    owners = {}
    for path in paths:
        p = Path(path)
        if p.suffix == ".sql" and not {"archive", "_archive", "migrations"}.intersection(p.parts):
            owners.setdefault(p.name, []).append(path)

    commands = [constants[key] for key in ("_GEN_RANDOM_BYTES_STUB", "_PG_CRON_STUB", "_PG_NET_STUB")]
    commands.extend((old("tests/sql/minimal_schema.sql"),
                     # Live already has city; bc1b86a's stand-in didn't need it yet.
                     "ALTER TABLE public.restaurant_master ADD COLUMN city text NOT NULL DEFAULT 'Testville'"))
    for name in constants["MIGRATION_FILES"]:
        if name.startswith("migrations/"):
            path = f"ordelo_datamodels/{name}"
        else:
            (path,) = owners[name]
        if name == "restaurant_customer_disclosure.sql":
            commands.append("ALTER TABLE public.food_order ADD COLUMN IF NOT EXISTS storefront text, "
                            "ADD COLUMN IF NOT EXISTS kitchen_note text")
        commands.append(old(path).replace(constants["_PGCRYPTO_STATEMENT"], ""))
    # G0 had the existing order writer; the pinned conftest did not exercise it.
    commands.append(old(owners["create_food_order_with_items.sql"][0]))
    dispatch = old(owners["delivery_dispatch.sql"][0])
    start = dispatch.index("CREATE OR REPLACE FUNCTION public.delivery_dispatch_stamp_channel")
    end_marker = "EXECUTE FUNCTION delivery_dispatch_stamp_channel ();"
    commands.extend((dispatch[start:dispatch.index(end_marker, start) + len(end_marker)],
                     "GRANT ALL ON ALL TABLES IN SCHEMA public TO service_role",
                     "GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO service_role"))
    return tuple(commands)


def load_baseline(conn):
    with conn.transaction():
        conn.execute("DROP SCHEMA IF EXISTS public, cron, net, extensions CASCADE")
        conn.execute("CREATE SCHEMA public")
        for role in ("anon", "authenticated", "service_role"):
            conn.execute(f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') "
                         f"THEN CREATE ROLE {role} NOLOGIN; END IF; END $$")
            conn.execute(f"GRANT USAGE ON SCHEMA public TO {role}")
        conn.execute("ALTER ROLE service_role BYPASSRLS")
        for statement in baseline_commands():
            conn.execute(statement)


def load_snapshot(conn, data):
    """Populate only writable local columns, using PostgreSQL's own JSON-to-row casting."""
    with conn.transaction():
        # The pinned fixture inserts an ELAS placeholder; the snapshot supplies the entire census.
        conn.execute("TRUNCATE public.restaurant_master CASCADE")
        for table, key in (("restaurant_master", "restaurant_master"), ("restaurant_admin", "restaurant_admin"),
                           ("rider_master", "riders"), ("t_invites", "t_invites_admins")):
            allowed = {name for (name,) in conn.execute(
                "SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 "
                "AND NOT attisdropped AND attgenerated = ''", (f"public.{table}",))}
            for index, row in enumerate(data[key], start=1):
                values = {key: val for key, val in row.items() if key in allowed}
                if table == "t_invites":  # Do not reuse live bearer codes even if present in G0.
                    values["invite_code"] = (f"ri_{index:032d}" if values.get("bot_key") == "rider"
                                             else f"rehearsal_{index:06d}")
                columns = sql.SQL(", ").join(map(sql.Identifier, values))
                conn.execute(sql.SQL("INSERT INTO {table} ({columns}) OVERRIDING SYSTEM VALUE "
                                     "SELECT {columns} FROM jsonb_populate_record(NULL::{table}, %s)")
                             .format(table=sql.Identifier("public", table), columns=columns), (Jsonb(values),))


def state(conn):
    """Include xmin and ctid to detect equal-value UPDATEs, not just differences in logical data."""
    return [conn.execute(f"SELECT xmin::text, ctid::text, to_jsonb(t) FROM public.{table} t ORDER BY {key}").fetchall()
            for table, key in (("restaurant_master", "rest_ref"), ("restaurant_admin", "phone"),
                               ("restaurant_admin_membership", "id"))]


def psql(dbname, path, **kwargs):
    return subprocess.run(["psql", local_uri(dbname), "-v", "ON_ERROR_STOP=1", "-X", "-f", str(path)],
                          cwd=ROOT, env=local_env(), **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("dbname", nargs="?", default="ordelo_rehearsal")
    args = parser.parse_args()
    if not re.fullmatch(r"ordelo_rehearsal(?:_[a-z0-9_]+)?", args.dbname) or len(args.dbname) > 63:
        parser.error("dbname must be a local ordelo_rehearsal database name (not a URI)")
    if not shutil.which("psql"):
        parser.error("psql is required on PATH")
    data = json.loads(args.snapshot.read_text())
    for key in list(os.environ):
        if key.startswith("PG"):
            del os.environ[key]
    # No routing configuration is loaded, and pg_net and pg_cron are inert local stand-ins.
    with connect("postgres") as conn:
        name = sql.Identifier(args.dbname)
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(name))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(name))
    with connect(args.dbname) as conn:
        load_baseline(conn)
        load_snapshot(conn, data)
        psql(args.dbname, HERE / "live_apply.sql", check=True)
        before = state(conn)
        psql(args.dbname, MIGRATION, check=True)
        if state(conn) != before:
            raise RuntimeError("first fill wrote rows on re-run")
    print("Rehearsal passed; first fill re-run changed no rows (including row versions).")


if __name__ == "__main__":
    main()
