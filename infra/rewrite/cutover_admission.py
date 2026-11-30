"""Admit a production apply only after a successful inspection and a resolved history."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

from .cutover_journal import apply_evidence, inspect_evidence
from .production_cutover import HEX, PLAN
from .worker_artifact import ROOT, safe_read


REPO = "kleedaisuki/moesegfault-amail"
WORKFLOW = "rewrite-production.yml"
JOB = "Inspect or switch the protected production Mail graph"
OPERATION = "Verify the bundle and run the selected protected operation"
ADMISSION = "Admit the reviewed inspection and prior operations"
TITLES = {"TypeScript production Mail inspect": "inspect", "TypeScript production Mail apply": "apply"}
READ_LIMIT = 2 * 1024 * 1024

Get = Callable[[str], dict[str, Any]]
Download = Callable[[int, str, Path], None]


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def github(path: str) -> dict[str, Any]:
    response = subprocess.check_output(["gh", "api", f"repos/{REPO}/actions/{path}"], cwd=ROOT, timeout=45)
    require(len(response) <= READ_LIMIT, "cutover_history_response_too_large")
    value = json.loads(response)
    require(isinstance(value, dict), "cutover_history_response_invalid")
    return value


def trusted(row: dict[str, Any], run_id: int) -> None:
    require(row.get("id") == run_id and row.get("path") == f".github/workflows/{WORKFLOW}"
            and row.get("event") == "workflow_dispatch" and row.get("head_branch") == "main"
            and type(row.get("run_number")) is int and row["run_number"] > 0
            and isinstance(row.get("head_repository"), dict) and row["head_repository"].get("full_name") == REPO,
            "cutover_history_run_untrusted")


def download(run: int, name: str, dest: Path) -> None:
    subprocess.run(["gh", "run", "download", str(run), "--repo", REPO, "--name", name, "--dir", str(dest)],
                   cwd=ROOT, timeout=60, check=True)


def journal(run: int, get: Get, fetch: Download, scratch: Path) -> Path:
    result = get(f"runs/{run}/artifacts?per_page=100")
    rows = result.get("artifacts")
    name = f"typescript-production-journal-{run}"
    require(isinstance(rows, list) and result.get("total_count") == len(rows), "cutover_journal_inventory_incomplete")
    matches = [row for row in rows if isinstance(row, dict) and row.get("name") == name]
    require(len(matches) == 1 and matches[0].get("expired") is False, "cutover_journal_missing_or_expired")
    folder = scratch / str(run)
    folder.mkdir()
    fetch(run, name, folder)
    path = folder / "journal.jsonl"
    require({item.name for item in folder.iterdir()} == {path.name}, "cutover_journal_artifact_contents_invalid")
    return path


def operation_steps(row: dict[str, Any], get: Get) -> tuple[bool, bool]:
    result = get(f"runs/{row['id']}/attempts/1/jobs?per_page=100")
    jobs = result.get("jobs")
    require(isinstance(jobs, list) and result.get("total_count") == len(jobs), "cutover_job_inventory_incomplete")
    matches = [job for job in jobs if isinstance(job, dict) and job.get("name") == JOB]
    if len(matches) != 1 or matches[0].get("status") != "completed":
        return False, False
    job, = matches
    if job.get("conclusion") == "skipped":
        return True, False
    steps = job.get("steps")
    if not isinstance(steps, list):
        return False, False
    operations = [step for step in steps if isinstance(step, dict) and step.get("name") == OPERATION]
    admissions = [step for step in steps if isinstance(step, dict) and step.get("name") == ADMISSION]
    return (len(operations) == 1 and operations[0].get("conclusion") == "skipped",
            len(admissions) == 1 and admissions[0].get("conclusion") == "success")


def recent_runs(current: dict[str, Any], get: Get) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for page in range(1, 11):
        result = get(f"workflows/{WORKFLOW}/runs?branch=main&event=workflow_dispatch&per_page=100&page={page}")
        found = result.get("workflow_runs")
        require(isinstance(found, list) and all(isinstance(row, dict) for row in found), "cutover_history_inventory_invalid")
        rows.extend(found)
        if len(rows) == result.get("total_count"):
            break
        require(len(found) == 100 and len(rows) < result.get("total_count", 0), "cutover_history_inventory_incomplete")
    else:
        raise ValueError("cutover_history_inventory_incomplete")
    require(len({row.get("id") for row in rows}) == len(rows)
            and len({row.get("run_number") for row in rows}) == len(rows)
            and any(row.get("id") == current["id"] and row.get("run_number") == current["run_number"] for row in rows),
            "cutover_history_inventory_incomplete")
    for row in rows:
        require(type(row.get("id")) is int, "cutover_history_run_untrusted")
        trusted(row, row["id"])
    # Concurrency groups do not promise dispatch order. A younger completed
    # operation may have held the lock before this job; never skip its evidence.
    return sorted((row for row in rows if row["id"] != current["id"]
                   and (row["run_number"] < current["run_number"] or row.get("status") == "completed")),
                  key=lambda row: row["run_number"], reverse=True)


def admit(
    run: int, inspection: int, head: str, source: str, expected: str, scratch: Path,
    *, get: Get = github, fetch: Download = download, now: datetime | None = None,
) -> None:
    current = get(f"runs/{run}")
    trusted(current, run)
    require(TITLES.get(current.get("display_title")) == "apply" and current.get("run_attempt") == 1
            and current.get("head_sha") == head and current.get("status") == "in_progress",
            "cutover_apply_run_untrusted")
    history = recent_runs(current, get)
    witness = next((row for row in history if row["id"] == inspection), None)
    require(witness is not None and TITLES.get(witness.get("display_title")) == "inspect"
            and witness.get("run_attempt") == 1 and witness.get("head_sha") == head
            and witness["run_number"] < current["run_number"]
            and witness.get("status") == "completed" and witness.get("conclusion") == "success",
            "cutover_inspection_unverified")
    assert witness is not None
    require(isinstance(witness.get("updated_at"), str), "cutover_inspection_timestamp_invalid")
    timestamp = datetime.fromisoformat(witness["updated_at"].replace("Z", "+00:00"))
    require(timestamp.tzinfo is not None, "cutover_inspection_timestamp_invalid")
    age = (now or datetime.now(timezone.utc)) - timestamp
    require(timedelta(0) <= age <= timedelta(hours=1), "cutover_inspection_expired")
    observed = inspect_evidence(journal(inspection, get, fetch, scratch), str(inspection), source)
    require(observed == expected, "cutover_inspection_checksum_differs")

    for row in history:
        mode = TITLES.get(row.get("display_title"))
        require(mode is not None, "cutover_history_mode_unrecognized")
        if mode == "inspect":
            continue
        original = get(f"runs/{row['id']}/attempts/1")
        trusted(original, row["id"])
        require(original.get("status") == "completed", f"cutover_prior_apply_incomplete:{row['id']}")
        skipped, guarded = operation_steps(row, get)
        if skipped:
            continue
        try:
            outcome = apply_evidence(journal(row["id"], get, fetch, scratch), str(row["id"]))
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            raise ValueError(f"cutover_prior_apply_unverified:{row['id']}") from error
        require(outcome != "unresolved", f"cutover_prior_apply_unresolved:{row['id']}")
        if outcome == "verified":
            require(row["run_number"] < witness["run_number"], "cutover_inspection_precedes_verified_apply")
            # A verified apply is itself admitted by this gate. Earlier intents
            # were already resolved before that apply could enter its write step.
            if guarded:
                break


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inspection", required=True, type=int)
    parser.add_argument("--predecessor", required=True)
    args = parser.parse_args()
    try:
        require(args.inspection > 0 and bool(HEX.fullmatch(args.predecessor)), "cutover_apply_coordinates_invalid")
        plan = json.loads(safe_read(PLAN))
        with tempfile.TemporaryDirectory(prefix="cutover-history-", dir=ROOT / ".temp") as directory:
            admit(int(os.environ["GITHUB_RUN_ID"]), args.inspection, os.environ["GITHUB_SHA"],
                  plan["candidate"]["source_sha"], args.predecessor, Path(directory))
    except (ValueError, OSError, TypeError, KeyError, subprocess.SubprocessError) as error:
        code = str(error) if isinstance(error, ValueError) and str(error).startswith("cutover_") else "cutover_history_unverified"
        print(f"Production cutover admission refused: {code}", file=sys.stderr)
        return 1
    print("Production cutover inspection and prior operation history verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
