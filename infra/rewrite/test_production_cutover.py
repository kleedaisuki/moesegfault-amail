"""Exercise the cutover with a stateful Cloudflare response fixture and real role config."""

from __future__ import annotations

import base64
from contextlib import redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import tomllib
from typing import Any, cast
import unittest
from unittest.mock import patch

from . import production_cutover as cutover
from . import production_plan as reviewed
from .staging import HANDLERS, SECRETS, Cloudflare, Pin, Role, StageError
from .worker_artifact import ROOT
from check_staging_adapters import isolation, private_surfaces


def uuid(value: int) -> str:
    return f"00000000-0000-0000-0000-{value:012x}"


def fixture_artifact() -> cutover.Artifact:
    path = os.environ.get("AMAIL_REWRITE_REHEARSAL_BUNDLE")
    if path:
        return cutover.checked_artifact(Path(path))
    roles: dict[str, Role] = {}
    modules: dict[str, bytes] = {}
    for name in cutover.NAMES:
        plan = tomllib.loads((ROOT / f"workers/deployment/{name}.toml").read_text(encoding="utf-8"))
        roles[name] = Role(name, f"{name}.mjs", reviewed.root_configuration(plan), plan["compatibility_date"],
                           tuple(sorted(plan.get("compatibility_flags", []))))
        modules[name] = f"export default {{}}; // {name}\n".encode()
    return cutover.Artifact(roles, modules, {name: hashlib.sha256(app).hexdigest() for name, app in modules.items()},
                            reviewed.CANDIDATE_SOURCE)


class Provider:
    """A lost deployment acknowledgment may occur after the serving state changes."""

    def __init__(self, artifact: cutover.Artifact) -> None:
        self.artifact = artifact
        self.scripts = {name: role.config["name"] for name, role in artifact.roles.items()}
        self.before = {name: Pin(uuid(index), uuid(100 + index)) for index, name in enumerate(cutover.NAMES, 1)}
        self.live = self.before.copy()
        self.calls: list[tuple[str, str]] = []
        self.uploads: dict[str, tuple[str, dict[str, Any]]] = {}
        self.corrupt = ""
        self.lose_ack = ""
        self.change_graph = False
        self.queue = {"queue_name": "amail-trace-events", "queue_id": "a" * 32}

    def envelope(self, path: str) -> dict[str, Any]:
        assert path == "queues"
        return {"success": True, "result": [self.queue]}

    def serving(self, role: str) -> Pin:
        return self.live[role]

    def graph(self, api: Cloudflare, roles: dict[str, Role], catalog: list[dict[str, Any]]) -> dict[str, Any]:
        assert roles == self.artifact.roles and catalog == [self.queue]
        return {"policy": "held" if self.change_graph and self.uploads else "allowed", "schema": 20}

    def bindings(self, role: Role) -> list[dict[str, Any]]:
        config = role.config
        rows: dict[str, dict[str, Any]] = {key: {"type": "plain_text", "text": value}
                                         for key, value in config.get("vars", {}).items()}
        for field, kind, key in (("d1_databases", "d1", "database_id"),
                                 ("r2_buckets", "r2_bucket", "bucket_name"), ("services", "service", "service")):
            rows.update({item["binding"]: {"type": kind, key: item[key]} for item in config.get(field, [])})
        rows.update({item["name"]: {"type": "send_email", **{key: item[key] for key in (
            "destination_address", "allowed_sender_addresses", "allowed_destination_addresses",
        ) if key in item}} for item in config.get("send_email", [])})
        for item in config.get("queues", {}).get("producers", []):
            assert item["queue"] == self.queue["queue_name"]
            rows[item["binding"]] = {"type": "queue", "queue_id": self.queue["queue_id"]}
        if config.get("version_metadata"):
            rows[config["version_metadata"]["binding"]] = {"type": "version_metadata"}
        rows.update({secret: {"type": "secret_text"} for secret in SECRETS.get(role.name, set())})
        return [{"name": name, **row} for name, row in rows.items()]

    def version(self, name: str, version: str) -> dict[str, Any]:
        role = self.artifact.roles[name]
        previous = version == self.before[name].version_id
        assert previous or self.uploads[name][0] == version
        return {"id": version, "resources": {
            "script": {"handlers": list(HANDLERS[name]), "named_handlers": (
                [{"name": "R2Range", "handlers": []}] if previous else []
            )},
            "script_runtime": {"compatibility_date": role.compatibility_date, "limits": {"cpu_ms": 20}},
            "bindings": self.bindings(role),
        }}

    def version_metadata(self, role: str, version: str) -> dict[str, Any]:
        return {"id": version, "limits": {"cpu_ms": 20}}

    def uploaded_module(self, role: str, version: str) -> dict[str, Any]:
        if version == self.before[role].version_id:
            return {"id": version, "main_module": "index.js", "modules": [
                {"name": "index.js", "content_base64": "eA=="}, {"name": "legacy.wasm"},
            ]}
        identifier, body = self.uploads[role]
        assert version == identifier
        result = {"id": identifier, "main_module": body["main_module"], "modules": deepcopy(body["modules"])}
        if role == self.corrupt:
            result["modules"][0]["content_base64"] = "eA=="
        return result

    def upload(self, role: str, body: dict[str, Any]) -> str:
        assert self.live == self.before and role not in self.uploads
        assert base64.b64decode(body["modules"][0]["content_base64"]) == self.artifact.modules[role]
        assert body["limits"] == {"cpu_ms": 20}
        assert all(binding.get("version_id") == self.before[role].version_id
                   for binding in body["bindings"] if binding["type"] == "inherit")
        self.calls.append(("upload", role))
        identifier = uuid(200 + len(self.uploads))
        self.uploads[role] = identifier, deepcopy(body)
        return identifier

    def deploy(self, role: str, version: str, run: str) -> Pin:
        assert list(self.uploads) == list(cutover.NAMES) and self.uploads[role][0] == version and run == "42"
        self.calls.append(("deploy", role))
        self.live[role] = Pin(uuid(300 + len(self.calls)), version)
        if role == self.lose_ack:
            raise StageError("provider_write_outcome_unknown")
        return self.live[role]


