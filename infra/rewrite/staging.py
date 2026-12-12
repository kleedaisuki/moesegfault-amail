"""Switch existing staging Workers to checked TypeScript bytes without reconciling triggers."""

from __future__ import annotations

import argparse
import base64
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, BinaryIO, TypeVar
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

if __package__:
    from .worker_artifact import MAX_BYTES, OUTPUT, ROOT, provenance, safe_read, verify
else:
    from worker_artifact import MAX_BYTES, OUTPUT, ROOT, provenance, safe_read, verify

sys.path.insert(0, str(ROOT / "infra" / "deploy"))
sys.path.insert(0, str(ROOT / "legacy" / "crates" / "mail-worker"))
sys.path.insert(0, str(ROOT / "infra" / "operator"))
from check_mail_maintenance import schedules_match
from check_observability import capture_disabled, effective_api_settings, safe_settings
from check_staging_adapters import private_surfaces
from check_trace_sink_isolation import worker_domains
from direct_contact_health import DATABASES, DatabaseClient, HealthError
from mail_schema_contract import MIGRATIONS, expected_schema, verify_schema
from ensure_trace_queues import exact_queue, inventory_rows, normalize_queue_bindings, normalize_worker_consumers, validate_detail
from pin_staging_mail import UUID, serving_deployment

REPOSITORY = "kleedaisuki/moesegfault-amail"
ACCOUNT = "07109e406d4e1ab7a0997dd399db6fd5"
ZONE = "6edff81c6ed02f412e70868076411a5e"
CONFIRM = "RUN_AMAIL_TYPESCRIPT_STAGING"
LEASE_CONFIRM = "RUN_AMAIL_TYPESCRIPT_STAGING_LEASES_0021"
LEASE_BRANCHES = {"refs/heads/main", "refs/heads/codex/mailbox-leases-v0.5.0"}
LEASE_MIGRATION = "0021_lease_sessions.sql"
CONTACT_MIGRATION = "0022_contact_health_advisory.sql"
RECOVERY_CONFIRM = "RESUME_AMAIL_TYPESCRIPT_MAIL_46444908316"
RECOVERY_PRODUCER = {
    "kind": "hosted",
    "run_id": "46444908316",
    "run_attempt": "1",
    "source_sha": "fe0c37dacab9d4b6a9dfa84ef446b67f4d6c14cc",
}
RECOVERY_MANIFEST_SHA256 = "f9205025f7dea2f1086a68256cf8f975b96a3d7fbeeff5d78d742d5fca34d7b8"
RECOVERY_JOURNAL_SHA256 = "cea832a64bad19d4f493c8b0281b047d99f6e148419fc33115243a43b56ec0c5"
# Successful Worker/Windows producers and verified staging deployment. This
# read-only witness does not depend on a different native runner's availability.
WITNESS_PRODUCER = {
    "kind": "hosted", "run_id": "46515439009", "run_attempt": "1",
    "source_sha": "a5f114b5e09bedca210d9c6a26e63992c8e9192b",
}
WITNESS_MANIFEST_SHA256 = "f76c604b84fce04cde241c0272685162d5bfc2b0a28a76d2caf04058d38f7a0a"
WITNESS_RECEIPT_SHA256 = "4c0fb575d027ef9aa3e34642dec28e0635646047898e53720f1f4f99b63d8c62"
WITNESS_WINDOWS_SHA256 = "fdb194da1843fab493c92efd493112449f2a836f66afbe34dada5a2155943536"
WITNESS_NATIVE_VERSION = "0.4.1"
RUST_WINDOWS_SHA256 = "0f0f69da31fd7e6f5dcea3d4cab681793108a7eec59da3a3ece8dcc7b019b956"
WITNESS_LEGACY_MIME = True
WITNESS_LEGACY_REGEX = True
PERIPHERAL_CONFIRM = "RUN_AMAIL_TYPESCRIPT_PERIPHERALS_46447704811"
PERIPHERAL_PRODUCER = {
    "kind": "hosted", "run_id": "46447704811", "run_attempt": "1",
    "source_sha": "aed02245626fb6e266400497f87c49aeb1e887bf",
}
PERIPHERAL_MANIFEST_SHA256 = "7399c098f1381a9fc5ba87a6629403b80b94c6d65ace2f1420d4d548bf4f49f9"
PERIPHERAL_PREDECESSORS = {
    "identity-test-inbox": "021f734f-2ade-4e51-b6fc-ea40a042f5ff",
    "role-monitor": "a7d93892-9e09-4676-a57e-af6c4809b1fc",
}
LEGACY_BINDGEN_EXPORTS = {"ContainerStartupOptions", "MinifyConfig", "R2Range"}
DOMAIN = "mail-staging.moesegfault.dev"
SCOPES = {
    "mail": ("trace-sink", "events", "api", "ingress", "maintenance"),
    "role-monitor": ("role-monitor",),
    "identity-test-inbox": ("identity-test-inbox",),
}
SCRIPTS = {
    "api": "amail-mail-staging",
    "maintenance": "amail-mail-maintenance-staging",
    "ingress": "amail-inbound-staging",
    "events": "amail-events-staging",
    "trace-sink": "amail-trace-sink-staging",
    "role-monitor": "amail-role-monitor-staging",
    "identity-test-inbox": "amail-identity-test-inbox-staging",
}
HANDLERS = {
    "api": ("fetch",),
    "maintenance": ("scheduled",),
    "ingress": ("email",),
    "events": ("queue",),
    "trace-sink": ("queue",),
    "role-monitor": ("email", "scheduled"),
    "identity-test-inbox": ("email",),
}
SECRETS = {
    "api": {"BILLING_SERVICE_KEY", "CF_EMAIL_ROUTING_TOKEN", "INGRESS_SECRET", "OPENROUTER_API_KEY"},
    "maintenance": {"BILLING_SERVICE_KEY", "CF_EMAIL_ROUTING_TOKEN", "OPENROUTER_API_KEY"},
    "ingress": {"INGRESS_SECRET"},
    "role-monitor": {"CF_ACCOUNT_ID", "CF_EMAIL_ROUTING_TOKEN", "ROLE_FORWARD_DESTINATION"},
}
READ_LIMIT = (MAX_BYTES * 4 + 2) // 3 + 1_048_576


