"""Exercise the v0.5.1 no-migration promotion against real SQLite and scripted Worker versions."""

from __future__ import annotations

import base64
from contextlib import redirect_stdout
import io
from pathlib import Path
import sqlite3
import tempfile
from typing import Any, cast
import unittest
from unittest.mock import patch

from . import production_product_patch as product
from .cutover_journal import apply_evidence, inspect_evidence
from .production_cutover import Journal, SchemaReader
from .production_upgrade import Upgrade
from .staging import Cloudflare, Pin, Role, StageError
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
        for path in sorted(MIGRATIONS.glob("*.sql")):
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
