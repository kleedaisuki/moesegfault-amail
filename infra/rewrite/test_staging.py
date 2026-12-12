"""Exercise the staged-byte driver with provider-shaped local responses only."""

from __future__ import annotations

import base64
from contextlib import redirect_stdout
from dataclasses import asdict
import hashlib
import io
import json
import sqlite3
import subprocess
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
        self.active_matches = False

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
            "script-settings": {"observability": None, "logpush": False},
        }[path]

    def request(self, path: str) -> dict[str, Any]:
        assert path == "workers/workers/amail-identity-test-inbox-staging"
        return {"id": "isolated-inbox", "name": "amail-identity-test-inbox-staging", "logpush": False,
                "tail_consumers": [], "observability": {"enabled": False, "logs": {"enabled": False},
                                                         "traces": {"enabled": False}}}

    def version_metadata(self, role: str, version: str) -> dict[str, Any]:
        assert role == ROLE
        return {"id": version, "limits": {"cpu_ms": 50}}

    def upload(self, role: str, body: dict[str, Any]) -> str:
        self.uploads.append(role)
        self.upload_body = body
        return NEXT.version_id

    def uploaded_module(self, role: str, version: str) -> dict[str, Any]:
        assert role == ROLE
        if version == OLD.version_id:
            contents = MODULE if self.active_matches else b"export default {};"
            return {"id": version, "main_module": f"{ROLE}.mjs", "modules": [{
                "name": f"{ROLE}.mjs", "content_type": "application/javascript+module",
                "content_base64": base64.b64encode(contents).decode("ascii"),
            }]}
        assert version == NEXT.version_id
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


class StagingLeaseMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(dir=ROOT / ".temp")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name) / "workers"
        self.folder.mkdir()
        (self.folder / "api.json").write_bytes(render(DEPLOYMENT / "api.toml", "api"))
        self.chain = self.folder / "mail-migrations"
        self.chain.mkdir()
        self.sums: dict[str, str] = {}
        for file in sorted((DEPLOYMENT / "mail-migrations").glob("*.sql"))[:21]:
            data = file.read_bytes()
            (self.chain / file.name).write_bytes(data)
            self.sums[f"mail-migrations/{file.name}"] = hashlib.sha256(data).hexdigest()
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE d1_migrations(id INTEGER PRIMARY KEY, name TEXT UNIQUE)")
        for file in sorted(self.chain.glob("*.sql"))[:-1]:
            self.apply(file)
        auxiliary = (ROOT / "infra/deploy/staging-acceptance-migrations/0001_quota_escrow.sql").read_text(
            encoding="utf-8")
        self.db.executescript(auxiliary)
        self.db.executescript(auxiliary.replace("staging_acceptance_", "staging_d1_probe_"))
        self.context = patch.object(staging, "OUTPUT", self.folder)
        self.context.start()
        self.addCleanup(self.context.stop)
        self.client = patch.object(staging, "DatabaseClient", return_value=self)
        self.database = self.client.start()
        self.addCleanup(self.client.stop)
        self.api = staging.Cloudflare("synthetic")
        self.events: list[tuple[str, dict[str, Any]]] = []

    def apply(self, file: Path) -> None:
        self.db.executescript(file.read_text(encoding="utf-8"))
        self.db.execute("INSERT INTO d1_migrations(name) VALUES (?)", (file.name,))

    def query(self, sql: str) -> dict[str, list[dict[str, Any]]]:
        return {"results": [dict(row) for row in self.db.execute(sql)]}

    def emit(self, event: str, **facts: Any) -> None:
        self.events.append((event, facts))

    def test_exact_schema_prefix_requires_explicit_migration_and_checks_readback(self) -> None:
        tail = self.chain / staging.LEASE_MIGRATION
        calls: list[list[str]] = []

        def migrate(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
            calls.append(command)
            assert options["cwd"] == ROOT / "workers/ts"
            self.apply(tail)
            return subprocess.CompletedProcess(command, 0)

        with (patch.object(staging.subprocess, "run", side_effect=migrate),
              self.assertRaisesRegex(staging.StageError, "migration_confirmation_required")):
            staging.prepare_lease_schema(self.api, self, self.sums, apply=True, migrate=False)
        self.assertEqual(calls, [])
        with patch.object(staging.subprocess, "run", side_effect=migrate):
            staging.prepare_lease_schema(self.api, self, self.sums, apply=True, migrate=True)
            staging.prepare_lease_schema(self.api, self, self.sums, apply=True, migrate=True)
        self.assertEqual(calls, [["pnpm", "exec", "wrangler", "d1", "migrations", "apply",
                                  "MAIL_DB", "--remote", "--env", "staging",
                                  "--config", str(self.folder / "api.json")]])
        self.database.assert_called_with(staging.ACCOUNT, "synthetic", "staging")
        self.assertEqual([event for event, _ in self.events], [
            "lease_schema_migration_requested", "lease_schema_migration_returned",
            "lease_schema_verified", "lease_schema_verified",
        ])
        self.assertTrue(staging.lease_schema_state(self.api, self.sums, require_applied=True))

    def test_staged_contact_migration_is_observed_without_replay(self) -> None:
        self.apply(self.chain / staging.LEASE_MIGRATION)
        tail = self.chain / staging.CONTACT_MIGRATION
        tail.write_bytes((DEPLOYMENT / "mail-migrations" / tail.name).read_bytes())
        self.sums[f"mail-migrations/{tail.name}"] = hashlib.sha256(tail.read_bytes()).hexdigest()
        with self.assertRaisesRegex(staging.StageError, "provenance_unverified"):
            staging.prepare_lease_schema(self.api, self, self.sums, apply=True, migrate=True)
        self.apply(tail)
        staging.prepare_lease_schema(self.api, self, self.sums, apply=True, migrate=False)
        self.assertEqual(self.events, [("lease_schema_verified", {"migration": 22})])

    def test_manifest_history_and_ambiguous_migration_cannot_authorize_rollout(self) -> None:
        tail = self.chain / staging.LEASE_MIGRATION
        changed = dict(self.sums, **{f"mail-migrations/{tail.name}": "0"*64})
        with self.assertRaisesRegex(staging.StageError, "artifact_unverified"):
            staging.lease_schema_state(self.api, changed)
        with (patch.object(staging.subprocess, "run", side_effect=subprocess.TimeoutExpired("wrangler", 1)),
              self.assertRaisesRegex(staging.StageError, "submit_unverified")):
            staging.prepare_lease_schema(self.api, self, self.sums, apply=True, migrate=True)
        self.assertEqual([event for event, _ in self.events], ["lease_schema_migration_requested"])
        self.assertFalse(staging.lease_schema_state(self.api, self.sums))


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

    def test_already_serving_checked_bytes_do_not_require_new_versions(self) -> None:
        self.provider.active_matches = True
        self.run_candidate()
        self.assertEqual(self.provider.uploads, [])
        self.assertEqual(self.provider.deployments, [])
        self.assertEqual(self.milestones()[-2:], ["version_reused", "deployment_verified"])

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

    def test_deployment_post_accepts_the_acknowledged_id_without_get_fields(self) -> None:
        with patch.object(staging.Cloudflare, "script", return_value={"id": NEXT.deployment_id}) as request:
            self.assertEqual(staging.Cloudflare("synthetic").deploy(ROLE, NEXT.version_id, "123"), NEXT)
        self.assertEqual(request.call_count, 1)
        self.assertEqual(request.call_args.args[:2], (ROLE, "deployments"))
        self.assertEqual(request.call_args.args[2]["versions"], [{"version_id": NEXT.version_id, "percentage": 100}])


def identifier(index: int) -> str:
    return f"00000000-0000-0000-0000-{index:012d}"


class WitnessCoordinateTests(unittest.TestCase):
    def test_current_alias_and_exact_run_select_the_same_handoff(self) -> None:
        base = "WITNESS_AMAIL_TYPESCRIPT_INBOUND"
        run = staging.WITNESS_PRODUCER["run_id"]
        current = staging.witness_coordinates(base)
        self.assertEqual(current, staging.witness_coordinates(f"{base}_{run}"))
        self.assertEqual((current["run"], current["source"]),
                         (run, staging.WITNESS_PRODUCER["source_sha"]))
        previous = staging.witness_coordinates(f"WITNESS_AMAIL_TYPESCRIPT_RUST_{run}")
        self.assertEqual(previous, current | {"windows_sha256": staging.RUST_WINDOWS_SHA256})
        with self.assertRaisesRegex(staging.StageError, "current_artifact"):
            staging.witness_coordinates(f"{base}_1")


class RecoveryProvider:
    token = "synthetic"

    def __init__(self, recovery: staging.Recovery) -> None:
        self.recovery = recovery
        self.current = recovery.previous.copy()
        self.trace = staging.Pin(identifier(99), recovery.candidates["trace-sink"])
        self.current["trace-sink"] = self.trace
        self.posts: list[str] = []
        self.upload_reads: list[str] = []
        self.bad_candidate = ""

    def serving(self, role: str) -> staging.Pin:
        return self.current[role]

    def envelope(self, path: str) -> dict[str, Any]:
        assert path == "queues"
        return {"success": True, "result": []}

    def version(self, role: str, version: str) -> dict[str, Any]:
        assert version in (self.recovery.previous[role].version_id, self.recovery.candidates[role])
        return {"id": version}

    def version_metadata(self, role: str, version: str) -> dict[str, Any]:
        return self.version(role, version)

    def uploaded_module(self, role: str, version: str) -> dict[str, Any]:
        self.upload_reads.append(role)
        assert version == self.recovery.candidates[role]
        name = f"{role}.mjs"
        return {"id": version, "main_module": name, "modules": [{"name": name,
                "content_base64": base64.b64encode(b"wrong" if role == self.bad_candidate else MODULE).decode(),
                "content_type": "application/javascript+module"}]}

    def upload(self, role: str, body: dict[str, Any]) -> str:
        raise AssertionError(f"recovery must not resubmit {role}")

    def deploy(self, role: str, version: str, run: str) -> staging.Pin:
        self.posts.append(role)
        assert role != "trace-sink" and version == self.recovery.candidates[role] and run == "124"
        self.current[role] = staging.Pin(identifier(99 + len(self.posts)), version)
        return self.current[role]


class RecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(dir=ROOT / ".temp")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name) / "workers"
        self.folder.mkdir()
        self.names = staging.SCOPES["mail"]
        self.recovery = staging.Recovery(
            {name: staging.Pin(identifier(10 + index), identifier(20 + index))
             for index, name in enumerate(self.names)},
            {name: identifier(30 + index) for index, name in enumerate(self.names)},
            {name: ["*/5 * * * *"] if name == "maintenance" else [] for name in self.names},
        )
        for name in self.names:
            (self.folder / f"{name}.json").write_bytes(render(DEPLOYMENT / f"{name}.toml", name))
            (self.folder / f"{name}.mjs").write_bytes(MODULE)
        manifest = json.dumps({"files": {f"{name}.mjs": hashlib.sha256(MODULE).hexdigest()
                                         for name in self.names}}).encode()
        (self.folder / "manifest.json").write_bytes(manifest)
        self.source = {"source_sha": "b" * 40, "kind": "hosted", "run_id": "124", "run_attempt": "1",
                       "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
                       "recovery_source_run": staging.RECOVERY_PRODUCER["run_id"],
                       "recovery_source_sha": staging.RECOVERY_PRODUCER["source_sha"]}
        self.provider = RecoveryProvider(self.recovery)

    def topology(self, api: RecoveryProvider, role: staging.Role) -> dict[str, Any]:
        assert api is self.provider
        return {"schedules": {"schedules": [{"cron": cron} for cron in self.recovery.cron[role.name]]}}

    def resume(self) -> None:
        with patch.object(staging, "OUTPUT", self.folder), \
             patch.object(staging, "check_surfaces", return_value=()), \
             patch.object(staging, "check_version", return_value=({}, {})), \
             patch.object(staging, "script_topology", side_effect=self.topology), \
             patch.object(staging, "queue_topology", return_value={}), \
             patch.object(staging, "health"), redirect_stdout(io.StringIO()):
            staging.resume_mail(self.provider, self.source, self.recovery)

    def test_resume_reads_all_candidate_bytes_and_switches_only_the_remaining_roles(self) -> None:
        self.resume()
        self.assertEqual(self.provider.upload_reads, list(self.names))
        self.assertEqual(self.provider.posts, list(self.names[1:]))
        self.assertEqual(self.provider.current["trace-sink"], self.provider.trace)
        path = self.folder.parent / "staging-mail-resume-124.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["role"] for row in rows if row["event"] == "serving_observed"], list(self.names))
        self.assertEqual(rows[-1]["event"], "deployment_verified")
        self.assertEqual(rows[-1]["roles"], {name: asdict(pin) for name, pin in self.provider.current.items()})
        self.assertEqual(rows[-1]["recovery_source_run"], staging.RECOVERY_PRODUCER["run_id"])

    def test_resume_never_replays_the_unproven_trace_deployment(self) -> None:
        self.provider.current["trace-sink"] = self.recovery.previous["trace-sink"]
        with self.assertRaisesRegex(staging.StageError, "staging_recovery_trace_activation_unproven"):
            self.resume()
        self.assertFalse(self.provider.posts or self.provider.upload_reads)
        self.assertIn('"event": "serving_observed"',
                      (self.folder.parent / "staging-mail-resume-124.jsonl").read_text(encoding="utf-8"))

    def test_resume_stops_before_post_when_live_predecessor_or_uploaded_bytes_changed(self) -> None:
        self.provider.current["api"] = self.provider.trace
        with self.assertRaisesRegex(staging.StageError, "staging_recovery_predecessor_changed"):
            self.resume()
        self.assertFalse(self.provider.posts)
        (self.folder.parent / "staging-mail-resume-124.jsonl").unlink()
        self.provider.current["api"] = self.recovery.previous["api"]
        self.provider.bad_candidate = "maintenance"
        with self.assertRaisesRegex(staging.StageError, "uploaded_module_not_tested_bytes"):
            self.resume()
        self.assertFalse(self.provider.posts)


if __name__ == "__main__":
    unittest.main()