class ProductionCutoverTest(unittest.TestCase):
    def setUp(self) -> None:
        root = ROOT / ".temp"
        root.mkdir(exist_ok=True)
        scratch = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)
        self.artifact = fixture_artifact()
        self.provider = Provider(self.artifact)
        self.api = cast(Cloudflare, self.provider)
        self.health_checks: list[str] = []
        self.log = self.enterContext(redirect_stdout(io.StringIO()))

    def perform(self, name: str, expected: str | None) -> dict[str, Any] | None:
        journal = cutover.Journal(self.folder / f"{name}.jsonl", self.artifact.source, "42")
        return cutover.cutover(self.api, self.artifact, journal, "42", expected, read_graph=self.provider.graph,
                               probe_api=lambda: self.health_checks.append("api"))

    def review(self) -> str:
        self.assertIsNone(self.perform("inspect", None))
        self.assertEqual(self.provider.calls, [])
        path = self.folder / "inspect.jsonl"
        return json.loads(path.read_text(encoding="utf-8").splitlines()[0])["checksum"]

    def test_inspect_stages_all_uploads_before_activation_and_emits_exact_receipt(self) -> None:
        checksum = self.review()
        receipt = self.perform("apply", checksum)
        assert receipt is not None
        self.assertEqual(self.provider.calls, [(action, role) for action in ("upload", "deploy") for role in cutover.NAMES])
        self.assertEqual(set(receipt["workers"]), set(cutover.NAMES))
        for role, row in receipt["workers"].items():
            self.assertEqual(row["version_id"], self.provider.live[role].version_id)
            self.assertEqual(row["module_sha256"], self.artifact.sums[role])
        self.assertEqual(self.health_checks, ["api"])

    def test_wrong_predecessor_or_corrupted_upload_never_activates(self) -> None:
        checksum = self.review()
        with self.assertRaisesRegex(StageError, "not_reviewed"):
            self.perform("different", "f" * 64)
        self.assertFalse(self.provider.calls)
        self.provider.corrupt = "maintenance"
        with self.assertRaisesRegex(StageError, "not_tested_bytes"):
            self.perform("corrupt", checksum)
        self.assertEqual(self.provider.live, self.provider.before)
        self.assertTrue(all(action == "upload" for action, _ in self.provider.calls))

    def test_graph_drift_after_upload_stops_all_activation(self) -> None:
        checksum = self.review()
        self.provider.change_graph = True
        with self.assertRaisesRegex(StageError, "changed_before_activation"):
            self.perform("drift", checksum)
        self.assertEqual(self.provider.live, self.provider.before)

    def test_lost_ack_preserves_intent_and_does_not_replay_activation(self) -> None:
        checksum = self.review()
        self.provider.lose_ack = "events"
        with self.assertRaisesRegex(StageError, "outcome_unknown"):
            self.perform("uncertain", checksum)
        last = json.loads((self.folder / "uncertain.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((last["event"], last["role"]), ("deployment_requested", "events"))
        previous_calls = self.provider.calls.copy()
        with self.assertRaisesRegex(StageError, "not_reviewed"):
            self.perform("no-replay", checksum)
        self.assertEqual(self.provider.calls, previous_calls)

    def test_local_execution_cannot_obtain_a_production_context(self) -> None:
        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(StageError, "dispatch_unverified"):
            cutover.production_context(apply=True)

    def test_sink_capture_accepts_omitted_issues_but_not_issues_or_export_enabled(self) -> None:
        view: dict[str, Any] = {
            "logpush": False, "tail_consumers": [], "observability": {
                "enabled": True, "head_sampling_rate": 1.0, "redact_query_string": True,
                "logs": {"enabled": True, "persist": True, "invocation_logs": False},
                "traces": {"enabled": False},
            },
        }
        self.assertTrue(cutover.sink_view_matches(view))
        view["observability"]["issues"] = {"enabled": False}
        self.assertTrue(cutover.sink_view_matches(view))
        view["streaming_tail_consumers"] = [{}]
        self.assertFalse(cutover.sink_view_matches(view))
        del view["streaming_tail_consumers"]
        for invalid in (None, {}, {"enabled": True}):
            view["observability"]["issues"] = invalid
            self.assertFalse(cutover.sink_view_matches(view))

    def test_production_custom_domain_rejects_overlapping_routes(self) -> None:
        account = "a" * 32
        route = {"id": "c" * 32, "pattern": "https://*.moesegfault.dev/*", "script": None}
        with (patch.object(isolation, "worker_domains", return_value=[]),
              patch.object(isolation, "inventory", return_value=[{"id": "b" * 32, "account": {"id": account}}]),
              patch.object(isolation, "envelope", return_value={"result": [route]})):
            with self.assertRaisesRegex(ValueError, "public_domain_shadowed"):
                private_surfaces(account, "fixture", {"amail-inbound"},
                                 custom_only=("amail-mail", "mail.moesegfault.dev"))


if __name__ == "__main__":
    unittest.main()
