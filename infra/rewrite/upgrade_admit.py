"""Admit the exact reviewed inspection before the first production 0021 write."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any

from .cutover_journal import fields, predecessor as read_predecessor, records
from .upgrade_evidence import REPO, SHA, api, complete, require
from .worker_artifact import ROOT

WORKFLOW = "rewrite-production-upgrade.yml"
TITLE = "TypeScript production Mail upgrade"
JOB = "Verify or upgrade the protected production Mail graph"
OPERATION = "Run the protected upgrade or read-only inspection"


def reviewed_predecessor(path: Path, run: int) -> str:
    journal = records(path, str(run), SHA)
    require(len(journal) == 2, "production predecessor inspection is incomplete")
    checksum, pins = read_predecessor(journal[0])
    fields(journal[1], "inspection_complete")
    receipt = json.loads((ROOT / "infra/release/typescript-production.json").read_text(encoding="utf-8"))
    require(pins == {role: (worker["deployment_id"], worker["version_id"])
                     for role, worker in receipt["workers"].items()}, "production predecessor differs from v0.4.1")
    return checksum


def trusted(row: dict[str, Any], run: int, mode: str) -> None:
    require(row.get("id") == run and row.get("head_branch") == "main" and row.get("run_attempt") == 1
            and row.get("event") == "workflow_dispatch" and row.get("path") == f".github/workflows/{WORKFLOW}"
            and row.get("display_title") == f"{TITLE} {mode}"
            and row.get("head_repository", {}).get("full_name") == REPO,
            "untrusted production upgrade workflow run")


def admission_step(run: int, *, job: str = JOB, operation: str = OPERATION) -> str:
    jobs = complete(api(f"runs/{run}/attempts/1/jobs?per_page=100"), "jobs")
    matching = [entry for entry in jobs if entry.get("name") == job]
    require(len(matching) == 1, "production upgrade job was not uniquely identified")
    if matching[0].get("conclusion") == "skipped":
        return "skipped"
    steps = [step for step in matching[0].get("steps", []) if step.get("name") == operation]
    require(len(steps) == 1 and isinstance(steps[0].get("conclusion"), str),
            "production upgrade operation step was not uniquely identified")
    return steps[0]["conclusion"]


def admit(inspection: int, predecessor: str, scratch: Path) -> None:
    current_id = int(os.environ["GITHUB_RUN_ID"])
    head = os.environ["GITHUB_SHA"]
    current = api(f"runs/{current_id}")
    trusted(current, current_id, "apply")
    require(current.get("status") == "in_progress" and current.get("head_sha") == head,
            "production apply job is not the active source")
    witness = api(f"runs/{inspection}")
    trusted(witness, inspection, "inspect")
    require(witness.get("status") == "completed" and witness.get("conclusion") == "success"
            and witness.get("head_sha") == head and witness["run_number"] < current["run_number"]
            and admission_step(inspection) == "success", "inspection must have succeeded from the exact apply SHA")
    timestamp = datetime.fromisoformat(witness["updated_at"].replace("Z", "+00:00"))
    require(timedelta(0) <= datetime.now(timezone.utc) - timestamp <= timedelta(hours=1),
            "production upgrade inspection expired")

    # This lane has one additive upgrade. Once a prior apply could have made a
    # provider call, inspect its durable readback instead of replaying it.
    history = complete(api(f"workflows/{WORKFLOW}/runs?branch=main&event=workflow_dispatch&per_page=100"), "workflow_runs")
    require(any(row.get("id") == current_id for row in history), "production upgrade history incomplete")
    for row in history:
        run = row["id"]
        if run == current_id or row.get("display_title") == f"{TITLE} inspect":
            continue
        trusted(row, run, "apply")
        # A younger dispatch can wait behind this writer, but cannot have run.
        if row["run_number"] > current["run_number"] and row.get("status") in {"queued", "pending", "waiting"}:
            continue
        require(row.get("status") == "completed" and admission_step(run) == "skipped",
                f"prior production upgrade apply {run} may have made writes; inspect its journal")

    artifacts = complete(api(f"runs/{inspection}/artifacts?per_page=100"), "artifacts")
    name = f"typescript-production-upgrade-journal-{inspection}"
    matched = [item for item in artifacts if item.get("name") == name]
    require(len(matched) == 1 and matched[0].get("expired") is False
            and 0 < matched[0]["size_in_bytes"] <= 262_144, "production inspection journal unavailable")
    subprocess.run(["gh", "run", "download", str(inspection), "--repo", REPO, "--name", name,
                    "--dir", str(scratch)], cwd=ROOT, timeout=60, check=True)
    require(reviewed_predecessor(scratch / "journal.jsonl", inspection) == predecessor,
            "reviewed predecessor differs from the original hosted inspection")
    print("PASS exact reviewed production inspection and one-writer history")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inspection", type=int, required=True)
    parser.add_argument("--predecessor", required=True)
    args = parser.parse_args()
    require(args.inspection > 0 and bool(re.fullmatch(r"[a-f0-9]{64}", args.predecessor)),
            "invalid reviewed production coordinates")
    with tempfile.TemporaryDirectory(prefix="production-upgrade-inspect-", dir=ROOT / ".temp") as evidence:
        admit(args.inspection, args.predecessor, Path(evidence))


if __name__ == "__main__":
    main()
