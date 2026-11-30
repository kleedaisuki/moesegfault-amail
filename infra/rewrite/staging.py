"""Switch existing staging Workers to checked TypeScript bytes without reconciling triggers."""

from __future__ import annotations

import argparse
import base64
from dataclasses import asdict, dataclass, field
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, BinaryIO
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

if __package__:
    from .worker_artifact import MAX_BYTES, OUTPUT, ROOT, provenance, safe_read, verify
else:
    from worker_artifact import MAX_BYTES, OUTPUT, ROOT, provenance, safe_read, verify

sys.path.insert(0, str(ROOT / "infra" / "deploy"))
sys.path.insert(0, str(ROOT / "legacy" / "crates" / "mail-worker"))
from check_mail_maintenance import schedules_match
from check_observability import effective_api_settings, safe_settings
from check_staging_adapters import private_surfaces
from check_trace_sink_isolation import worker_domains
from ensure_trace_queues import exact_queue, inventory_rows, normalize_queue_bindings, normalize_worker_consumers, validate_detail
from pin_staging_mail import UUID, serving_deployment

REPOSITORY = "kleedaisuki/moesegfault-amail"
ACCOUNT = "07109e406d4e1ab7a0997dd399db6fd5"
ZONE = "6edff81c6ed02f412e70868076411a5e"
CONFIRM = "RUN_AMAIL_TYPESCRIPT_STAGING"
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


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: BinaryIO, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