class StageError(ValueError):
    """A bounded structural failure code; never use API response prose."""


T = TypeVar("T")


def read_acknowledged_version(read: Callable[[], T]) -> T:
    """Wait for an acknowledged immutable version to become readable. Never replay a write."""
    for delay in (1, 2, 4, 8, 15, 30):
        try:
            return read()
        except StageError as error:
            if str(error) != "provider_read_http_404":
                raise
            time.sleep(delay)
    return read()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: BinaryIO, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


def read_json(
    url: str, *, token: str = "", body: dict[str, Any] | None = None, method: str | None = None
) -> Any:
    headers = {"Accept": "application/json", "User-Agent": "amail-staging-rewrite"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, separators=(",", ":"), allow_nan=False).encode()
    try:
        request = Request(url, data=data, headers=headers, method=method)
        with build_opener(NoRedirect()).open(request, timeout=90 if data else 30) as response:
            raw = response.read(READ_LIMIT + 1)
        if len(raw) > READ_LIMIT:
            raise StageError("provider_response_limit")
        return json.loads(raw)
    except HTTPError as error:
        operation = "write" if data is not None else "read"
        raise StageError(f"provider_{operation}_http_{error.code}") from error
    except (URLError, TimeoutError, OSError, HTTPException, UnicodeError, json.JSONDecodeError) as error:
        raise StageError("provider_write_outcome_unknown" if data is not None else "provider_read_unverified") from error


