"""Recover the acknowledged API upload from staging run 48782757091."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from . import staging as stage
from .upgrade_admit import admission_step
from .upgrade_evidence import api, complete, require
from .worker_artifact import OUTPUT, ROOT, provenance, safe_read, verify

WORKFLOW = "rewrite-staging-v051-recovery.yml"
TITLE = "v0.5.1 staging Mail recovery"
JOB = "Recover original staging Worker upload without replay"
OPERATION = "Verify the original upload and recover the staging graph"
INSPECT = "INSPECT_AMAIL_STAGING_V051_48782757091"
RESUME = "RESUME_AMAIL_STAGING_V051_48782757091"
ORIGINAL_PRODUCER = {"kind": "hosted", "run_id": "48782757091", "run_attempt": "1",
                     "source_sha": "293b1602995d0cabe1d6b6a1be11e2dcf7041dca"}
ORIGINAL_MANIFEST = "a60652a4769fc33feed4c91f6573680b6bf406bccb4d4f44c15a8c1f08d7d4cc"
ORIGINAL_JOURNAL = "d6e2541b3b76f68e2b1cc617c8685ec8cbccfc58e9a5853a7411b48174d66c62"
API_VERSION = "6e1b66cb-0dbb-4aba-886d-af03d56b052a"
NAMES = stage.SCOPES["mail"]
RETAINED = ("trace-sink", "events", "ingress")
ACTIVATION = ("maintenance", "api")


@dataclass(frozen=True)
class Original:
    previous: dict[str, stage.Pin]
    cron: dict[str, list[str]]


def original_journal(path: Path) -> Original:
    raw = safe_read(path)
    if hashlib.sha256(raw).hexdigest() != ORIGINAL_JOURNAL:
        raise stage.StageError("v051_original_journal_digest_changed")
    rows = [json.loads(row) for row in raw.splitlines()]
    identity = ORIGINAL_PRODUCER | {"manifest_sha256": ORIGINAL_MANIFEST, "realm": "staging",
                                   "schema": "amail-ts-staging/v1"}
    events = ["started", "scope", "predecessor", "lease_schema_verified", "version_reused", "version_reused",
              "upload_requested", "upload_returned"]
    if ([row.get("event") for row in rows] != events
            or any(row.get(key) != value for row in rows for key, value in identity.items())
            or rows[0].get("scope") != "mail" or rows[1].get("selected") != list(NAMES)
            or rows[1].get("writes") is not True or rows[3].get("migration") != 21
            or rows[-2].get("role") != "api" or rows[-1].get("role") != "api"
            or rows[-1].get("version_id") != API_VERSION):
        raise stage.StageError("v051_original_journal_unverified")
    previous = {role: stage.Pin(stage.uuid(row["deployment_id"]), stage.uuid(row["version_id"]))
                for role, row in rows[2]["roles"].items()}
    if (previous.keys() != set(NAMES) or rows[2]["cron"].keys() != set(NAMES)
            or any(row.get("role") != role or row.get("version_id") != previous[role].version_id
                   for row, role in zip(rows[4:6], RETAINED[:2], strict=True))):
        raise stage.StageError("v051_original_predecessor_unverified")
    return Original(previous, rows[2]["cron"])


def check_writer_history() -> None:
    run = int(os.environ["GITHUB_RUN_ID"])
    history = complete(api(f"workflows/{WORKFLOW}/runs?branch=main&event=workflow_dispatch&per_page=100"),
                       "workflow_runs")
    active = next((row for row in history if row.get("id") == run), None)
    title = f"{TITLE} resume"
    require(active is not None and active.get("run_attempt") == 1 and active.get("display_title") == title
            and active.get("head_sha") == os.environ["GITHUB_SHA"] and active.get("status") == "in_progress",
            "staging recovery writer is not the active source")
    for row in history:
        if row.get("id") == run or row.get("display_title") == f"{TITLE} inspect":
            continue
        require(row.get("display_title") == title and row.get("run_attempt") == 1,
                "untrusted prior staging recovery writer")
        if row["run_number"] > active["run_number"] and row.get("status") in {"queued", "pending", "waiting"}:
            continue
        require(row.get("status") == "completed" and admission_step(row["id"], job=JOB, operation=OPERATION) == "skipped",
                f"prior staging recovery run {row['id']} may have made writes; inspect its journal")


def context(confirmation: str) -> tuple[stage.Cloudflare, dict[str, str]]:
    expected = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": stage.REPOSITORY,
                "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1",
                "GITHUB_REF": "refs/heads/main", "CLOUDFLARE_ACCOUNT_ID": stage.ACCOUNT,
                "GITHUB_WORKFLOW_REF": f"{stage.REPOSITORY}/.github/workflows/{WORKFLOW}@refs/heads/main",
                "AMAIL_REWRITE_STAGING_CONFIRM": confirmation}
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "")
    if not token or any(os.getenv(key) != value for key, value in expected.items()):
        raise stage.StageError("v051_staging_recovery_context_unverified")
    for args in (("merge-base", "--is-ancestor", ORIGINAL_PRODUCER["source_sha"], "HEAD"),
                 ("diff", "--quiet", ORIGINAL_PRODUCER["source_sha"], "HEAD", "--", "workers/ts", "workers/deployment"),
                 ("diff", "--quiet", "HEAD", "--", "workers/ts", "workers/deployment")):
        subprocess.run(["git", *args], cwd=ROOT, timeout=30, check=True)
    verify(OUTPUT, producer=ORIGINAL_PRODUCER)
    if hashlib.sha256(safe_read(OUTPUT / "manifest.json")).hexdigest() != ORIGINAL_MANIFEST:
        raise stage.StageError("v051_original_manifest_unverified")
    source = provenance() | {"manifest_sha256": ORIGINAL_MANIFEST,
                             "recovery_source_run": ORIGINAL_PRODUCER["run_id"],
                             "recovery_source_sha": ORIGINAL_PRODUCER["source_sha"]}
    return stage.Cloudflare(token), source


def recover(api: stage.Cloudflare, source: dict[str, str], original: Original, *, resume: bool) -> None:
    roles = [stage.role_config(role) for role in NAMES]
    journal = stage.Journal("mail", source, apply=resume, resume=resume)
    journal.emit("scope", selected=list(NAMES), untouched=["identity-test-inbox", "role-monitor"], writes=resume)
    catalog = stage.inventory_rows(api.envelope("queues"))
    domains = stage.check_surfaces(api, "mail", roles)
    stage.health(NAMES)
    queues = stage.queue_topology(api, roles, catalog)
    current = {name: api.serving(name) for name in NAMES}
    topology = {role.name: stage.script_topology(api, role) for role in roles}
    cron = {name: [row["cron"] for row in details["schedules"]["schedules"]] for name, details in topology.items()}
    if current != original.previous or cron != original.cron:
        raise stage.StageError("v051_staging_predecessor_changed")
    journal.emit("predecessor", roles={name: asdict(pin) for name, pin in current.items()}, cron=cron)
    sums = stage.checked_manifest(source)
    stage.lease_schema_state(api, sums, require_applied=True)
    journal.emit("lease_schema_verified", migration=21)
    bodies: dict[str, dict[str, Any]] = {}
    contracts: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    candidates = {name: pin.version_id for name, pin in current.items()}
    for role in roles:
        name, predecessor = role.name, current[role.name]
        bindings, legacy = stage.check_version(role, api.version(name, predecessor.version_id),
                                               predecessor.version_id, catalog)
        runtime = stage.runtime_metadata(api, role, predecessor.version_id, legacy)
        contracts[name] = (bindings, runtime)
        bodies[name] = stage.upload_body(role, predecessor, bindings, runtime,
                                         stage.checked_module(role, sums), ORIGINAL_PRODUCER)
    for name in RETAINED:
        stage.check_uploaded_module(api.uploaded_module(name, candidates[name]), candidates[name], bodies[name])
        journal.emit("version_reused", role=name, version_id=candidates[name])
    indexed = {role.name: role for role in roles}
    stage.verify_candidate(api, indexed["api"], API_VERSION, bodies["api"], *contracts["api"], catalog)
    candidates["api"] = API_VERSION
    journal.emit("recovered_upload_verified", role="api", version_id=API_VERSION)
    prior = candidates["maintenance"]
    if stage.module_matches(api.uploaded_module("maintenance", prior), prior, bodies["maintenance"]):
        raise stage.StageError("v051_staging_maintenance_expected_to_change")
    if any(api.serving(name) != current[name] for name in NAMES):
        raise stage.StageError("v051_staging_predecessor_changed")
    if not resume:
        journal.emit("inspection_complete")
        return
    journal.emit("upload_requested", role="maintenance")
    maintenance = api.upload("maintenance", bodies["maintenance"])
    journal.emit("upload_returned", role="maintenance", version_id=maintenance)
    stage.verify_candidate(api, indexed["maintenance"], maintenance, bodies["maintenance"],
                           *contracts["maintenance"], catalog)
    candidates["maintenance"] = maintenance
    journal.emit("candidate_versions_verified", versions=candidates)
    stage.lease_schema_state(api, sums, require_applied=True)
    stage.activate(api, journal, NAMES, current, candidates, ACTIVATION, source["run_id"])
    stage.verify_graph(api, journal, "mail", roles, current, domains, topology, queues, catalog)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("writer-admit", "inspect", "resume", "witness"))
    parser.add_argument("--original", type=Path)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    try:
        if args.mode == "writer-admit":
            check_writer_history()
            return 0
        client, source = context(INSPECT if args.mode == "inspect" else RESUME)
        if args.mode == "witness":
            if args.receipt is None:
                parser.error("witness needs the successful same-run recovery receipt")
            stage.check_receipt(client, source, "mail", args.receipt)
        else:
            if args.original is None:
                parser.error("inspect and resume require the exact original partial journal")
            recover(client, source, original_journal(args.original), resume=args.mode == "resume")
    except stage.StageError as error:
        print(f"staging_v051_recovery=UNVERIFIED reason={error}", file=sys.stderr)
        return 1
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        print(f"staging_v051_recovery=UNVERIFIED kind={type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
