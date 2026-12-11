"""Promote the reviewed v0.5.0 Mail bundle after the additive production D1 upgrade."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Protocol

from . import production_plan as reviewed
from .production_cutover import (
    Artifact, DatabaseClient, HEX, HealthError, Journal, NAMES, ProvisionError, SchemaReader, Snapshot,
    cutover, digest, observe, production_context, public_health, retained_graph, verify_pins,
)
from .staging import ACCOUNT, DATABASES, LEASE_MIGRATION, Cloudflare, Role, StageError
from .worker_artifact import ROOT, safe_read, verify

from mail_schema_contract import SchemaContract, expected_schema

WORKFLOW = "rewrite-production-upgrade.yml"
INSPECT = "INSPECT_TYPESCRIPT_PRODUCTION_LEASES_0021"
APPLY = "APPLY_TYPESCRIPT_PRODUCTION_LEASES_0021"
HISTORY = "SELECT name FROM d1_migrations ORDER BY id"
SOURCE = re.compile(r"[0-9a-f]{40}")
NUMERIC = re.compile(r"[1-9][0-9]{0,19}")
RUNTIME = ("workers/ts", "workers/deployment")


@dataclass(frozen=True)
class Upgrade:
    artifact: Artifact
    folder: Path
    plan_sha256: str
    artifact_id: str
    migration_sha256: str


def verify_lineage(source: str) -> None:
    for args in (("merge-base", "--is-ancestor", source, "HEAD"),
                 ("diff", "--quiet", source, "HEAD", "--", *RUNTIME),
                 ("diff", "--quiet", "HEAD", "--", *RUNTIME)):
        process = subprocess.run(["git", *args], cwd=ROOT, timeout=30, check=False, capture_output=True)
        if process.returncode:
            raise StageError("production_upgrade_runtime_source_changed")


def checked_upgrade(
    folder: Path, plan_path: Path, plan_sha256: str, *, activation_order: tuple[str, ...] = NAMES,
) -> Upgrade:
    raw = safe_read(plan_path)
    if len(raw) > 64 * 1024 or hashlib.sha256(raw).hexdigest() != plan_sha256:
        raise StageError("production_upgrade_plan_digest_unverified")
    plan = json.loads(raw)
    if (not isinstance(plan, dict) or plan.get("schema") != "amail-typescript-production-plan/v1"
            or plan.get("realm") != "production" or plan.get("writes") is not False
            or plan.get("requires_fresh_production_observation") is not True
            or plan.get("mail_activation_order") != list(activation_order)
            or not isinstance(candidate := plan.get("candidate"), dict)):
        raise StageError("production_upgrade_plan_unverified")
    producer = {key: candidate.get(key) for key in ("kind", "source_sha", "run_id", "run_attempt")}
    source = producer["source_sha"]
    run_id = producer["run_id"]
    identifier = candidate.get("artifact_id")
    manifest_sha256 = candidate.get("manifest_sha256")
    if (producer["kind"] != "hosted" or producer["run_attempt"] != "1"
            or not isinstance(source, str) or not SOURCE.fullmatch(source)
            or not isinstance(run_id, str) or not NUMERIC.fullmatch(run_id)
            or not isinstance(identifier, str) or not NUMERIC.fullmatch(identifier)
            or not isinstance(manifest_sha256, str) or not HEX.fullmatch(manifest_sha256)):
        raise StageError("production_upgrade_artifact_identity_unverified")
    verify_lineage(source)
    raw_manifest = safe_read(folder / "manifest.json")
    if hashlib.sha256(raw_manifest).hexdigest() != manifest_sha256:
        raise StageError("production_upgrade_manifest_digest_unverified")
    checked_source = {"kind": "hosted", "source_sha": source, "run_id": run_id, "run_attempt": "1"}
    verify(folder, producer=checked_source)
    sums = json.loads(raw_manifest)["files"]
    roles, history = reviewed.deployment_plan(folder, sums, mail_tail=(LEASE_MIGRATION,))
    if plan.get("workers") != roles or plan.get("migration_history") != history:
        raise StageError("production_upgrade_plan_projection_changed")
    staged = plan.get("staging")
    if (not isinstance(staged, dict) or not isinstance(staged_artifacts := staged.get("artifacts"), dict)
            or staged_artifacts.get("amail-workers-typescript") != identifier):
        raise StageError("production_upgrade_staging_unreviewed")

    body: dict[str, bytes] = {}
    configs: dict[str, Role] = {}
    digests: dict[str, str] = {}
    for name in NAMES:
        cfg = json.loads(safe_read(folder / f"{name}.json"))
        app = cfg["main"]
        body[name] = safe_read(folder / app)
        digests[name] = roles[name]["module_sha256"]
        if hashlib.sha256(body[name]).hexdigest() != digests[name]:
            raise StageError("production_upgrade_module_changed")
        configs[name] = Role(name, app, reviewed.root_configuration(cfg), cfg["compatibility_date"],
                             tuple(sorted(cfg.get("compatibility_flags", []))))
    verify_database_binding(configs["api"])
    migration = history[f"mail-migrations/{LEASE_MIGRATION}"]
    return Upgrade(Artifact(configs, body, digests, checked_source), folder, plan_sha256, identifier, migration)


def verify_database_binding(role: Role) -> None:
    database_id = DATABASES["production"][0]
    bindings = [binding for binding in role.config["d1_databases"] if binding["binding"] == "MAIL_DB"]
    if (len(bindings) != 1 or bindings[0].get("database_id") != database_id
            or bindings[0].get("migrations_dir") != "mail-migrations"
            or bindings[0].get("migrations_table", "d1_migrations") != "d1_migrations"):
        raise StageError("production_upgrade_database_unverified")


def apply_schema(upgrade: Upgrade, journal: Journal) -> None:
    folder = upgrade.folder.resolve(strict=True)
    artifact = upgrade.artifact
    verify(folder, producer=artifact.source)
    api_config = json.loads(safe_read(folder / "api.json"))
    if reviewed.root_configuration(api_config) != artifact.roles["api"].config:
        raise StageError("production_upgrade_database_unverified")
    verify_database_binding(artifact.roles["api"])
    migration = safe_read(folder / "mail-migrations" / LEASE_MIGRATION)
    if hashlib.sha256(migration).hexdigest() != upgrade.migration_sha256:
        raise StageError("production_upgrade_migration_changed")
    # The reviewed remote migration history admits only the 0021 tail. An
    # ambiguous subprocess result records intent and leaves recovery to a new inspection.
    journal.emit("lease_schema_migration_requested", migration=LEASE_MIGRATION, sha256=upgrade.migration_sha256)
    env = os.environ | {"CI": "true", "WRANGLER_SEND_METRICS": "false"}
    env.pop("CLOUDFLARE_ENV", None)
    try:
        result = subprocess.run(["pnpm", "exec", "wrangler", "d1", "migrations", "apply",
                                 "MAIL_DB", "--remote", "--config", str(folder / "api.json")],
                                cwd=ROOT / "workers/ts", env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=600, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise StageError("production_upgrade_migration_outcome_unverified") from error
    journal.emit("lease_schema_migration_returned", process_exit_code=result.returncode)
    if result.returncode:
        raise StageError("production_upgrade_migration_outcome_unverified")


class RetainedGraph(Protocol):
    def __call__(
        self, api: Cloudflare, roles: dict[str, Role], catalog: list[dict[str, Any]],
        *, schema: SchemaContract, schema_reader: SchemaReader,
    ) -> dict[str, Any]: ...


def upgrade_mail(
    api: Cloudflare, upgrade: Upgrade, journal: Journal, run: str, expected: str | None,
    *, read_schema: SchemaReader, migrate: Callable[[Upgrade, Journal], None] = apply_schema,
    read_retained: RetainedGraph = retained_graph, probe_api: Callable[[], None] = public_health,
) -> dict[str, Any] | None:
    artifact = upgrade.artifact
    migrations = upgrade.folder / "mail-migrations"
    contracts = {count: expected_schema(count, migration_directory=migrations) for count in (20, 21)}
    previous, target = contracts[20].migrations, contracts[21].migrations
    if len(tuple(migrations.glob("*.sql"))) != 21 or target != (*previous, LEASE_MIGRATION):
        raise StageError("production_upgrade_migration_history_unverified")
    observed = 0
    last_graph: dict[str, Any] = {}

    def read_graph(
        client: Cloudflare, roles: dict[str, Role], catalog: list[dict[str, Any]],
    ) -> dict[str, Any]:
        nonlocal observed, last_graph
        recorded = read_schema(HISTORY)
        revision = next((count for count, contract in contracts.items()
                         if recorded == [{"name": name} for name in contract.migrations]), None)
        if revision is None:
            raise StageError("production_upgrade_migration_history_unverified")
        graph = read_retained(client, roles, catalog, schema=contracts[revision], schema_reader=read_schema)
        if graph.get("schema") != list(contracts[revision].migrations):
            raise StageError("production_upgrade_schema_unverified")
        observed, last_graph = revision, graph
        return graph

    def prepare_activation(start: Snapshot) -> Snapshot:
        revision = observed
        wanted_graph = digest(last_graph | {"schema": list(target)})
        if revision == 20:
            verify_pins(api, start.pins)
            if read_schema(HISTORY) != [{"name": name} for name in previous]:
                raise StageError("production_upgrade_migration_history_changed")
            migrate(upgrade, journal)
        ready = observe(api, artifact, read_graph)
        if observed != 21 or ready != Snapshot(start.pins, start.versions, wanted_graph):
            raise StageError("production_upgrade_graph_or_schema_changed")
        journal.emit("lease_schema_verified", migration=21, graph_sha256=ready.graph_sha256,
                     migration_history_sha256=digest(list(target)), plan_sha256=upgrade.plan_sha256,
                     artifact_id=upgrade.artifact_id)
        return ready

    return cutover(api, artifact, journal, run, expected, read_graph=read_graph, probe_api=probe_api,
                   prepare_activation=prepare_activation)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--inspect", action="store_true")
    modes.add_argument("--apply", action="store_true")
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--reviewed-predecessor")
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    if not HEX.fullmatch(args.plan_sha256):
        parser.error("plan digest must be SHA-256")
    if args.apply:
        if args.receipt is None or not HEX.fullmatch(args.reviewed_predecessor or ""):
            parser.error("apply requires the separately reviewed predecessor digest and a new receipt path")
    elif args.receipt is not None or args.reviewed_predecessor is not None:
        parser.error("inspect accepts no predecessor digest or receipt path")
    paths = [args.journal, *([args.receipt] if args.receipt is not None else [])]
    if (len({path.resolve() for path in paths}) != len(paths)
            or any(not path.resolve().is_relative_to(ROOT / ".temp") or path.exists() for path in paths)):
        parser.error("journal and receipt must be distinct new files under repository .temp")
    try:
        run = production_context(args.apply, workflow=WORKFLOW, inspect_word=INSPECT, apply_word=APPLY)
        upgrade = checked_upgrade(args.bundle, args.plan, args.plan_sha256)
        token = os.environ["CLOUDFLARE_API_TOKEN"]
        scripts = {name: role.config["name"] for name, role in upgrade.artifact.roles.items()}
        api = Cloudflare(token, scripts, realm="production")
        database = DatabaseClient(ACCOUNT, token, "production")
        journal = Journal(args.journal, upgrade.artifact.source, run)
        receipt = upgrade_mail(api, upgrade, journal, run, args.reviewed_predecessor,
                               read_schema=lambda sql: database.query(sql)["results"])
        if receipt is not None:
            with args.receipt.open("x", encoding="utf-8") as output:
                json.dump(receipt, output, sort_keys=True, indent=2)
                output.write("\n")
    except StageError as error:
        print(f"production_upgrade=UNVERIFIED reason={error}", file=sys.stderr)
        return 1
    except (ValueError, OSError, KeyError, TypeError, AttributeError, HealthError, ProvisionError,
            subprocess.SubprocessError) as error:
        print(f"production_upgrade=UNVERIFIED kind={type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
