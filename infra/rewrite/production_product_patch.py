"""Admit and deploy the v0.5.1 Mail patch on the existing production schema."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from functools import partial
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

from .cutover_journal import apply_evidence, fields, predecessor, records
from .production_cutover import (
    DatabaseClient, GraphReader, HEX, HealthError, Journal, NAMES, ProvisionError, SchemaReader,
    cutover, production_context, public_health, retained_graph, verify_pins,
)
from .production_upgrade import NUMERIC, SOURCE, RetainedGraph, Upgrade, checked_upgrade
from .staging import ACCOUNT, Cloudflare, Pin, StageError, uuid
from .upgrade_admit import admission_step
from .upgrade_evidence import (
    BUNDLE, COMBINED, REPO, Producer, RecoveredStage, api, artifact_coordinates, checked_plan,
    complete, digest, require, restore, small,
)
from .worker_artifact import ROOT, safe_read
from mail_schema_contract import expected_schema

WORKFLOW = "rewrite-production-product-patch.yml"
TITLE = "TypeScript production Mail patch v0.5.1"
JOB = "Verify or promote the protected production Mail patch"
OPERATION = "Run the protected patch or read-only inspection"
INSPECT = "INSPECT_TYPESCRIPT_PRODUCTION_PRODUCT_PATCH_V051"
APPLY = "APPLY_TYPESCRIPT_PRODUCTION_PRODUCT_PATCH_V051"
PREVIOUS = ROOT / "infra/release/typescript-production-receipt-v0.5.0.json"
PREVIOUS_PLAN = ROOT / "infra/release/typescript-production-upgrade-v0.5.0.json"
PATCH_ROLES = frozenset({"maintenance", "api"})
ORDER = tuple(name for name in NAMES if name not in PATCH_ROLES) + ("maintenance", "api")


def expected_pins() -> dict[str, Pin]:
    previous = json.loads(safe_read(PREVIOUS))["workers"]
    require(previous.keys() == set(NAMES), "v0.5.0 predecessor receipt is incomplete")
    return {role: Pin(uuid(row["deployment_id"]), uuid(row["version_id"])) for role, row in previous.items()}


def product_plan(
    stage: Path, producer: Producer, coordinates: dict[str, str], recovery: RecoveredStage | None = None,
) -> dict[str, Any]:
    plan = checked_plan(stage, coordinates, producer, recovery)
    previous = json.loads(safe_read(PREVIOUS_PLAN))
    require(plan["migration_history"] == previous["migration_history"], "v0.5.1 changes the migration history")
    for role, worker in plan["workers"].items():
        original = previous["workers"][role]
        if role in PATCH_ROLES:
            require(worker["module_sha256"] != original["module_sha256"], f"v0.5.1 missing changed {role} module")
            require({key: value for key, value in worker.items() if key != "module_sha256"} ==
                    {key: value for key, value in original.items() if key != "module_sha256"},
                    f"v0.5.1 changes {role} deployment configuration")
        else:
            require(worker == original, f"v0.5.1 changes unrelated {role} runtime")
    combined = json.loads(small(stage / COMBINED, "combined-result.json"))
    require("the synthetic Email binding receives exact display text and the same bare envelope address"
            in combined["outcomes"], "staged combined journey lacks v0.5.1 named-sender acceptance")
    return plan | {"mail_activation_order": list(ORDER)}


def trusted_run(row: dict[str, Any], run: int, mode: str, staged: str, head: str,
                recovery: str | None = None) -> None:
    title = f"{TITLE} {mode} staging {staged}" + (f" recovery {recovery}" if recovery else "")
    require(row.get("id") == run and row.get("head_branch") == "main" and row.get("run_attempt") == 1
            and row.get("head_sha") == head and row.get("event") == "workflow_dispatch"
            and row.get("path") == f".github/workflows/{WORKFLOW}"
            and row.get("display_title") == title
            and row.get("head_repository", {}).get("full_name") == REPO,
            "untrusted production patch run")


def journal_from_run(run: int, target: Path) -> Path:
    artifacts = complete(api(f"runs/{run}/artifacts?per_page=100"), "artifacts")
    name = f"typescript-production-product-patch-journal-{run}"
    matched = [item for item in artifacts if item.get("name") == name]
    require(len(matched) == 1 and matched[0].get("expired") is False
            and 0 < matched[0]["size_in_bytes"] <= 262_144, "production patch journal unavailable")
    subprocess.run(["gh", "run", "download", str(run), "--repo", REPO, "--name", name,
                    "--dir", str(target)], cwd=ROOT, timeout=60, check=True)
    return target / "journal.jsonl"


def admit_inspection(inspection: int, checksum: str, producer: Producer, scratch: Path,
                     recovery: RecoveredStage | None = None) -> None:
    current_id = int(os.environ["GITHUB_RUN_ID"])
    head = os.environ["GITHUB_SHA"]
    current = api(f"runs/{current_id}")
    recovery_run = recovery.run if recovery else None
    trusted_run(current, current_id, "apply", producer.run, head, recovery_run)
    require(current.get("status") == "in_progress", "production patch apply is not active")
    witness = api(f"runs/{inspection}")
    trusted_run(witness, inspection, "inspect", producer.run, head, recovery_run)
    step = partial(admission_step, job=JOB, operation=OPERATION)
    require(witness.get("status") == "completed" and witness.get("conclusion") == "success"
            and witness["run_number"] < current["run_number"] and step(inspection) == "success",
            "production patch inspection did not succeed from the exact apply SHA")
    timestamp = datetime.fromisoformat(witness["updated_at"].replace("Z", "+00:00"))
    require(timedelta(0) <= datetime.now(timezone.utc) - timestamp <= timedelta(hours=1),
            "production patch inspection expired")
    history = complete(api(f"workflows/{WORKFLOW}/runs?branch=main&event=workflow_dispatch&per_page=100"),
                       "workflow_runs")
    require(any(row.get("id") == current_id for row in history), "production patch history incomplete")
    for row in history:
        run = row["id"]
        title = row.get("display_title", "")
        if run == current_id or title.startswith(f"{TITLE} inspect staging "):
            continue
        prior = re.fullmatch(rf"{re.escape(TITLE)} apply staging ({NUMERIC.pattern})(?: recovery ({NUMERIC.pattern}))?", title)
        require(prior is not None, "untrusted prior patch writer")
        assert prior is not None
        trusted_run(row, run, "apply", prior[1], row["head_sha"], prior[2])
        if row["run_number"] > current["run_number"] and row.get("status") in {"queued", "pending", "waiting"}:
            continue
        require(row.get("status") == "completed", f"prior production patch run {run} still active")
        if step(run) != "skipped":
            prior = journal_from_run(run, scratch / str(run))
            require(apply_evidence(prior, str(run), activation_order=ORDER) == "no_writes",
                    f"prior production patch apply {run} may have made writes; inspect its journal")
    journal = records(journal_from_run(inspection, scratch), str(inspection), producer.source)
    require(len(journal) == 2, "production patch predecessor inspection is incomplete")
    recorded_checksum, pins = predecessor(journal[0])
    fields(journal[1], "inspection_complete")
    require(checksum == recorded_checksum and pins == {name: (pin.deployment_id, pin.version_id)
                                                        for name, pin in expected_pins().items()},
            "reviewed production patch predecessor or fingerprint changed")


def prepare(root: Path, staged: str, inspection: int | None, checksum: str | None,
            recovery_run: str | None = None) -> None:
    require(bool(NUMERIC.fullmatch(staged)), "invalid staged producer run ID")
    row = api(f"runs/{staged}")
    source = row.get("head_sha", "")
    require(bool(SOURCE.fullmatch(source)), "invalid staged producer source")
    producer = Producer(staged, source, "main", "v0.5.1")
    recovery = None
    if recovery_run is not None:
        require(bool(NUMERIC.fullmatch(recovery_run)), "invalid staging recovery run ID")
        recovery = RecoveredStage(recovery_run, api(f"runs/{recovery_run}").get("head_sha", ""))
    coordinates = artifact_coordinates(producer, recovery)
    stage = root / "staged"
    restore(stage, producer, recovery)
    require(artifact_coordinates(producer, recovery) == coordinates, "staged artifact coordinates changed during restore")
    plan = product_plan(stage, producer, coordinates, recovery)
    with (root / "plan.json").open("x", encoding="utf-8") as output:
        output.write(json.dumps(plan, sort_keys=True, indent=2) + "\n")
    if inspection is not None:
        require(checksum is not None and bool(HEX.fullmatch(checksum)), "invalid reviewed predecessor")
        admit_inspection(inspection, checksum, producer, root / "inspection", recovery)
    print(f"PASS exact v0.5.1 Mail producer and staged evidence from run {staged}")


def promote(
    client: Cloudflare, upgrade: Upgrade, journal: Journal, run: str, checksum: str | None,
    *, read_schema: SchemaReader, read_retained: RetainedGraph = retained_graph,
    probe_api: Callable[[], None] = public_health,
) -> dict[str, Any] | None:
    verify_pins(client, expected_pins())
    schema = expected_schema(21, migration_directory=upgrade.folder / "mail-migrations")
    read_graph: GraphReader = partial(read_retained, schema=schema, schema_reader=read_schema)
    return cutover(client, upgrade.artifact, journal, run, checksum, read_graph=read_graph,
                   probe_api=probe_api, activation_order=ORDER, replacement_roles=PATCH_ROLES)


def execute(root: Path, checksum: str | None) -> None:
    apply = checksum is not None
    run = production_context(apply, workflow=WORKFLOW, inspect_word=INSPECT, apply_word=APPLY)
    folder = root / "staged" / BUNDLE
    plan = root / "plan.json"
    upgrade = checked_upgrade(folder, plan, digest(safe_read(plan)), activation_order=ORDER)
    artifact = upgrade.artifact
    token = os.environ["CLOUDFLARE_API_TOKEN"]
    scripts = {name: role.config["name"] for name, role in artifact.roles.items()}
    client = Cloudflare(token, scripts, realm="production")
    database = DatabaseClient(ACCOUNT, token, "production")
    journal = Journal(root / "journal.jsonl", artifact.source, run)
    result = promote(client, upgrade, journal, run, checksum, read_schema=lambda sql: database.query(sql)["results"])
    if result is not None:
        with (root / "receipt.json").open("x", encoding="utf-8") as output:
            output.write(json.dumps(result, sort_keys=True, indent=2) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "execute"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--staging-run")
    parser.add_argument("--recovery-run")
    parser.add_argument("--inspection", type=int)
    parser.add_argument("--predecessor")
    args = parser.parse_args()
    root = args.root.resolve()
    if not root.is_relative_to(ROOT / ".temp"):
        parser.error("only repository .temp may hold patch evidence")
    if args.predecessor is not None and not HEX.fullmatch(args.predecessor):
        parser.error("expected reviewed predecessor SHA-256")
    try:
        if args.operation == "prepare":
            if (not args.staging_run or (args.inspection is None) != (args.predecessor is None)
                    or (args.inspection is not None and args.inspection <= 0)):
                parser.error("prepare needs staging run and an exact inspection/predecessor pair for apply")
            prepare(root, args.staging_run, args.inspection, args.predecessor, args.recovery_run)
        else:
            if args.staging_run is not None or args.inspection is not None or args.recovery_run is not None:
                parser.error("execute takes only the prepared evidence and optional predecessor")
            execute(root, args.predecessor)
    except (StageError, ValueError, OSError, TypeError, KeyError, HealthError, ProvisionError,
            subprocess.SubprocessError) as error:
        print(f"production_product_patch=UNVERIFIED reason={type(error).__name__}", file=sys.stderr)
        if isinstance(error, (StageError, ValueError)):
            print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
