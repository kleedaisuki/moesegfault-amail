"""Rehearse the reviewed production lease upgrade using SQLite and a stateful provider fixture."""

from __future__ import annotations

from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from typing import Any, cast
import unittest
from unittest.mock import patch

from . import production_plan
from . import production_upgrade as upgrade
from .cutover_journal import inspect_evidence
from .production_cutover import Journal, NAMES, SchemaReader
from .staging import Cloudflare, LEASE_MIGRATION, Role, StageError
from .test_production_cutover import Provider, fixture_artifact
from .worker_artifact import ROOT, ROLES, create, migration_paths
from mail_schema_contract import SchemaContract, verify_schema

MIGRATIONS = ROOT / "workers/deployment/mail-migrations"


class ProductionUpgradeTest(unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        scratch = ROOT / ".temp"
        scratch.mkdir(exist_ok=True)
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir=scratch)))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.artifact = fixture_artifact()
        # Reconstruct the historical 0021 bundle independently of later migrations.
        chain = self.folder / "mail-migrations"
        chain.mkdir()
        for source in sorted(MIGRATIONS.glob("*.sql"))[:21]:
            (chain / source.name).write_bytes(source.read_bytes())
        paths = [p for p in migration_paths() if p.parent.name != "mail-migrations" or (chain / p.name).exists()]
        self.enterContext(patch("infra.rewrite.worker_artifact.migration_paths", return_value=paths))
        self.candidate = upgrade.Upgrade(self.artifact, self.folder, "1" * 64, "13", "2" * 64)
        self.provider = Provider(self.artifact)
        self.api = cast(Cloudflare, self.provider)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE d1_migrations(id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        self.db.execute("PRAGMA foreign_keys=ON")
        for path in sorted(MIGRATIONS.glob("*.sql"))[:20]:
            self.apply_sql(path)
        self.drift = False
        self.uncertain = False
        self.deferred_ack = False

    def apply_sql(self, path: Path) -> None:
        self.db.executescript(path.read_text(encoding="utf-8"))
        self.db.execute("INSERT INTO d1_migrations(name) VALUES(?)", (path.name,))
        self.db.commit()

    def read(self, sql: str) -> list[dict[str, Any]]:
        return [dict(row) for row in self.db.execute(sql).fetchall()]

    def retained(
        self, api: Cloudflare, roles: dict[str, Role], catalog: list[dict[str, Any]],
        *, schema: SchemaContract, schema_reader: SchemaReader,
    ) -> dict[str, Any]:
        verify_schema(schema_reader, schema)
        self.assertIs(api, self.api)
        self.assertEqual(roles, self.artifact.roles)
        self.assertEqual(catalog, [self.provider.queue])
        return {"schema": list(schema.migrations), "policy": "changed" if self.drift else "unchanged"}

    def migrate(self, candidate: upgrade.Upgrade, journal: Journal) -> None:
        self.assertIs(candidate, self.candidate)
        self.assertEqual(self.provider.live, self.provider.before)
        self.assertEqual(list(self.provider.uploads), list(NAMES))
        self.provider.calls.append(("migrate", LEASE_MIGRATION))
        journal.emit("lease_schema_migration_requested", migration=LEASE_MIGRATION, sha256=candidate.migration_sha256)
        if not self.deferred_ack:
            self.apply_sql(MIGRATIONS / LEASE_MIGRATION)
        if self.uncertain:
            raise StageError("production_upgrade_migration_outcome_unverified")

    def perform(self, name: str, expected: str | None) -> dict[str, Any] | None:
        journal = Journal(self.folder / f"{name}.jsonl", self.artifact.source, "42")
        return upgrade.upgrade_mail(
            self.api, self.candidate, journal, "42", expected, read_schema=self.read,
            migrate=self.migrate, read_retained=self.retained, probe_api=lambda: None,
        )

    def review(self, name: str = "inspect") -> str:
        self.assertIsNone(self.perform(name, None))
        return inspect_evidence(self.folder / f"{name}.jsonl", "42", self.artifact.source["source_sha"])

    def test_verified_bundle_uploads_before_migration_and_activates_only_on_0021(self) -> None:
        checksum = self.review()
        self.assertEqual(self.provider.calls, [])
        receipt = self.perform("apply", checksum)
        self.assertIsNotNone(receipt)
        self.assertEqual(self.provider.calls, [
            *(("upload", name) for name in NAMES),
            ("migrate", LEASE_MIGRATION),
            *(("deploy", name) for name in NAMES),
        ])
        self.assertEqual(self.read(upgrade.HISTORY)[-1], {"name": LEASE_MIGRATION})
        assert receipt is not None
        self.assertEqual(receipt["schema"], "amail-typescript-production/v1")
        self.assertEqual(set(receipt["workers"]), set(NAMES))
        journal = (self.folder / "apply.jsonl").read_text(encoding="utf-8")
        self.assertIn('"event": "lease_schema_verified"', journal)

    def test_wrong_predecessor_and_unknown_migration_history_produce_no_writes(self) -> None:
        self.review()
        with self.assertRaisesRegex(StageError, "predecessor_not_reviewed"):
            self.perform("stale", "f" * 64)
        self.db.execute("UPDATE d1_migrations SET name='unknown.sql' WHERE id=2")
        with self.assertRaisesRegex(StageError, "migration_history_unverified"):
            self.perform("history", None)
        self.assertEqual(self.provider.calls, [])

    def test_reviewed_0021_does_not_repeat_the_migration(self) -> None:
        self.apply_sql(MIGRATIONS / LEASE_MIGRATION)
        receipt = self.perform("apply", self.review())
        self.assertIsNotNone(receipt)
        self.assertNotIn(("migrate", LEASE_MIGRATION), self.provider.calls)

    def test_migration_with_missing_readback_stops_before_activation(self) -> None:
        checksum = self.review()
        self.deferred_ack = True
        with self.assertRaisesRegex(StageError, "graph_or_schema_changed"):
            self.perform("apply", checksum)
        self.assertEqual(self.provider.live, self.provider.before)
        self.assertEqual([action for action, _ in self.provider.calls].count("migrate"), 1)

    def test_ambiguous_migration_is_not_replayed_from_old_inspection(self) -> None:
        checksum = self.review()
        self.uncertain = True
        with self.assertRaisesRegex(StageError, "migration_outcome_unverified"):
            self.perform("uncertain", checksum)
        self.assertEqual(self.provider.live, self.provider.before)
        observed = self.read(upgrade.HISTORY)
        self.assertEqual(observed[-1], {"name": LEASE_MIGRATION})
        prior = self.provider.calls.copy()
        with self.assertRaisesRegex(StageError, "predecessor_not_reviewed"):
            self.perform("replay", checksum)
        self.assertEqual(self.provider.calls, prior)

    def test_prepared_schema_does_not_authorize_another_topology_change(self) -> None:
        checksum = self.review()

        def move(candidate: upgrade.Upgrade, journal: Journal) -> None:
            self.apply_sql(MIGRATIONS / LEASE_MIGRATION)
            self.drift = True

        journal = Journal(self.folder / "apply.jsonl", self.artifact.source, "42")
        with self.assertRaisesRegex(StageError, "graph_or_schema_changed"):
            upgrade.upgrade_mail(self.api, self.candidate, journal, "42", checksum,
                                 read_schema=self.read, migrate=move, read_retained=self.retained)
        self.assertEqual(self.provider.live, self.provider.before)

    def test_checked_plan_closes_over_exact_worker_config_lineage_and_migration_bytes(self) -> None:
        dist, bundle = self.folder / "dist", self.folder / "bundle"
        dist.mkdir()
        for role in ROLES:
            (dist / f"{role}.mjs").write_text(f"export default {{}}; // {role}\n", encoding="utf-8")
        producer = {"run_id": "42", "run_attempt": "1", "source_sha": "a" * 40, "kind": "hosted"}
        with patch("infra.rewrite.worker_artifact.provenance", return_value=producer):
            create(bundle, dist)
        manifest = (bundle / "manifest.json").read_bytes()
        manifest_digest = hashlib.sha256(manifest).hexdigest()
        workers, migrations = production_plan.deployment_plan(
            bundle, json.loads(manifest)["files"], mail_tail=(LEASE_MIGRATION,),
        )
        plan = {
            "schema": "amail-typescript-production-plan/v1", "realm": "production", "writes": False,
            "requires_fresh_production_observation": True, "mail_activation_order": list(NAMES),
            "candidate": producer | {"artifact_id": "13", "manifest_sha256": manifest_digest},
            "workers": workers, "migration_history": migrations,
            "staging": {"artifacts": {"amail-workers-typescript": "13"}},
        }
        file = self.folder / "plan.json"

        def write_plan() -> str:
            raw = json.dumps(plan, sort_keys=True).encode()
            file.write_bytes(raw)
            return hashlib.sha256(raw).hexdigest()

        reviewed = write_plan()
        with self.assertRaisesRegex(StageError, "plan_digest_unverified"):
            upgrade.checked_upgrade(bundle, file, "f" * 64)
        with patch.object(upgrade, "verify_lineage") as lineage:
            candidate = upgrade.checked_upgrade(bundle, file, reviewed)
            lineage.assert_called_once_with(producer["source_sha"])
            self.assertEqual(candidate.artifact_id, "13")
            self.assertEqual(candidate.artifact.modules["api"], (dist / "api.mjs").read_bytes())

            journal = Journal(self.folder / "argv.jsonl", candidate.artifact.source, "42")
            ok = subprocess.CompletedProcess(args=[], returncode=0)
            with patch.object(upgrade.subprocess, "run", return_value=ok) as command:
                with patch.dict(os.environ, {"CLOUDFLARE_ENV": "staging"}):
                    upgrade.apply_schema(candidate, journal)
                self.assertEqual(command.call_args.args[0], [
                    "pnpm", "exec", "wrangler", "d1", "migrations", "apply",
                    "MAIL_DB", "--remote", "--config", str(bundle / "api.json"),
                ])
                self.assertEqual(command.call_args.kwargs["cwd"], ROOT / "workers/ts")
                self.assertNotIn("CLOUDFLARE_ENV", command.call_args.kwargs["env"])

            plan["migration_history"][f"mail-migrations/{LEASE_MIGRATION}"] = "0" * 64
            with self.assertRaisesRegex(StageError, "plan_projection_changed"):
                upgrade.checked_upgrade(bundle, file, write_plan())
