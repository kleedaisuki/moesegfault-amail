"""Exercise the v0.5.1 no-migration promotion against real SQLite and scripted Worker versions."""

from __future__ import annotations

import base64
from contextlib import redirect_stdout
from dataclasses import asdict
import io
import json
from pathlib import Path
import sqlite3
import tempfile
from typing import Any, cast
import unittest
from unittest.mock import patch

from . import production_product_patch as product, staging_v051, upgrade_evidence as evidence
from .cutover_journal import apply_evidence, inspect_evidence
from .production_cutover import Journal, SchemaReader
from .production_upgrade import Upgrade
from .staging import SCOPES, Cloudflare, Pin, Role, StageError
from .test_production_cutover import Provider, fixture_artifact, uuid
from .worker_artifact import ROOT
from mail_schema_contract import SchemaContract, verify_schema

MIGRATIONS = ROOT / "workers/deployment/mail-migrations"


class PatchProvider(Provider):
    drift: str = ""

    def version(self, name: str, version: str) -> dict[str, Any]:
        value = super().version(name, version)
        value["resources"]["script"]["named_handlers"] = []
        return value

    def uploaded_module(self, role: str, version: str) -> dict[str, Any]:
        if version != self.before[role].version_id or role in product.PATCH_ROLES or role == self.drift:
            return super().uploaded_module(role, version)
        module = f"{role}.mjs"
        return {"id": version, "main_module": module, "modules": [
            {"name": module, "content_type": "application/javascript+module",
             "content_base64": base64.b64encode(self.artifact.modules[role]).decode("ascii")},
        ]}

    def deploy(self, role: str, version: str, run: str) -> Pin:
        assert self.uploads.keys() == product.PATCH_ROLES and self.uploads[role][0] == version and run == "42"
        self.calls.append(("deploy", role))
        self.live[role] = Pin(uuid(300 + len(self.calls)), version)
        return self.live[role]


class ProductionProductPatchTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = ROOT / ".temp"
        scratch.mkdir(exist_ok=True)
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir=scratch)))
        self.enterContext(redirect_stdout(io.StringIO()))
        candidate = fixture_artifact()
        self.upgrade = Upgrade(candidate, MIGRATIONS.parent, "1" * 64, "13", "2" * 64)
        self.provider = PatchProvider(candidate)
        self.health: list[str] = []
        self.enterContext(patch.object(product, "expected_pins", return_value=self.provider.before))
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE d1_migrations(id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        self.db.execute("PRAGMA foreign_keys=ON")
        for path in sorted(MIGRATIONS.glob("*.sql"))[:21]:
            self.db.executescript(path.read_text(encoding="utf-8"))
            self.db.execute("INSERT INTO d1_migrations(name) VALUES(?)", (path.name,))

    def read(self, sql: str) -> list[dict[str, Any]]:
        return [dict(row) for row in self.db.execute(sql).fetchall()]

    def retained(
        self, api: Cloudflare, roles: dict[str, Role], catalog: list[dict[str, Any]],
        *, schema: SchemaContract, schema_reader: SchemaReader,
    ) -> dict[str, Any]:
        verify_schema(schema_reader, schema)
        return {"schema": list(schema.migrations), "policy": "unchanged"}

    def perform(self, name: str, expected: str | None) -> dict[str, Any] | None:
        journal = Journal(self.folder / f"{name}.jsonl", self.upgrade.artifact.source, "42")
        return product.promote(cast(Cloudflare, self.provider), self.upgrade, journal, "42", expected,
                               read_schema=self.read, read_retained=self.retained,
                               probe_api=lambda: self.health.append("api"))

    def inspect(self) -> str:
        self.assertIsNone(self.perform("inspect", None))
        self.assertEqual(self.provider.calls, [])
        return inspect_evidence(self.folder / "inspect.jsonl", "42", self.upgrade.artifact.source["source_sha"])

    def test_patch_reuses_three_live_roles_and_activates_parser_before_api(self) -> None:
        before = self.read("SELECT name FROM d1_migrations ORDER BY id")
        receipt = self.perform("apply", self.inspect())
        assert receipt is not None
        self.assertEqual(self.provider.calls, [("upload", "api"), ("upload", "maintenance"),
                                               ("deploy", "maintenance"), ("deploy", "api")])
        self.assertEqual(self.health, ["api"])
        self.assertEqual(apply_evidence(self.folder / "apply.jsonl", "42", activation_order=product.ORDER), "verified")
        self.assertEqual(self.read("SELECT name FROM d1_migrations ORDER BY id"), before)
        for role, pin in self.provider.before.items():
            if role not in product.PATCH_ROLES:
                self.assertEqual(self.provider.live[role], pin)
                self.assertEqual(receipt["workers"][role]["version_id"], pin.version_id)

    def test_missing_0021_or_drift_in_a_retained_role_stops_before_upload(self) -> None:
        checksum = self.inspect()
        self.provider.drift = "ingress"
        with self.assertRaisesRegex(StageError, "retained_module_mismatch"):
            self.perform("retained-drift", checksum)
        self.db.execute("DELETE FROM d1_migrations WHERE name='0021_lease_sessions.sql'")
        with self.assertRaisesRegex(ValueError, "schema_migration_provenance_unverified"):
            self.perform("missing-revision", checksum)
        self.assertEqual(self.provider.calls, [])


class RecoveredStageTest(unittest.TestCase):
    recovery = evidence.RecoveredStage("482", "a" * 40)

    def setUp(self) -> None:
        names = SCOPES["mail"]
        self.previous = {name: Pin(uuid(index + 1), uuid(index + 11)) for index, name in enumerate(names)}
        self.cron = {name: ["*/5 * * * *"] if name == "maintenance" else [] for name in names}
        self.enterContext(patch.object(staging_v051, "original_journal",
                                       return_value=staging_v051.Original(self.previous, self.cron)))
        before = {name: asdict(pin) for name, pin in self.previous.items()}
        self.current = before | {"api": {"version_id": staging_v051.API_VERSION, "deployment_id": uuid(21)},
                                 "maintenance": {"version_id": uuid(22), "deployment_id": uuid(23)}}
        self.facts: list[dict[str, Any]] = [
            {"event": "started", "scope": "mail"},
            {"event": "scope", "selected": list(names), "untouched": ["identity-test-inbox", "role-monitor"], "writes": True},
            {"event": "predecessor", "roles": before, "cron": self.cron},
            {"event": "lease_schema_verified", "migration": 21},
            *({"event": "version_reused", "role": name, "version_id": self.previous[name].version_id}
              for name in ("trace-sink", "events", "ingress")),
            {"event": "recovered_upload_verified", "role": "api", "version_id": staging_v051.API_VERSION},
            {"event": "upload_requested", "role": "maintenance"},
            {"event": "upload_returned", "role": "maintenance", "version_id": uuid(22)},
            {"event": "candidate_versions_verified", "versions": {name: pin["version_id"] for name, pin in self.current.items()}},
            {"event": "deployment_requested", "role": "maintenance", "version_id": uuid(22)},
            {"event": "deployment_returned", "role": "maintenance", **self.current["maintenance"]},
            {"event": "deployment_requested", "role": "api", "version_id": staging_v051.API_VERSION},
            {"event": "deployment_returned", "role": "api", **self.current["api"]},
            {"event": "deployment_verified", "roles": self.current},
        ]

    def pins(self, **context: str) -> dict[str, dict[str, str]]:
        producer = evidence.V051_PARTIAL
        common = {"kind": "hosted", "run_id": self.recovery.run, "run_attempt": "1", "source_sha": self.recovery.source,
                  "schema": "amail-ts-staging/v1", "realm": "staging", "manifest_sha256": staging_v051.ORIGINAL_MANIFEST,
                  "recovery_source_run": producer.run, "recovery_source_sha": producer.source} | context
        raw = "\n".join(json.dumps(common | facts) for facts in self.facts).encode()
        return evidence.recovered_pins(Path("original.jsonl"), raw, producer, self.recovery, staging_v051.ORIGINAL_MANIFEST)

    def test_exact_recovery_facts_and_windows_bracketing(self) -> None:
        self.assertEqual(self.pins(), self.current)
        steps = [{"name": name, "conclusion": "success"} for name in evidence.DEVICE_STEPS]
        evidence.verify_steps({"steps": steps}, evidence.DEVICE_STEPS)
        with self.assertRaisesRegex(ValueError, "surrounded"):
            evidence.verify_steps({"steps": steps[::-1]}, evidence.DEVICE_STEPS)

    def test_wrong_predecessor_upload_or_recovery_provenance_cannot_be_admitted(self) -> None:
        with self.assertRaisesRegex(ValueError, "different inputs"):
            self.pins(recovery_source_run="481")
        self.facts[7]["version_id"] = uuid(24)
        with self.assertRaisesRegex(ValueError, "predecessor, upload, and serving pins"):
            self.pins()

    def test_no_production_inspection_binding_to_another_recovery(self) -> None:
        producer = evidence.V051_PARTIAL.run
        row = {"id": 99, "head_branch": "main", "head_sha": "b" * 40, "run_attempt": 1,
               "event": "workflow_dispatch", "path": f".github/workflows/{product.WORKFLOW}",
               "head_repository": {"full_name": evidence.REPO},
               "display_title": f"{product.TITLE} inspect staging {producer} recovery {self.recovery.run}"}
        product.trusted_run(row, 99, "inspect", producer, "b" * 40, self.recovery.run)
        with self.assertRaisesRegex(ValueError, "untrusted production patch run"):
            product.trusted_run(row, 99, "inspect", producer, "b" * 40, "483")