@dataclass(frozen=True)
class Cloudflare:
    token: str = field(repr=False)
    scripts: Mapping[str, str] = field(default_factory=lambda: SCRIPTS, repr=False)
    realm: str = "staging"

    def envelope(
        self, path: str, body: dict[str, Any] | None = None, *, method: str | None = None
    ) -> dict[str, Any]:
        envelope = read_json(f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/{path}",
                             token=self.token, body=body, method=method)
        if isinstance(envelope, dict) and envelope.get("success") is True:
            return envelope
        raise StageError("provider_write_unverified" if body is not None else "provider_read_unverified")

    def request(
        self, path: str, body: dict[str, Any] | None = None, *, method: str | None = None
    ) -> dict[str, Any]:
        result = self.envelope(path, body, method=method).get("result")
        if not isinstance(result, dict):
            raise StageError("provider_write_unverified" if body is not None else "provider_read_unverified")
        return result

    def script(self, role: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.request(f"workers/scripts/{self.scripts[role]}/{path}", body)

    def version(self, role: str, version: str) -> dict[str, Any]:
        return self.script(role, f"versions/{version}")

    def upload(self, role: str, body: dict[str, Any]) -> str:
        # The stable Script upload API can only inherit from the latest upload,
        # which need not be the live predecessor. This API accepts its exact ID.
        response = self.request(f"workers/workers/{self.scripts[role]}/versions?deploy=false", body)
        return uuid(response.get("id"))

    def uploaded_module(self, role: str, version: str) -> dict[str, Any]:
        return self.request(f"workers/workers/{self.scripts[role]}/versions/{version}?include=modules")

    def version_metadata(self, role: str, version: str) -> dict[str, Any]:
        return self.request(f"workers/workers/{self.scripts[role]}/versions/{version}")

    def deploy(self, role: str, version: str, run_id: str) -> "Pin":
        body = {"strategy": "percentage", "versions": [{"version_id": version, "percentage": 100}],
                "annotations": {"workers/message": f"amail TypeScript {self.realm} run {run_id}"}}
        # The POST acknowledgment can omit strategy/versions. Its ID identifies
        # the request; the serving GET must attest that ID and the requested pin.
        result = self.script(role, "deployments", body)
        return Pin(uuid(result.get("id")), version)

    def serving(self, role: str) -> "Pin":
        return pin(self.script(role, "deployments?per_page=1&page=1"))


def uuid(value: object) -> str:
    if not isinstance(value, str) or UUID.fullmatch(value) is None:
        raise StageError("invalid_provider_identity")
    return value


@dataclass(frozen=True)
class Pin:
    deployment_id: str
    version_id: str


def pin(value: dict[str, Any]) -> Pin:
    observed = serving_deployment(value)
    if observed is None:
        raise StageError("serving_single_version_unverified")
    return Pin(*observed)


@dataclass(frozen=True)
class Role:
    name: str
    bundle: str
    config: dict[str, Any]
    compatibility_date: str
    compatibility_flags: tuple[str, ...]


def role_config(role: str) -> Role:
    root = json.loads(safe_read(OUTPUT / f"{role}.json"))
    config = root if role == "identity-test-inbox" else root["env"]["staging"]
    if (config["name"] != SCRIPTS[role] or root["main"] != f"{role}.mjs" or root["no_bundle"] is not True
            or config.get("workers_dev") is not False or config.get("preview_urls", root.get("preview_urls")) is not False):
        raise StageError("staging_artifact_coordinates")
    return Role(role, root["main"], config, config.get("compatibility_date", root["compatibility_date"]),
                tuple(sorted(config.get("compatibility_flags", root.get("compatibility_flags", [])))))


def binding_rows(version: dict[str, Any], catalog: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    raw = normalize_queue_bindings(version, catalog)["resources"].get("bindings", [])
    if isinstance(raw, dict) and set(raw) == {"result"}:
        raw = raw["result"]
    if not isinstance(raw, list) or not all(isinstance(row, dict) and isinstance(row.get("name"), str) for row in raw):
        raise StageError("version_bindings_unverified")
    rows = {row["name"]: row for row in raw}
    if len(rows) != len(raw):
        raise StageError("version_bindings_unverified")
    return rows


def queue_id(catalog: list[dict[str, Any]], name: str, *, realm: str = "staging") -> str:
    row = exact_queue(catalog, name)
    if row is None or name.endswith("-staging") != (realm == "staging"):
        raise StageError(f"{realm}_queue_unverified")
    return row["queue_id"]


def check_bindings(role: Role, rows: dict[str, dict[str, Any]], catalog: list[dict[str, Any]],
                   *, realm: str = "staging") -> None:
    config = role.config
    expected = {key: {"type": "plain_text", "text": value} for key, value in config.get("vars", {}).items()}
    for item in config.get("d1_databases", []):
        expected[item["binding"]] = {"type": "d1", "database_id": item["database_id"]}
    for item in config.get("r2_buckets", []):
        expected[item["binding"]] = {"type": "r2_bucket", "bucket_name": item["bucket_name"]}
    for item in config.get("services", []):
        expected[item["binding"]] = {"type": "service", "service": item["service"], "entrypoint": None}
    for item in config.get("send_email", []):
        expected[item["name"]] = {"type": "send_email", **{key: item.get(key) for key in
            ("destination_address", "allowed_sender_addresses", "allowed_destination_addresses")}}
    if meta := config.get("version_metadata"):
        expected[meta["binding"]] = {"type": "version_metadata"}
    for item in config.get("queues", {}).get("producers", []):
        if role.name == "role-monitor" and item["binding"] not in rows:
            # This independently operated Worker may be detached. Preserve that
            # state rather than joining the Mail trace producer pair during rollout.
            continue
        expected[item["binding"]] = {"type": "queue", "queue_id": queue_id(catalog, item["queue"], realm=realm)}
    for secret in SECRETS.get(role.name, set()):
        expected[secret] = {"type": "secret_text"}
    if role.name == "role-monitor" and "ROLE_TEST_FAULT" in rows:
        expected["ROLE_TEST_FAULT"] = {"type": "secret_text"}
    if rows.keys() != expected.keys():
        raise StageError("version_bindings_unreviewed")
    for name, want in expected.items():
        actual = rows[name]
        aliases = {"database_id": actual.get("id"), "queue_id": actual.get("id")}
        if (any(actual.get(key, aliases.get(key)) != value for key, value in want.items())
                or want["type"] == "service" and actual.get("environment") not in (None, "production")):
            raise StageError("version_bindings_unreviewed")


def check_version(
    role: Role, version: dict[str, Any], version_id: str, catalog: list[dict[str, Any]],
    *, predecessor: bool = False, realm: str = "staging",
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    resources = version["resources"]
    script = resources["script"]
    runtime = resources["script_runtime"]
    handlers = script.get("handlers")
    named = script.get("named_handlers")
    event_handlers = {"fetch", "email", "scheduled", "queue", "tail", "trace", "test"}
    # workers-rs's wasm-bindgen adapter exported SDK data wrappers along with
    # the default Worker. These classes are not application event handlers.
    legacy_helpers = (predecessor and (realm == "production" or PERIPHERAL_PREDECESSORS.get(role.name) == version_id)
                      and isinstance(named, list) and all(
                          isinstance(row, dict) and isinstance(row.get("name"), str)
                          and row["name"] in LEGACY_BINDGEN_EXPORTS
                          and isinstance(row.get("handlers", []), list)
                          and all(isinstance(value, str) and value not in event_handlers
                                  for value in row.get("handlers", [])) for row in named))
    if (version.get("id") != version_id or not isinstance(handlers, list)
            or not all(isinstance(value, str) for value in handlers)
            or sorted(handlers) != sorted(HANDLERS[role.name]) or (named not in (None, []) and not legacy_helpers)):
        def surface(values: object) -> list[str] | None:
            if not isinstance(values, list):
                return None
            return [value if isinstance(value, str) and re.fullmatch(r"[\w$]{1,63}", value, re.ASCII)
                    else "other" for value in values[:16]]

        observed_named = [{"name": row["name"] if isinstance(row.get("name"), str)
                           and re.fullmatch(r"[a-zA-Z_$][\w$]{0,63}", row["name"], re.ASCII) else "other",
                           "handlers": surface(row.get("handlers"))} for row in named[:12]
                          if isinstance(row, dict)] if isinstance(named, list) else None
        raise StageError(f"version_handler_surface_unverified role={role.name} version={version_id} "
                         f"handlers={surface(handlers)} named_handlers={observed_named}")
    if (runtime.get("compatibility_date") != role.compatibility_date
            or sorted(runtime.get("compatibility_flags", [])) != list(role.compatibility_flags)
            or runtime.get("migration_tag")):
        raise StageError("version_runtime_unreviewed")
    bindings = binding_rows(version, catalog)
    check_bindings(role, bindings, catalog, realm=realm)
    return bindings, runtime


def upload_body(
    role: Role, previous: Pin, bindings: dict[str, dict[str, Any]], runtime: dict[str, Any],
    module: bytes, source: dict[str, str], *, realm: str = "staging",
) -> dict[str, Any]:
    inherited = [
        {"name": name, "type": "inherit", "version_id": previous.version_id}
        if fields["type"] != "version_metadata" else {"name": name, "type": "version_metadata"}
        for name, fields in sorted(bindings.items())
    ]
    return {
        "main_module": role.bundle,
        "modules": [{"name": role.bundle, "content_type": "application/javascript+module",
                     "content_base64": base64.b64encode(module).decode("ascii")}],
        "bindings": inherited,
        "compatibility_date": role.compatibility_date,
        "compatibility_flags": list(role.compatibility_flags),
        "annotations": {"workers/tag": f"rewrite-{source['source_sha']}",
                        "workers/message": f"amail TypeScript {realm} run {source['run_id']}"},
        **{key: runtime[key] for key in ("limits", "usage_model", "placement") if runtime.get(key) is not None},
    }


def runtime_metadata(api: Cloudflare, role: Role, version: str, runtime: dict[str, Any]) -> dict[str, Any]:
    # Read the actual endpoint we will write before staging any role. Preserve
    # optional placement/limits rather than silently replacing them by defaults.
    metadata = api.version_metadata(role.name, version)
    if metadata.get("id") != version or metadata.get("assets") is not None:
        raise StageError("version_metadata_unreviewed")
    keys = ("limits", "usage_model", "placement")
    if any(key in metadata and key in runtime and metadata[key] != runtime[key] for key in keys):
        raise StageError("version_runtime_readbacks_disagree")
    return {key: metadata.get(key, runtime.get(key)) for key in keys}


def module_matches(value: dict[str, Any], version: str, body: dict[str, Any]) -> bool:
    modules = value.get("modules")
    module = body["modules"][0]
    return (value.get("id") == version and value.get("main_module") == body["main_module"]
            and isinstance(modules, list) and len(modules) == 1 and isinstance(modules[0], dict)
            and modules[0].get("name") == module["name"]
            and modules[0].get("content_type") in ("application/javascript+module", "text/javascript+module")
            and modules[0].get("content_base64") == module["content_base64"])


def check_uploaded_module(value: dict[str, Any], version: str, body: dict[str, Any]) -> None:
    if not module_matches(value, version, body):
        raise StageError("uploaded_module_not_tested_bytes")


def capture_switches(settings: dict[str, Any]) -> dict[str, bool | None]:
    def flag(value: Any) -> bool | None:
        return value if isinstance(value, bool) else None

    obs = settings.get("observability")
    obs = obs if isinstance(obs, dict) else {}
    return {"enabled": flag(obs.get("enabled")), "logpush": flag(settings.get("logpush")),
            "tail_configured": bool(settings.get("tail_consumers")),
            "streaming_tail_configured": bool(settings.get("streaming_tail_consumers")),
            **{key: flag(section.get("enabled")) if isinstance(section := obs.get(key), dict) else None
               for key in ("logs", "traces", "issues")}}


def script_topology(api: Cloudflare, role: Role, *, check_capture: bool = True) -> dict[str, Any]:
    schedules = api.script(role.name, "schedules")
    desired = tuple(role.config.get("triggers", {}).get("crons", []))
    if not (schedules_match(schedules, desired) or role.name in ("maintenance", "role-monitor")
            and schedules_match(schedules)):
        raise StageError("staging_schedule_unreviewed")
    subdomain = api.script(role.name, "subdomain")
    if subdomain.get("enabled") is not False or subdomain.get("previews_enabled") is not False:
        raise StageError("staging_preview_unreviewed")
    settings = api.script(role.name, "script-settings")
    if not check_capture:
        return {"schedules": schedules, "subdomain": subdomain, "settings": settings}
    if role.name == "trace-sink":
        if not safe_settings(settings, sink=True):
            raise StageError("staging_trace_sink_settings_unreviewed")
    else:
        current = api.request(f"workers/workers/{SCRIPTS[role.name]}")
        if not effective_api_settings(current, SCRIPTS[role.name], settings):
            facts = {"role": role.name, "current": capture_switches(current), "legacy": capture_switches(settings)}
            raise StageError(f"staging_capture_settings_unreviewed {json.dumps(facts, sort_keys=True)}")
    return {"schedules": schedules, "subdomain": subdomain, "settings": settings}


def queue_topology(api: Cloudflare, roles: list[Role], catalog: list[dict[str, Any]]) -> dict[str, Any]:
    consumers = {item["queue"]: SCRIPTS[role.name] for role in roles
                 for item in role.config.get("queues", {}).get("consumers", [])}
    details = {}
    for role in roles:
        for item in role.config.get("queues", {}).get("consumers", []):
            name, dead = item["queue"], item["dead_letter_queue"]
            for queue in (name, dead):
                identity = queue_id(catalog, queue)
                result = normalize_worker_consumers({"result": api.request(f"queues/{identity}")})["result"]
                if role.name == "trace-sink":
                    try:
                        validate_detail(result, queue, identity, "-staging", "readback", "api-scheduled")
                    except ValueError as error:
                        raise StageError("staging_trace_queue_unreviewed") from error
                combined = result.get("consumers")
                if (result.get("queue_id") != identity or result.get("queue_name") != queue
                        or not isinstance(combined, list)
                        or result.get("consumers_total_count") != len(combined)):
                    raise StageError("staging_queue_topology_unverified")
                if queue == name:
                    if (len(combined) != 1 or not isinstance(combined[0], dict)
                            or combined[0].get("type") != "worker" or combined[0].get("script_name") != consumers[queue]
                            or combined[0].get("dead_letter_queue") != dead):
                        raise StageError("staging_consumer_unverified")
                elif combined:
                    raise StageError("staging_consumer_unverified")
                details[queue] = {key: result.get(key) for key in ("consumers", "producers", "settings")}
    return details


def check_surfaces(api: Cloudflare, scope: str, roles: list[Role]) -> tuple[tuple[str, str], ...]:
    private = {SCRIPTS[role.name] for role in roles if role.name != "api"}
    if private:
        private_surfaces(ACCOUNT, api.token, private)
    if scope == "mail":
        domains = [(row["id"], row.get("hostname")) for row in worker_domains(ACCOUNT, api.token)
                   if row["service"] == SCRIPTS["api"]]
        if not any(host == DOMAIN for _, host in domains) or any(
            host not in (DOMAIN, "tmpaddr-staging.moesegfault.dev") for _, host in domains
        ):
            raise StageError("staging_mail_domain_unverified")
        return tuple(sorted(domains))
    if scope == "identity-test-inbox":
        command = [sys.executable, str(ROOT / "legacy/workers/identity-test-inbox/ensure_route.py"), "--all-absent"]
    else:
        command = [sys.executable, str(ROOT / "legacy/workers/role-monitor/staging_route.py")]
    output = subprocess.run(command, cwd=ROOT, env=os.environ | {"CLOUDFLARE_ZONE_ID": ZONE, "CF_ZONE_ID": ZONE},
                            text=True, capture_output=True, check=False, timeout=90)
    if output.returncode != 0 or output.stdout.strip() != "absent":
        raise StageError("independent_staging_alias_not_closed")
    return ()


def health(role_names: tuple[str, ...]) -> None:
    if "api" not in role_names:
        return
    value = read_json(f"https://{DOMAIN}/health")
    if not isinstance(value, dict) or value.get("status") != "ok" or value.get("api_version") != "2":
        raise StageError("public_staging_health_unverified")


class Journal:
    def __init__(self, scope: str, source: dict[str, str], *, apply: bool, resume: bool = False) -> None:
        self.source = source
        mode = "resume" if resume else "apply" if apply else "inspect"
        self.path = OUTPUT.parent / f"staging-{scope}-{mode}-{source['run_id']}.jsonl"
        with self.path.open("x", encoding="utf-8") as output:
            output.write(self.line("started", scope=scope))

    def line(self, phase: str, **facts: Any) -> str:
        return json.dumps({"schema": "amail-ts-staging/v1", "realm": "staging",
                           "event": phase, **self.source, **facts}, sort_keys=True) + "\n"

    def emit(self, phase: str, **facts: Any) -> None:
        line = self.line(phase, **facts)
        with self.path.open("a", encoding="utf-8") as output:
            output.write(line)
            output.flush()
            os.fsync(output.fileno())
        print(line, end="", flush=True)


def reconcile_peripheral_capture(api: Cloudflare, role: Role, previous: Pin, journal: Journal) -> None:
    if role.name not in ("role-monitor", "identity-test-inbox"):
        raise StageError("staging_capture_reconciliation_scope_unreviewed")
    script = SCRIPTS[role.name]
    worker_path = f"workers/workers/{script}"
    settings_path = f"workers/scripts/{script}/script-settings"
    before = api.request(worker_path), api.request(settings_path)
    if effective_api_settings(before[0], script, before[1]):
        return
    source = role.config["observability"]
    desired = {"logs": {"enabled": False, "invocation_logs": False}, "traces": {"enabled": False},
               "issues": {"enabled": False}} | source
    if (not capture_disabled(desired) or before[0].get("name") != script or not before[0].get("id")
            or any(view.get("logpush") not in (None, False) or view.get("tail_consumers")
                   or view.get("streaming_tail_consumers") for view in before)
            or api.serving(role.name) != previous):
        raise StageError("staging_peripheral_capture_predecessor_unreviewed")
    # Script-level capture is not part of a Worker version and must be attested separately.
    journal.emit("capture_reconcile_requested", role=role.name,
                 current=capture_switches(before[0]), legacy=capture_switches(before[1]))
    api.request(settings_path, {"observability": desired}, method="PATCH")
    after = api.request(worker_path), api.request(settings_path)
    ignored = {"observability", "modified_on", "updated_on"}
    if (not effective_api_settings(after[0], script, after[1]) or api.serving(role.name) != previous
            or any({k: v for k, v in old.items() if k not in ignored} !=
                   {k: v for k, v in new.items() if k not in ignored} for old, new in zip(before, after, strict=True))):
        raise StageError("staging_peripheral_capture_readback_unverified")
    journal.emit("capture_reconciled", role=role.name, **asdict(previous))


@dataclass(frozen=True)
class Recovery:
    previous: dict[str, Pin]
    candidates: dict[str, str]
    cron: dict[str, list[str]]


def recovery_receipt(path: Path) -> Recovery:
    names = SCOPES["mail"]
    raw = safe_read(path)
    if hashlib.sha256(raw).hexdigest() != RECOVERY_JOURNAL_SHA256:
        raise StageError("staging_recovery_journal_changed")
    rows = [json.loads(row) for row in raw.splitlines()]
    identity = RECOVERY_PRODUCER | {"manifest_sha256": RECOVERY_MANIFEST_SHA256,
                                   "realm": "staging", "schema": "amail-ts-staging/v1"}
    expected_events = ["started", "scope", "predecessor",
                       *(event for _ in names for event in ("upload_requested", "upload_returned")),
                       "deployment_requested"]
    if ([row.get("event") for row in rows] != expected_events
            or any(row.get(key) != value for row in rows for key, value in identity.items())
            or rows[0].get("scope") != "mail" or rows[1].get("selected") != list(names)
            or rows[1].get("writes") is not True
            or set(rows[2]["roles"]) != set(names) or set(rows[2]["cron"]) != set(names)):
        raise StageError("staging_recovery_journal_unverified")
    previous = {name: Pin(uuid(rows[2]["roles"][name]["deployment_id"]),
                          uuid(rows[2]["roles"][name]["version_id"])) for name in names}
    candidates: dict[str, str] = {}
    for index, name in enumerate(names):
        request, result = rows[3 + 2 * index: 5 + 2 * index]
        if request.get("role") != name or result.get("role") != name:
            raise StageError("staging_recovery_journal_unverified")
        candidates[name] = uuid(result.get("version_id"))
    if rows[-1].get("role") != names[0] or rows[-1].get("version_id") != candidates[names[0]]:
        raise StageError("staging_recovery_journal_unverified")
    return Recovery(previous, candidates, rows[2]["cron"])


def staged_api(
    args: argparse.Namespace, *, recovery: bool = False
) -> tuple[Cloudflare, dict[str, str]]:
    token = os.getenv("CLOUDFLARE_API_TOKEN", "")
    expected = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": REPOSITORY,
                "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1",
                "CLOUDFLARE_ACCOUNT_ID": ACCOUNT}
    if not token or any(os.getenv(key) != value for key, value in expected.items()):
        raise StageError("staging_workflow_context_unverified")
    confirmation = os.getenv("AMAIL_REWRITE_STAGING_CONFIRM")
    if args.migrate_leases and (not args.apply or args.scope != "mail"
                               or os.getenv("GITHUB_REF") not in LEASE_BRANCHES):
        raise StageError("staging_lease_migration_context_unverified")
    if args.apply and confirmation != (LEASE_CONFIRM if args.migrate_leases else CONFIRM):
        raise StageError("staging_apply_confirmation_required")
    if args.resume_mail and os.getenv("AMAIL_REWRITE_STAGING_CONFIRM") != RECOVERY_CONFIRM:
        raise StageError("staging_recovery_confirmation_required")
    if args.apply_peripherals and os.getenv("AMAIL_REWRITE_STAGING_CONFIRM") != PERIPHERAL_CONFIRM:
        raise StageError("staging_peripheral_confirmation_required")
    source = provenance()
    checked_producer = args.witness_mail or args.apply_peripherals
    producer = (PERIPHERAL_PRODUCER if args.apply_peripherals else WITNESS_PRODUCER if args.witness_mail
                else RECOVERY_PRODUCER if recovery else None)
    try:
        verify(OUTPUT, producer=producer)
    except ValueError as error:
        raise StageError(f"staging_worker_artifact_invalid: {error}") from error
    source["manifest_sha256"] = hashlib.sha256(safe_read(OUTPUT / "manifest.json")).hexdigest()
    if checked_producer:
        expected = PERIPHERAL_MANIFEST_SHA256 if args.apply_peripherals else WITNESS_MANIFEST_SHA256
        if source["manifest_sha256"] != expected:
            raise StageError("staging_witness_artifact_unverified")
        if args.witness_mail:
            source = WITNESS_PRODUCER | {"manifest_sha256": WITNESS_MANIFEST_SHA256}
        else:
            source.update({"artifact_run_id": PERIPHERAL_PRODUCER["run_id"],
                           "artifact_source_sha": PERIPHERAL_PRODUCER["source_sha"]})
    if recovery:
        if source["manifest_sha256"] != RECOVERY_MANIFEST_SHA256 or source["run_id"] == RECOVERY_PRODUCER["run_id"]:
            raise StageError("staging_recovery_artifact_unverified")
        source["recovery_source_run"] = RECOVERY_PRODUCER["run_id"]
        source["recovery_source_sha"] = RECOVERY_PRODUCER["source_sha"]
    return Cloudflare(token), source


def verify_candidate(
    api: Cloudflare, role: Role, version: str, body: dict[str, Any], prior: dict[str, dict[str, Any]],
    runtime: dict[str, Any], catalog: list[dict[str, Any]],
) -> None:
    check_uploaded_module(read_acknowledged_version(lambda: api.uploaded_module(role.name, version)), version, body)
    observed, observed_runtime = check_version(
        role, read_acknowledged_version(lambda: api.version(role.name, version)), version, catalog,
    )
    if observed != prior or read_acknowledged_version(
        lambda: runtime_metadata(api, role, version, observed_runtime),
    ) != runtime:
        raise StageError("uploaded_version_binding_or_runtime_changed")


def checked_manifest(source: dict[str, str]) -> dict[str, str]:
    manifest = safe_read(OUTPUT / "manifest.json")
    if hashlib.sha256(manifest).hexdigest() != source["manifest_sha256"]:
        raise StageError("staging_manifest_changed")
    return json.loads(manifest)["files"]


def lease_schema_state(
    api: Cloudflare, sums: dict[str, str], *, require_applied: bool = False,
) -> bool:
    """The lease writer may observe 0022, but only the contact writer applies it."""
    folder = OUTPUT / "mail-migrations"
    files = sorted(folder.glob("*.sql"))
    legacy = sorted(MIGRATIONS.glob("*.sql"))
    tail = [item.name for item in files[20:]]
    if (api.realm != "staging" or len(legacy) != 20
            or tail not in ([LEASE_MIGRATION], [LEASE_MIGRATION, CONTACT_MIGRATION])
            or [item.name for item in files[:20]] != [item.name for item in legacy]
            or any(safe_read(a) != safe_read(b) for a, b in zip(files[:20], legacy, strict=True))
            or any(hashlib.sha256(safe_read(f)).hexdigest() != sums.get(f"mail-migrations/{f.name}") for f in files)):
        raise StageError("staging_lease_migration_artifact_unverified")
    config = json.loads(safe_read(OUTPUT / "api.json"))
    databases = [binding for binding in config["env"]["staging"]["d1_databases"]
                 if binding["binding"] == "MAIL_DB"]
    if (len(databases) != 1
            or databases[0]["database_id"] != DATABASES["staging"][0]
            or databases[0]["migrations_dir"] != "mail-migrations"):
        raise StageError("staging_lease_database_unverified")

    database = DatabaseClient(ACCOUNT, api.token, "staging")

    def read(sql: str) -> list[dict[str, Any]]:
        return database.query(sql)["results"]

    try:
        recorded = read("SELECT name FROM d1_migrations ORDER BY id")
        applied = recorded == [{"name": source.name} for source in files]
        prefix = recorded == [{"name": source.name} for source in files[:20]]
        if not applied and (not prefix or require_applied or len(files) != 21):
            raise StageError("staging_lease_migration_provenance_unverified")
        verify_schema(read, expected_schema(
            len(recorded), staging_auxiliary=True, migration_directory=folder))
    except HealthError as error:
        raise StageError("staging_lease_schema_readback_unverified") from error
    return applied


def prepare_lease_schema(
    api: Cloudflare, journal: Journal, sums: dict[str, str],
    *, apply: bool, migrate: bool,
) -> None:
    if f"mail-migrations/{LEASE_MIGRATION}" not in sums:
        if migrate:
            raise StageError("staging_lease_migration_missing")
        return
    applied = lease_schema_state(api, sums)
    version = 22 if f"mail-migrations/{CONTACT_MIGRATION}" in sums else 21
    if not apply:
        journal.emit("lease_schema_observed", migration=version if applied else 20)
        return
    if not applied:
        if not migrate:
            raise StageError("staging_lease_migration_confirmation_required")
        journal.emit("lease_schema_migration_requested", migration=LEASE_MIGRATION,
                     sha256=sums[f"mail-migrations/{LEASE_MIGRATION}"])
        command = ["pnpm", "exec", "wrangler", "d1", "migrations", "apply", "MAIL_DB",
                   "--remote", "--env", "staging", "--config", str(OUTPUT / "api.json")]
        try:
            result = subprocess.run(command, cwd=ROOT / "workers/ts", capture_output=True,
                                    text=True, timeout=600, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise StageError("staging_lease_migration_submit_unverified") from error
        journal.emit("lease_schema_migration_returned", process_exit_code=result.returncode)
        if result.returncode:
            raise StageError("staging_lease_migration_submit_unverified")
        lease_schema_state(api, sums, require_applied=True)
    journal.emit("lease_schema_verified", migration=version)


def checked_module(role: Role, sums: dict[str, str]) -> bytes:
    module = safe_read(OUTPUT / role.bundle)
    if hashlib.sha256(module).hexdigest() != sums[role.bundle]:
        raise StageError("staging_module_changed")
    return module


def activate(
    api: Cloudflare, journal: Journal, names: tuple[str, ...], current: dict[str, Pin],
    candidates: dict[str, str], remaining: tuple[str, ...], run_id: str,
) -> None:
    for name in remaining:
        if any(api.serving(key) != current[key] for key in names):
            raise StageError("staging_predecessor_changed")
        journal.emit("deployment_requested", role=name, version_id=candidates[name])
        result = api.deploy(name, candidates[name], run_id)
        if result.version_id != candidates[name]:
            raise StageError("provider_deployment_unverified")
        journal.emit("deployment_returned", role=name, **asdict(result))
        if api.serving(name) != result:
            raise StageError("staging_deployment_readback_unverified")
        if name == "api":
            health(names)
        current[name] = result


def verify_graph(
    api: Cloudflare, journal: Journal, scope: str, roles: list[Role], current: dict[str, Pin],
    domains: tuple[tuple[str, str], ...], topology: dict[str, dict[str, Any]],
    queues: dict[str, Any], catalog: list[dict[str, Any]],
) -> None:
    if check_surfaces(api, scope, roles) != domains:
        raise StageError("staging_domain_readback_changed")
    if (any(api.serving(name) != expected for name, expected in current.items())
            or any(script_topology(api, role) != topology[role.name] for role in roles)
            or queue_topology(api, roles, catalog) != queues):
        raise StageError("staging_topology_readback_changed")
    health(SCOPES[scope])
    journal.emit("deployment_verified", roles={name: asdict(value) for name, value in current.items()})


def replace(api: Cloudflare, source: dict[str, str], scope: str, *, apply: bool,
            reconcile_capture: bool = False, migrate_leases: bool = False) -> None:
    names = SCOPES[scope]
    roles = [role_config(name) for name in names]
    journal = Journal(scope, source, apply=apply)
    journal.emit("scope", selected=list(names), untouched=sorted(set(SCRIPTS) - set(names)), writes=apply)
    catalog = inventory_rows(api.envelope("queues")) if scope != "identity-test-inbox" else []
    domains = check_surfaces(api, scope, roles)
    health(names)
    queues = queue_topology(api, roles, catalog)
    previous = {role.name: api.serving(role.name) for role in roles}
    topology = {role.name: script_topology(api, role, check_capture=not reconcile_capture) for role in roles}
    contracts = {
        role.name: check_version(role, api.version(role.name, previous[role.name].version_id),
                                 previous[role.name].version_id, catalog, predecessor=reconcile_capture)
        for role in roles
    }
    runtimes = {role.name: runtime_metadata(api, role, previous[role.name].version_id, contracts[role.name][1])
                for role in roles}
    journal.emit("predecessor", roles={name: asdict(value) for name, value in previous.items()},
                 cron={name: [row["cron"] for row in details["schedules"]["schedules"]]
                       for name, details in topology.items()},
                 role_monitor_trace_attached=("ROLE_TRACE_EVENTS" in contracts["role-monitor"][0]
                                              if scope == "role-monitor" else None))
    if any(api.serving(name) != previous[name] for name in names):
        raise StageError("staging_predecessor_changed")
    sums = checked_manifest(source)
    if scope == "mail":
        prepare_lease_schema(api, journal, sums, apply=apply, migrate=migrate_leases)
        if any(api.serving(name) != previous[name] for name in names):
            raise StageError("staging_predecessor_changed")
    if not apply:
        journal.emit("inspection_complete")
        return

    if reconcile_capture:
        role, = roles
        reconcile_peripheral_capture(api, role, previous[role.name], journal)
        topology[role.name] = script_topology(api, role)

    # Upload and prove every version before replacing the first active role.
    candidates: dict[str, str] = {}
    for role in roles:
        name = role.name
        bindings, _ = contracts[name]
        runtime = runtimes[name]
        body = upload_body(role, previous[name], bindings, runtime, checked_module(role, sums), source)
        active = previous[name].version_id
        if module_matches(api.uploaded_module(name, active), active, body):
            candidates[name] = active
            journal.emit("version_reused", role=name, version_id=active)
            continue
        journal.emit("upload_requested", role=name)
        version = api.upload(name, body)
        journal.emit("upload_returned", role=name, version_id=version)
        verify_candidate(api, role, version, body, bindings, runtime, catalog)
        candidates[name] = version

    current = previous.copy()
    changed = tuple(name for name in names if candidates[name] != current[name].version_id)
    if scope == "mail" and f"mail-migrations/{LEASE_MIGRATION}" in sums:
        lease_schema_state(api, sums, require_applied=True)
    activate(api, journal, names, current, candidates, changed, source["run_id"])
    verify_graph(api, journal, scope, roles, current, domains, topology, queues, catalog)


def resume_mail(api: Cloudflare, source: dict[str, str], recovery: Recovery) -> None:
    names = SCOPES["mail"]
    roles = [role_config(name) for name in names]
    journal = Journal("mail", source, apply=True, resume=True)
    current: dict[str, Pin] = {}
    for name in names:
        current[name] = api.serving(name)
        journal.emit("serving_observed", role=name, **asdict(current[name]))
    trace = names[0]
    if (current[trace].version_id != recovery.candidates[trace]
            or current[trace].deployment_id == recovery.previous[trace].deployment_id):
        raise StageError("staging_recovery_trace_activation_unproven")
    if any(current[name] != recovery.previous[name] for name in names[1:]):
        raise StageError("staging_recovery_predecessor_changed")

    catalog = inventory_rows(api.envelope("queues"))
    domains = check_surfaces(api, "mail", roles)
    health(names)
    queues = queue_topology(api, roles, catalog)
    topology = {role.name: script_topology(api, role) for role in roles}
    if any([row["cron"] for row in topology[name]["schedules"]["schedules"]] != recovery.cron[name]
           for name in names):
        raise StageError("staging_recovery_cron_changed")

    sums = checked_manifest(source)
    for role in roles:
        name = role.name
        previous = recovery.previous[name]
        bindings, legacy = check_version(role, api.version(name, previous.version_id), previous.version_id, catalog)
        runtime = runtime_metadata(api, role, previous.version_id, legacy)
        body = upload_body(role, previous, bindings, runtime, checked_module(role, sums), RECOVERY_PRODUCER)
        verify_candidate(api, role, recovery.candidates[name], body, bindings, runtime, catalog)

    journal.emit("recovery_verified", retained_trace=asdict(current[trace]), remaining=list(names[1:]),
                 candidates=recovery.candidates)
    activate(api, journal, names, current, recovery.candidates, names[1:], source["run_id"])
    verify_graph(api, journal, "mail", roles, current, domains, topology, queues, catalog)


def check_receipt(api: Cloudflare, source: dict[str, str], scope: str, path: Path) -> None:
    """Bracket an actual staging user journey with the same-run serving versions."""
    lines = safe_read(path).splitlines()
    if not lines or len(lines) > 100:
        raise StageError("staging_receipt_unverified")
    last = json.loads(lines[-1])
    names = SCOPES[scope]
    if (not isinstance(last, dict) or last.get("schema") != "amail-ts-staging/v1"
            or last.get("realm") != "staging" or last.get("event") != "deployment_verified"
            or any(last.get(key) != value for key, value in source.items())
            or not isinstance(last.get("roles"), dict) or set(last["roles"]) != set(names)):
        raise StageError("staging_receipt_unverified")
    for name in names:
        expected = last["roles"][name]
        if api.serving(name) != Pin(uuid(expected["deployment_id"]), uuid(expected["version_id"])):
            raise StageError("staging_journey_serving_version_changed")
    if scope == "mail":
        sums = checked_manifest(source)
        if f"mail-migrations/{LEASE_MIGRATION}" in sums:
            lease_schema_state(api, sums, require_applied=True)
    health(names)
    print(f"PASS staging serving versions match the checked artifact for {scope}")


def witness_mail(api: Cloudflare, source: dict[str, str], path: Path) -> None:
    if hashlib.sha256(safe_read(path)).hexdigest() != WITNESS_RECEIPT_SHA256:
        raise StageError("staging_witness_receipt_unverified")
    check_receipt(api, source, "mail", path)


def witness_coordinates(confirmation: str) -> dict[str, str]:
    run = WITNESS_PRODUCER["run_id"]
    source = WITNESS_PRODUCER["source_sha"]
    choice = confirmation.removesuffix(f"_{run}")
    choices = {f"WITNESS_AMAIL_TYPESCRIPT_{scope}" for scope in ("MAIL", "INBOUND", "SEND", "RUST")}
    if choice not in choices and confirmation not in {"RUN_AMAIL_SPLIT_STAGING", "RUN_AMAIL_STANDALONE_STAGING"}:
        raise StageError("staging_witness_confirmation_required_for_current_artifact")
    executable = RUST_WINDOWS_SHA256 if choice == "WITNESS_AMAIL_TYPESCRIPT_RUST" else WITNESS_WINDOWS_SHA256
    return {"run": run, "source": source, "version": WITNESS_NATIVE_VERSION, "windows_sha256": executable,
            "legacy_mime": "1" if WITNESS_LEGACY_MIME else "0",
            "legacy_regex": "1" if WITNESS_LEGACY_REGEX else "0"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inspect", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--resume-mail", type=Path, metavar="ORIGINAL_JOURNAL")
    mode.add_argument("--check-receipt", type=Path)
    mode.add_argument("--witness-mail", type=Path, metavar="VERIFIED_RECEIPT")
    mode.add_argument("--witness-coordinates", action="store_true")
    mode.add_argument("--apply-peripherals", action="store_true")
    parser.add_argument("--recovery-source", type=Path, metavar="ORIGINAL_JOURNAL")
    parser.add_argument("--scope", choices=tuple(SCOPES), default="mail")
    parser.add_argument("--migrate-leases", action="store_true", help="explicitly apply staging schema 0021 before deployment")
    args = parser.parse_args()
    if (args.resume_mail or args.recovery_source or args.witness_mail) and args.scope != "mail":
        parser.error("the named recovery and witness only cover the mail scope")
    if args.apply_peripherals and args.scope == "mail":
        parser.error("the peripheral cutover requires an independent scope")
    if args.recovery_source and not args.check_receipt:
        parser.error("--recovery-source requires --check-receipt")
    try:
        if args.witness_coordinates:
            coordinates = witness_coordinates(os.getenv("AMAIL_REWRITE_STAGING_CONFIRM", ""))
            with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
                for key, value in coordinates.items():
                    print(f"{key}={value}", file=output)
            return 0
        original = args.resume_mail or args.recovery_source
        recovery = recovery_receipt(original) if original else None
        api, source = staged_api(args, recovery=recovery is not None)
        if args.witness_mail is not None:
            witness_mail(api, source, args.witness_mail)
        elif args.check_receipt is not None:
            check_receipt(api, source, args.scope, args.check_receipt)
        elif recovery is not None:
            resume_mail(api, source, recovery)
        elif args.apply_peripherals:
            replace(api, source, args.scope, apply=True, reconcile_capture=True)
        else:
            replace(api, source, args.scope, apply=args.apply, migrate_leases=args.migrate_leases)
    except StageError as error:
        print(f"staging_rewrite=UNVERIFIED reason={error}", file=sys.stderr)
        return 1
    except (ValueError, OSError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
        print(f"staging_rewrite=UNVERIFIED kind={type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
