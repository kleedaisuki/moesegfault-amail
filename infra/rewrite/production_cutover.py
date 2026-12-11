"""Replace the existing production Mail Workers; never reconcile provider resources."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

from . import production_plan as reviewed
from .staging import (
    ACCOUNT, SCOPES, ZONE, Cloudflare, Pin, Role, StageError, capture_switches, check_uploaded_module,
    check_version, effective_api_settings, inventory_rows, module_matches, normalize_worker_consumers,
    private_surfaces, queue_id, read_acknowledged_version, read_json, runtime_metadata, safe_settings, schedules_match, upload_body,
    uuid, validate_detail, worker_domains,
)
from .worker_artifact import ROOT, safe_read, verify

from check_mail_split_graph import global_policy
from check_production_role_graph import forward_snapshot, role_absent
from check_staging_adapters import lifecycle_snapshot
from mail_schema_contract import SchemaContract, expected_schema, verify_schema
sys.path.insert(0, str(ROOT / "infra/operator"))
from direct_contact_health import DatabaseClient, HealthError
from ensure_role_forwarding import ProvisionError


NAMES = SCOPES["mail"]
DOMAIN = "mail.moesegfault.dev"
INSPECT = "INSPECT_TYPESCRIPT_PRODUCTION"
APPLY = "APPLY_TYPESCRIPT_PRODUCTION"
FREEZE = "FREEZE_PRODUCTION_GRAPH_WRITERS"
PLAN = ROOT / "infra/release/typescript-production-plan.json"
HEX = re.compile(r"[0-9a-f]{64}")


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class Artifact:
    roles: dict[str, Role]
    modules: dict[str, bytes] = field(repr=False)
    sums: dict[str, str]
    source: dict[str, str]


def checked_artifact(folder: Path) -> Artifact:
    reviewed.runtime_lineage()
    manifest = json.loads(reviewed.CANDIDATE.checked_bytes(folder / "manifest.json"))
    verify(folder, producer=reviewed.CANDIDATE_SOURCE)
    sums = manifest["files"]
    planned = json.loads(safe_read(PLAN))
    roles, migrations = reviewed.deployment_plan(folder, sums)
    if (planned.get("schema") != "amail-typescript-production-plan/v1" or planned.get("writes") is not False
            or planned.get("realm") != "production" or planned.get("requires_fresh_production_observation") is not True
            or planned.get("candidate") != reviewed.bundle(reviewed.CANDIDATE, reviewed.CANDIDATE_SOURCE)
            or planned.get("workers") != roles or planned.get("migration_history") != migrations
            or planned.get("mail_activation_order") != list(NAMES)):
        raise StageError("production_plan_changed")
    result: dict[str, Role] = {}
    modules: dict[str, bytes] = {}
    digests = {name: roles[name]["module_sha256"] for name in NAMES}
    for name in NAMES:
        cfg = json.loads(safe_read(folder / f"{name}.json"))
        app = cfg["main"]
        module = safe_read(folder / app)
        if hashlib.sha256(module).hexdigest() != digests[name]:
            raise StageError("production_module_changed")
        result[name] = Role(name, app, reviewed.root_configuration(cfg), cfg["compatibility_date"],
                            tuple(sorted(cfg.get("compatibility_flags", []))))
        modules[name] = module
    return Artifact(result, modules, digests, reviewed.CANDIDATE_SOURCE)


def public_health() -> None:
    value = read_json(f"https://{DOMAIN}/health")
    if not isinstance(value, dict) or value.get("status") != "ok" or value.get("api_version") != "2":
        raise StageError("production_public_health_unverified")


def sink_capture_facts(view: dict[str, Any]) -> dict[str, Any]:
    obs = view.get("observability")
    obs = obs if isinstance(obs, dict) else {}
    logs = obs.get("logs")
    logs = logs if isinstance(logs, dict) else {}
    return capture_switches(view) | {
        "matches_sink_settings": safe_settings(view, sink=True),
        "sampling_full": obs.get("head_sampling_rate") == 1.0,
        "query_redaction_on": obs.get("redact_query_string") is True,
        "invocation_logs_off": logs.get("invocation_logs") is False,
        "persist_logs": logs.get("persist") is True,
        "issues_present": "issues" in obs,
    }


def sink_view_matches(view: dict[str, Any]) -> bool:
    if not safe_settings(view, sink=True) or view.get("streaming_tail_consumers", []) != []:
        return False
    obs = view["observability"]
    # Cloudflare Issues is opt-in. An absent section and explicit disabled
    # state have the same meaning; a present malformed section does not.
    return ("issues" not in obs or isinstance(issues := obs["issues"], dict)
            and issues.get("enabled") is False)


SchemaReader = Callable[[str], list[dict[str, Any]]]


def retained_graph(
    api: Cloudflare, roles: dict[str, Role], catalog: list[dict[str, Any]],
    *, schema: SchemaContract | None = None, schema_reader: SchemaReader | None = None,
) -> dict[str, Any]:
    scripts = set(api.scripts.values())
    public = api.scripts["api"]
    private_surfaces(ACCOUNT, api.token, scripts - {public}, custom_only=(public, DOMAIN))
    domains = [row for row in worker_domains(ACCOUNT, api.token) if row["service"] in scripts]
    if [(row.get("hostname"), row.get("service"), row.get("zone_id")) for row in domains] != [(DOMAIN, public, ZONE)]:
        raise StageError("production_domains_unverified")
    # Retain direct-only production; a role-monitor cutover is independent.
    role_absent(ACCOUNT, api.token)
    forwards = forward_snapshot(ACCOUNT)
    graph: dict[str, Any] = {}
    for name, role in roles.items():
        schedules = api.script(name, "schedules")
        expected = tuple(role.config.get("triggers", {}).get("crons", []))
        subdomain = api.script(name, "subdomain")
        if (not schedules_match(schedules, expected) or subdomain.get("enabled") is not False
                or subdomain.get("previews_enabled") is not False):
            raise StageError("production_trigger_or_surface_unverified")
        current = api.request(f"workers/workers/{api.scripts[name]}")
        legacy = api.script(name, "script-settings")
        settings = api.script(name, "settings")
        if name == "trace-sink":
            if (current.get("name") != api.scripts[name] or not current.get("id")
                    or current.get("logpush") is not False or current.get("tail_consumers") != []
                    or not all(sink_view_matches(view) for view in (current, settings, legacy))):
                facts = {label: sink_capture_facts(view) for label, view in (
                    ("current", current), ("settings", settings), ("legacy", legacy),
                )}
                raise StageError(f"production_sink_capture_unverified {json.dumps(facts, sort_keys=True)}")
        elif not effective_api_settings(current, api.scripts[name], settings, legacy):
            facts = {label: capture_switches(view) for label, view in (
                ("current", current), ("settings", settings), ("legacy", legacy),
            )}
            raise StageError(f"production_capture_unverified {name} {json.dumps(facts, sort_keys=True)}")
        capture = [capture_switches(v) for v in (current, settings, legacy)]
        if name == "trace-sink":
            for view in capture:
                view["issues"] = False
        graph[name] = {"crons": list(expected), "capture": capture}

    trace = {}
    for queue in ("amail-trace-events", "amail-trace-dlq"):
        identity = queue_id(catalog, queue, realm="production")
        observed = normalize_worker_consumers({"result": api.request(f"queues/{identity}")})["result"]
        validate_detail(observed, queue, identity, "", "readback", "api-scheduled")
        trace[queue] = {"queue_id": identity, "consumers": observed["consumers"], "settings": observed["settings"],
                        "producers": sorted(observed["producers"], key=digest)}

    database = DatabaseClient(ACCOUNT, api.token, "production") if schema_reader is None else None

    def read_schema(sql: str) -> list[dict[str, Any]]:
        if not sql.startswith(("SELECT ", "PRAGMA ")) or ";" in sql:
            raise StageError("production_schema_query_unreviewed")
        if schema_reader is not None:
            return schema_reader(sql)
        assert database is not None
        return database.query(sql)["results"]

    schema = schema or expected_schema(20)
    verify_schema(read_schema, schema)
    public_health()
    return {"domains": domains, "roles": graph, "trace": trace, "forwards": forwards,
            "lifecycle": lifecycle_snapshot(ACCOUNT, api.token, realm="production"),
            "schema": list(schema.migrations), "policy": global_policy()}


@dataclass(frozen=True)
class Version:
    bindings: dict[str, dict[str, Any]] = field(repr=False)
    settings: dict[str, Any]


@dataclass(frozen=True)
class Snapshot:
    pins: dict[str, Pin]
    versions: dict[str, Version] = field(repr=False)
    graph_sha256: str

    @property
    def checksum(self) -> str:
        return digest(asdict(self))


def serve(api: Cloudflare) -> dict[str, Pin]:
    return {name: api.serving(name) for name in NAMES}


def verify_pins(api: Cloudflare, expected: dict[str, Pin]) -> None:
    if serve(api) != expected:
        raise StageError("production_serving_changed")


def version_contract(
    api: Cloudflare, role: Role, version: str, catalog: list[dict[str, Any]], *, predecessor: bool = False,
) -> Version:
    bindings, runtime = check_version(role, api.version(role.name, version), version, catalog,
                                      predecessor=predecessor, realm="production")
    return Version(bindings, runtime_metadata(api, role, version, runtime))


GraphReader = Callable[[Cloudflare, dict[str, Role], list[dict[str, Any]]], dict[str, Any]]


def observe(api: Cloudflare, artifact: Artifact, read_graph: GraphReader) -> Snapshot:
    before = serve(api)
    catalog = inventory_rows(api.envelope("queues"))
    graph = read_graph(api, artifact.roles, catalog)
    contracts = {name: version_contract(api, artifact.roles[name], pin.version_id, catalog, predecessor=True)
                 for name, pin in before.items()}
    verify_pins(api, before)
    return Snapshot(before, contracts, digest(graph))


class Journal:
    def __init__(self, path: Path, source: dict[str, str], run: str) -> None:
        self.path = path
        self.context = {"schema": "amail-typescript-production-journal/v1", "realm": "production",
                        "run_id": run, "source_sha": source["source_sha"]}
        with path.open("x", encoding="utf-8"):
            pass

    def emit(self, event: str, **facts: Any) -> None:
        line = json.dumps(self.context | {"event": event} | facts, sort_keys=True, allow_nan=False)
        with self.path.open("a", encoding="utf-8") as output:
            output.write(line + "\n")
            output.flush()
            os.fsync(output.fileno())
        print(line, flush=True)


def cutover(
    api: Cloudflare, artifact: Artifact, journal: Journal, run: str, expected: str | None,
    *, read_graph: GraphReader = retained_graph, probe_api: Callable[[], None] = public_health,
    prepare_activation: Callable[[Snapshot], Snapshot] | None = None,
    activation_order: tuple[str, ...] = NAMES,
    replacement_roles: frozenset[str] = frozenset(NAMES),
) -> dict[str, Any] | None:
    if (len(activation_order) != len(NAMES) or set(activation_order) != set(NAMES)
            or not replacement_roles.issubset(NAMES)):
        raise StageError("production_activation_order_unverified")
    start = observe(api, artifact, read_graph)
    journal.emit("predecessor", checksum=start.checksum, roles=asdict(start)["pins"], graph_sha256=start.graph_sha256)
    if expected is None:
        journal.emit("inspection_complete")
        return None
    if start.checksum != expected:
        raise StageError("production_predecessor_not_reviewed")

    catalog = inventory_rows(api.envelope("queues"))
    candidates: dict[str, str] = {}
    bodies: dict[str, dict[str, Any]] = {}
    changed: set[str] = set()
    for name in NAMES:
        role, old, contract = artifact.roles[name], start.pins[name], start.versions[name]
        body = bodies[name] = upload_body(role, old, contract.bindings, contract.settings, artifact.modules[name],
                                         artifact.source, realm="production")
        prior = api.uploaded_module(name, old.version_id)
        if prior.get("id") != old.version_id or not isinstance(prior.get("modules"), list):
            raise StageError("production_predecessor_module_unverified")
        if not module_matches(prior, old.version_id, body):
            if name not in replacement_roles:
                raise StageError("production_retained_module_mismatch")
            changed.add(name)
    for name in NAMES:
        role, old, contract = artifact.roles[name], start.pins[name], start.versions[name]
        body = bodies[name]
        version = old.version_id
        if name in changed:
            verify_pins(api, start.pins)
            journal.emit("upload_requested", role=name, inherited_version=old.version_id)
            version = api.upload(name, body)
            journal.emit("upload_returned", role=name, version_id=uuid(version))
            observed = read_acknowledged_version(lambda: version_contract(api, role, version, catalog))
            module = read_acknowledged_version(lambda: api.uploaded_module(name, version))
        else:
            observed = version_contract(api, role, version, catalog)
            module = api.uploaded_module(name, version)
        if observed != contract:
            raise StageError("production_uploaded_binding_or_runtime_changed")
        check_uploaded_module(module, version, body)
        candidates[name] = version
    journal.emit("all_candidate_versions_verified", versions=candidates)

    before_activation = observe(api, artifact, read_graph)
    if before_activation != start:
        raise StageError("production_graph_changed_before_activation")
    ready = prepare_activation(before_activation) if prepare_activation else before_activation
    if ready.pins != start.pins or ready.versions != start.versions:
        raise StageError("production_graph_changed_before_activation")
    current = ready.pins.copy()
    for name in activation_order:
        version = candidates[name]
        if current[name].version_id == version:
            continue
        verify_pins(api, current)
        journal.emit("deployment_requested", role=name, version_id=version)
        result = api.deploy(name, version, run)
        journal.emit("deployment_returned", role=name, **asdict(result))
        if result.version_id != version or api.serving(name) != result:
            raise StageError("production_deployment_readback_unverified")
        current[name] = result
        if name == "api":
            probe_api()

    after = observe(api, artifact, read_graph)
    if after != Snapshot(current, ready.versions, ready.graph_sha256):
        raise StageError("production_graph_changed")
    for name, result in current.items():
        role = artifact.roles[name]
        body = upload_body(role, start.pins[name], start.versions[name].bindings, start.versions[name].settings,
                           artifact.modules[name], artifact.source, realm="production")
        check_uploaded_module(api.uploaded_module(name, result.version_id), result.version_id, body)
    verify_pins(api, current)
    journal.emit("deployment_verified", roles={name: asdict(value) for name, value in current.items()})
    return {"schema": "amail-typescript-production/v1", "realm": "production",
            "source_sha": artifact.source["source_sha"], "workers": {
                name: {"script": api.scripts[name], **asdict(value), "module_sha256": artifact.sums[name]}
                for name, value in current.items()}}


def production_context(
    apply: bool, *, workflow: str = "rewrite-production.yml", inspect_word: str = INSPECT, apply_word: str = APPLY,
) -> str:
    wanted = apply_word if apply else inspect_word
    run = os.getenv("GITHUB_RUN_ID", "")
    if (os.getenv("GITHUB_ACTIONS") != "true" or os.getenv("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or os.getenv("GITHUB_REF") != "refs/heads/main" or os.getenv("GITHUB_RUN_ATTEMPT") != "1"
            or os.getenv("GITHUB_WORKFLOW_REF") !=
                f"kleedaisuki/moesegfault-amail/.github/workflows/{workflow}@refs/heads/main"
            or os.getenv("AMAIL_PRODUCTION_ENVIRONMENT") != "production" or os.getenv("AMAIL_PRODUCTION_CONFIRM") != wanted
            or (apply and os.getenv("AMAIL_PRODUCTION_GRAPH_FREEZE") != FREEZE)
            or os.getenv("CLOUDFLARE_ACCOUNT_ID") != ACCOUNT
            or not all(os.getenv(key) for key in ("CLOUDFLARE_API_TOKEN", "CF_EMAIL_ROUTING_TOKEN", "ROLE_FORWARD_DESTINATION"))
            or not re.fullmatch(r"[1-9][0-9]{0,19}", run)):
        raise StageError("production_dispatch_unverified")
    return run


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--inspect", action="store_true")
    modes.add_argument("--apply", action="store_true")
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--reviewed-predecessor")
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    if (args.apply != (args.receipt is not None and bool(HEX.fullmatch(args.reviewed_predecessor or "")))
            or args.inspect and (args.receipt is not None or args.reviewed_predecessor is not None)):
        parser.error("apply requires the separately reviewed predecessor digest and a new receipt path")
    paths = [args.journal] + ([args.receipt] if args.receipt is not None else [])
    if (len({path.resolve() for path in paths}) != len(paths)
            or any(not path.resolve().is_relative_to(ROOT / ".temp") or path.exists() for path in paths)):
        parser.error("journal and receipt must be distinct new files under repository .temp")
    try:
        run = production_context(args.apply)
        artifact = checked_artifact(args.bundle)
        api = Cloudflare(os.environ["CLOUDFLARE_API_TOKEN"], {name: role.config["name"] for name, role in artifact.roles.items()},
                         realm="production")
        journal = Journal(args.journal, artifact.source, run)
        receipt = cutover(api, artifact, journal, run, args.reviewed_predecessor)
        if receipt is not None:
            with args.receipt.open("x", encoding="utf-8") as output:
                json.dump(receipt, output, sort_keys=True, indent=2)
                output.write("\n")
    except StageError as error:
        print(f"production_rewrite=UNVERIFIED reason={error}", file=sys.stderr)
        return 1
    except (ValueError, OSError, KeyError, TypeError, AttributeError, HealthError, ProvisionError,
            subprocess.SubprocessError) as error:
        print(f"production_rewrite=UNVERIFIED kind={type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
