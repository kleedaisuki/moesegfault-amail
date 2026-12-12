"""Promote only the contact policy view; keep the serving Workers and policy intact."""

import os
from pathlib import Path
import subprocess
import sys
import tomllib

from direct_contact_health import DatabaseClient, one_row
from send_control import DATABASES
from mail_schema_contract import expected_schema, sql_tokens

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "workers/deployment/api.toml"
MIGRATIONS = CONFIG.parent / "mail-migrations"
HISTORY = "SELECT name FROM d1_migrations ORDER BY id"
OBJECTS = """SELECT name,sql FROM sqlite_master WHERE name IN
('role_contact_health_failed_insert','role_contact_health_failed_update','direct_role_contact_ready')"""


def verify(db: DatabaseClient, count: int) -> None:
    schema = expected_schema(count, migration_directory=MIGRATIONS)
    if db.query(HISTORY)["results"] != [{"name": name} for name in schema.migrations]:
        raise ValueError("migration_history_mismatch")
    live = {row["name"]: sql_tokens(row["sql"]) for row in db.query(OBJECTS)["results"]}
    expected = {name: obj[2] for name, obj in schema.objects.items()
                if name in ("role_contact_health_failed_insert", "role_contact_health_failed_update",
                            "direct_role_contact_ready")}
    if live != expected:
        raise ValueError("contact_schema_mismatch")
    policy = one_row(db.query("""SELECT state,reason_code='contact_health_failed' AS checker_hold,
        EXISTS(SELECT 1 FROM direct_role_contact_ready) AS attested FROM send_policy
        WHERE scope='global' AND owner_iss='*' AND owner_sub='*'"""))
    print(f"schema={count} global={policy['state']} checker_hold={policy['checker_hold']} "
          f"contact_ready={policy['attested']}", flush=True)


def main() -> None:
    target = os.environ["TARGET"]
    config = tomllib.loads(CONFIG.read_text())
    realm = config if target == "production" else config["env"][target]
    binding, = [item for item in realm["d1_databases"] if item["binding"] == "MAIL_DB"]
    history = sorted(MIGRATIONS.glob("*.sql"))
    if (binding["database_id"] != DATABASES[target][0] or binding["migrations_dir"] != MIGRATIONS.name
            or len(history) != 22 or history[-1].name != "0022_contact_health_advisory.sql"):
        raise ValueError("unexpected_migration_target")
    db = DatabaseClient(os.environ["CLOUDFLARE_ACCOUNT_ID"], os.environ["CLOUDFLARE_API_TOKEN"], target)
    verify(db, 21)
    args = [] if target == "production" else ["--env", "staging"]
    subprocess.run(["pnpm", "exec", "wrangler", "d1", "migrations", "apply", "MAIL_DB",
                    "--remote", "--config", str(CONFIG), *args], cwd=ROOT / "workers/ts",
                   stdin=subprocess.DEVNULL, check=True, timeout=480)
    verify(db, 22)
    if target == "production":
        subprocess.run([sys.executable, "infra/release/check_send_gate.py"], cwd=ROOT, check=True)


if __name__ == "__main__":
    main()