def read_json(url: str, *, token: str = "", body: dict[str, Any] | None = None) -> Any:
    headers = {"Accept": "application/json", "User-Agent": "amail-staging-rewrite"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, separators=(",", ":"), allow_nan=False).encode()
    try:
        with build_opener(NoRedirect()).open(Request(url, data=data, headers=headers), timeout=90 if data else 30) as response:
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

    def envelope(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        envelope = read_json(f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/{path}",
                             token=self.token, body=body)
        if isinstance(envelope, dict) and envelope.get("success") is True:
            return envelope
        raise StageError("provider_write_unverified" if body is not None else "provider_read_unverified")

    def request(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        result = self.envelope(path, body).get("result")
        if not isinstance(result, dict):
            raise StageError("provider_write_unverified" if body is not None else "provider_read_unverified")
        return result

    def script(self, role: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.request(f"workers/scripts/{SCRIPTS[role]}/{path}", body)

    def version(self, role: str, version: str) -> dict[str, Any]:
        return self.script(role, f"versions/{version}")

    def upload(self, role: str, body: dict[str, Any]) -> str:
        # The stable Script upload API can only inherit from the latest upload,
        # which need not be the live predecessor. This API accepts its exact ID.
        response = self.request(f"workers/workers/{SCRIPTS[role]}/versions?deploy=false", body)
        return uuid(response.get("id"))

    def uploaded_module(self, role: str, version: str) -> dict[str, Any]:
        return self.request(f"workers/workers/{SCRIPTS[role]}/versions/{version}?include=modules")

    def version_metadata(self, role: str, version: str) -> dict[str, Any]:
        return self.request(f"workers/workers/{SCRIPTS[role]}/versions/{version}")

    def deploy(self, role: str, version: str, run_id: str) -> "Pin":
        body = {"strategy": "percentage", "versions": [{"version_id": version, "percentage": 100}],
                "annotations": {"workers/message": f"amail TypeScript staging run {run_id}"}}
        return pin({"deployments": [self.script(role, "deployments", body)]})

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


def queue_id(catalog: list[dict[str, Any]], name: str) -> str:
    row = exact_queue(catalog, name)
    if row is None or not name.endswith("-staging"):
        raise StageError("staging_queue_unverified")
    return row["queue_id"]


def check_bindings(role: Role, rows: dict[str, dict[str, Any]], catalog: list[dict[str, Any]]) -> None:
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
        expected[item["binding"]] = {"type": "queue", "queue_id": queue_id(catalog, item["queue"])}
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
    role: Role, version: dict[str, Any], version_id: str, catalog: list[dict[str, Any]]
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    resources = version["resources"]
    script = resources["script"]
    runtime = resources["script_runtime"]
    if (version.get("id") != version_id or sorted(script["handlers"]) != sorted(HANDLERS[role.name])
            or script.get("named_handlers", []) != []):
        raise StageError("version_handler_surface_unverified")
    if (runtime.get("compatibility_date") != role.compatibility_date
            or sorted(runtime.get("compatibility_flags", [])) != list(role.compatibility_flags)
            or runtime.get("migration_tag")):
        raise StageError("version_runtime_unreviewed")
    bindings = binding_rows(version, catalog)
    check_bindings(role, bindings, catalog)
    return bindings, runtime


def upload_body(
    role: Role, previous: Pin, bindings: dict[str, dict[str, Any]], runtime: dict[str, Any],
    module: bytes, source: dict[str, str],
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
                        "workers/message": f"amail TypeScript staging run {source['run_id']}"},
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


def check_uploaded_module(value: dict[str, Any], version: str, body: dict[str, Any]) -> None:
    modules = value.get("modules")
    module = body["modules"][0]
    if (value.get("id") != version or value.get("main_module") != body["main_module"]
            or not isinstance(modules, list) or len(modules) != 1 or not isinstance(modules[0], dict)
            or modules[0].get("name") != module["name"]
            or modules[0].get("content_type") not in ("application/javascript+module", "text/javascript+module")
            or modules[0].get("content_base64") != module["content_base64"]):
        raise StageError("uploaded_module_not_tested_bytes")


def script_topology(api: Cloudflare, role: Role) -> dict[str, Any]:
    schedules = api.script(role.name, "schedules")
    desired = tuple(role.config.get("triggers", {}).get("crons", []))
    if not (schedules_match(schedules, desired) or role.name in ("maintenance", "role-monitor")
            and schedules_match(schedules)):
        raise StageError("staging_schedule_unreviewed")
    subdomain = api.script(role.name, "subdomain")
    if subdomain.get("enabled") is not False or subdomain.get("previews_enabled") is not False:
        raise StageError("staging_preview_unreviewed")
    settings = api.script(role.name, "script-settings")
    if role.name == "trace-sink":
        if not safe_settings(settings, sink=True):
            raise StageError("staging_trace_sink_settings_unreviewed")
    elif role.name == "identity-test-inbox":
        # Original inbox predates per-section configuration. It has capture off
        # at the root, and cannot acquire a new capture/export via a code switch.
        observability = settings.get("observability")
        if (not isinstance(observability, dict) or observability.get("enabled") is not False
                or any(isinstance(section, dict) and section.get("enabled") is True
                       for section in observability.values())
                or settings.get("logpush") is True or settings.get("tail_consumers")):
            raise StageError("staging_inbox_settings_unreviewed")
    elif not effective_api_settings(api.request(f"workers/workers/{SCRIPTS[role.name]}"),
                                    SCRIPTS[role.name], settings):
        raise StageError("staging_capture_settings_unreviewed")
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
    def __init__(self, scope: str, source: dict[str, str], *, apply: bool) -> None:
        self.source = source
        mode = "apply" if apply else "inspect"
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


def staged_api(args: argparse.Namespace) -> tuple[Cloudflare, dict[str, str]]:
    token = os.getenv("CLOUDFLARE_API_TOKEN", "")
    expected = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": REPOSITORY,
                "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1",
                "CLOUDFLARE_ACCOUNT_ID": ACCOUNT}
    if not token or any(os.getenv(key) != value for key, value in expected.items()):
        raise StageError("staging_workflow_context_unverified")
    if args.apply and os.getenv("AMAIL_REWRITE_STAGING_CONFIRM") != CONFIRM:
        raise StageError("staging_apply_confirmation_required")
    source = provenance()
    verify(OUTPUT)
    source["manifest_sha256"] = hashlib.sha256(safe_read(OUTPUT / "manifest.json")).hexdigest()
    return Cloudflare(token), source


def replace(api: Cloudflare, source: dict[str, str], scope: str, *, apply: bool) -> None:
    names = SCOPES[scope]
    roles = [role_config(name) for name in names]
    journal = Journal(scope, source, apply=apply)
    journal.emit("scope", selected=list(names), untouched=sorted(set(SCRIPTS) - set(names)), writes=apply)
    catalog = inventory_rows(api.envelope("queues")) if scope != "identity-test-inbox" else []
    domains = check_surfaces(api, scope, roles)
    health(names)
    queues = queue_topology(api, roles, catalog)
    previous = {role.name: api.serving(role.name) for role in roles}
    topology = {role.name: script_topology(api, role) for role in roles}
    contracts = {
        role.name: check_version(role, api.version(role.name, previous[role.name].version_id),
                                 previous[role.name].version_id, catalog)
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
    if not apply:
        journal.emit("inspection_complete")
        return

    # Upload and prove every version before replacing the first active role.
    manifest = safe_read(OUTPUT / "manifest.json")
    if hashlib.sha256(manifest).hexdigest() != source["manifest_sha256"]:
        raise StageError("staging_manifest_changed")
    sums = json.loads(manifest)["files"]
    candidates: dict[str, str] = {}
    for role in roles:
        name = role.name
        bindings, _ = contracts[name]
        runtime = runtimes[name]
        module = safe_read(OUTPUT / role.bundle)
        if hashlib.sha256(module).hexdigest() != sums[role.bundle]:
            raise StageError("staging_module_changed")
        body = upload_body(role, previous[name], bindings, runtime, module, source)
        journal.emit("upload_requested", role=name)
        version = api.upload(name, body)
        journal.emit("upload_returned", role=name, version_id=version)
        check_uploaded_module(api.uploaded_module(name, version), version, body)
        uploaded, uploaded_runtime = check_version(role, api.version(name, version), version, catalog)
        if uploaded != bindings or runtime_metadata(api, role, version, uploaded_runtime) != runtime:
            raise StageError("uploaded_version_binding_or_runtime_changed")
        candidates[name] = version

    current = previous.copy()
    for role in roles:
        name = role.name
        if any(api.serving(key) != current[key] for key in names):
            raise StageError("staging_predecessor_changed")
        journal.emit("deployment_requested", role=name, version_id=candidates[name])
        result = api.deploy(name, candidates[name], source["run_id"])
        if result.version_id != candidates[name]:
            raise StageError("provider_deployment_unverified")
        journal.emit("deployment_returned", role=name, **asdict(result))
        if api.serving(name) != result:
            raise StageError("staging_deployment_readback_unverified")
        if name == "api":
            health(names)
        current[name] = result

    if check_surfaces(api, scope, roles) != domains:
        raise StageError("staging_domain_readback_changed")
    if (any(api.serving(name) != current[name] for name in names)
            or any(script_topology(api, role) != topology[role.name] for role in roles)
            or queue_topology(api, roles, catalog) != queues):
        raise StageError("staging_topology_readback_changed")
    health(names)
    journal.emit("deployment_verified", roles={name: asdict(value) for name, value in current.items()})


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
    health(names)
    print(f"PASS staging serving versions match the checked artifact for {scope}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inspect", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--check-receipt", type=Path)
    parser.add_argument("--scope", choices=tuple(SCOPES), default="mail")
    args = parser.parse_args()
    try:
        api, source = staged_api(args)
        if args.check_receipt is None:
            replace(api, source, args.scope, apply=args.apply)
        else:
            check_receipt(api, source, args.scope, args.check_receipt)
    except StageError as error:
        print(f"staging_rewrite=UNVERIFIED reason={error}", file=sys.stderr)
        return 1
    except (ValueError, OSError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
        print(f"staging_rewrite=UNVERIFIED kind={type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
