"""Exercise the staged-byte driver with provider-shaped local responses only."""

from __future__ import annotations

import base64
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest
from unittest.mock import patch

from infra.rewrite import staging
from infra.rewrite.worker_artifact import DEPLOYMENT, ROOT, render

ROLE = "identity-test-inbox"
OLD = staging.Pin("11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222")
NEXT = staging.Pin("33333333-3333-3333-3333-333333333333", "44444444-4444-4444-4444-444444444444")
MODULE = b"export default {email() {}};\n"


class Provider:
    token = "synthetic"
    active: staging.Pin
    upload_body: dict[str, Any]
    stale_predecessor: bool
    corrupted_upload: bool
    ambiguous: bool

    def __init__(self) -> None:
        self.active = OLD
        self.upload_body = {}
        self.uploads: list[str] = []
        self.deployments: list[str] = []
        self.reads = 0
        self.stale_predecessor = self.corrupted_upload = self.ambiguous = False

    def serving(self, role: str) -> staging.Pin:
        assert role == ROLE
        self.reads += 1
        if self.stale_predecessor and self.reads == 2:
            return NEXT
        return self.active

    def version(self, role: str, version: str) -> dict[str, Any]:
        assert role == ROLE
        return {"id": version, "resources": {"bindings": [
            {"name": "PRIVATE_INBOX", "type": "r2_bucket", "bucket_name": "amail-identity-test-inbox-staging"},
            {"name": "TEST_RECIPIENTS", "type": "plain_text",
             "text": "amail-e2e@moesegfault.dev,amail-e2e-isolation@moesegfault.dev"},
        ], "script": {"handlers": ["email"]}, "script_runtime": {"compatibility_date": "2026-09-28"}}}

    def script(self, role: str, path: str) -> dict[str, Any]:
        assert role == ROLE
        return {
            "schedules": {"schedules": []},
            "subdomain": {"enabled": False, "previews_enabled": False},
            "script-settings": {"observability": {"enabled": False}},
        }[path]

    def version_metadata(self, role: str, version: str) -> dict[str, Any]:
        assert role == ROLE
        return {"id": version, "limits": {"cpu_ms": 50}}

    def upload(self, role: str, body: dict[str, Any]) -> str:
        self.uploads.append(role)
        self.upload_body = body
        return NEXT.version_id

    def uploaded_module(self, role: str, version: str) -> dict[str, Any]:
        assert role == ROLE and version == NEXT.version_id
        # A response carrying different bytes cannot become active.
        module = self.upload_body["modules"][0].copy()
        if self.corrupted_upload:
            module["content_base64"] = "eA=="
        return {"id": version, "main_module": self.upload_body["main_module"], "modules": [module]}

    def deploy(self, role: str, version: str, run: str) -> staging.Pin:
        self.deployments.append(role)
        assert version == NEXT.version_id and run == "123"
        # A timeout may be observed after the provider applied the deployment.
        self.active = NEXT
        if self.ambiguous:
            raise staging.StageError("provider_write_outcome_unknown")
        return NEXT


class StagingTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(dir=ROOT / ".temp")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name) / "workers"
        self.folder.mkdir()
        (self.folder / f"{ROLE}.json").write_bytes(render(DEPLOYMENT / f"{ROLE}.toml", ROLE))
        (self.folder / f"{ROLE}.mjs").write_bytes(MODULE)
        manifest = json.dumps({"files": {f"{ROLE}.mjs": hashlib.sha256(MODULE).hexdigest()}}).encode()
        (self.folder / "manifest.json").write_bytes(manifest)
        self.source = {"source_sha": "a" * 40, "kind": "hosted", "run_id": "123", "run_attempt": "1",
                       "manifest_sha256": hashlib.sha256(manifest).hexdigest()}
        self.provider = Provider()

    def run_candidate(self, *, apply: bool = True) -> None:
        with patch.object(staging, "OUTPUT", self.folder), patch.object(staging, "check_surfaces", return_value=()), \
             redirect_stdout(io.StringIO()):
            staging.replace(self.provider, self.source, ROLE, apply=apply)

    def milestones(self) -> list[str]:
        journal, = self.folder.parent.glob("staging-*.jsonl")
        return [json.loads(line)["event"] for line in journal.read_text(encoding="utf-8").splitlines()]

    def test_inspection_records_live_predecessor_and_never_writes(self) -> None:
        self.run_candidate(apply=False)
        self.assertEqual(self.provider.uploads, [])
        self.assertEqual(self.provider.deployments, [])
        self.assertEqual(self.milestones()[-2:], ["predecessor", "inspection_complete"])

    def test_applies_only_checked_bytes_and_inherits_exact_predecessor(self) -> None:
        self.run_candidate()
        self.assertEqual(self.provider.uploads, [ROLE])
        self.assertEqual(self.provider.deployments, [ROLE])
        self.assertEqual(self.milestones()[-1], "deployment_verified")
        body = self.provider.upload_body
        self.assertEqual(base64.b64decode(body["modules"][0]["content_base64"]), MODULE)
        self.assertEqual(body["main_module"], f"{ROLE}.mjs")
        self.assertEqual(body["limits"], {"cpu_ms": 50})
        self.assertEqual(body["bindings"], [
            {"name": name, "type": "inherit", "version_id": OLD.version_id}
            for name in ("PRIVATE_INBOX", "TEST_RECIPIENTS")
        ])
        self.assertFalse({"triggers", "queues", "observability", "migrations"} & body.keys())

    def test_changed_live_predecessor_prevents_first_write(self) -> None:
        self.provider.stale_predecessor = True
        with self.assertRaisesRegex(staging.StageError, "staging_predecessor_changed"):
            self.run_candidate()
        self.assertEqual(self.provider.uploads, [])
        self.assertEqual(self.provider.deployments, [])

    def test_differing_remote_bytes_are_never_activated(self) -> None:
        self.provider.corrupted_upload = True
        with self.assertRaisesRegex(staging.StageError, "uploaded_module_not_tested_bytes"):
            self.run_candidate()
        self.assertEqual(self.provider.uploads, [ROLE])
        self.assertEqual(self.provider.deployments, [])

    def test_acceptance_requires_the_same_run_and_serving_version(self) -> None:
        self.run_candidate()
        journal, = self.folder.parent.glob("staging-*.jsonl")
        with redirect_stdout(io.StringIO()):
            staging.check_receipt(self.provider, self.source, ROLE, journal)
        with self.assertRaisesRegex(staging.StageError, "staging_receipt_unverified"):
            staging.check_receipt(self.provider, self.source | {"run_id": "124"}, ROLE, journal)
        self.provider.active = OLD
        with self.assertRaisesRegex(staging.StageError, "staging_journey_serving_version_changed"):
            staging.check_receipt(self.provider, self.source, ROLE, journal)

    def test_ambiguous_deployment_is_neither_retried_nor_rolled_back(self) -> None:
        self.provider.ambiguous = True
        with self.assertRaisesRegex(staging.StageError, "provider_write_outcome_unknown"):
            self.run_candidate()
        self.assertEqual(self.provider.deployments, [ROLE])
        self.assertEqual(self.provider.active, NEXT)
        self.assertEqual(self.milestones()[-1], "deployment_requested")

    def test_mail_scope_does_not_activate_independent_workers(self) -> None:
        self.assertNotIn("role-monitor", staging.SCOPES["mail"])
        self.assertNotIn(ROLE, staging.SCOPES["mail"])
        self.assertEqual(staging.SCOPES["mail"][-1], "maintenance")


if __name__ == "__main__":
    unittest.main()
