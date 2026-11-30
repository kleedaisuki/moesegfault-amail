"""Assemble the reviewed Native AOT preview from the original checked archives."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

from promote_candidate import executable, json_object, outputs
from select_runtime import ROOT, native_matrix, select
from verify_published_assets import TARGETS


REPO = "kleedaisuki/moesegfault-amail"
BRANCH = "codex/runtime-rewrite"
RECORD = ROOT / "infra/release/native-aot-preview.json"
PACKAGED_INPUTS = ("global.json", "native/amail", "workers/ts", "workers/deployment", "site/package.json",
                   ".github/actions/publish-native-aot", "infra/release/select_runtime.py",
                   "infra/rewrite/native_artifact.py", "infra/rewrite/worker_artifact.py",
                   "README.md", "LICENSE", "skills/amail")
WITNESSES = ("infra/rewrite", "infra/tests/worker-boundary", "scripts/approval_journey.mjs",
             "scripts/device_journey.mjs", "scripts/staging_device_journey.mjs", "scripts/v030_profile_journey.py")
PLATFORMS = {row["rid"]: row["target"] for row in native_matrix()["include"]}
STAGING_PREFIX = "Native AOT and TypeScript staging candidates / "
STAGING_JOB = STAGING_PREFIX + "Exercise the shipped Windows executable on the new staging runtime"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def github(path: str) -> dict[str, Any]:
    result = subprocess.check_output(["gh", "api", f"repos/{REPO}/actions/{path}"], cwd=ROOT, timeout=45)
    require(len(result) <= 1_048_576, "unbounded Actions metadata")
    value = json.loads(result)
    require(isinstance(value, dict), "invalid Actions metadata")
    return value


def closure(source: str, checkout: str, paths: tuple[str, ...]) -> None:
    for args in (("merge-base", "--is-ancestor", source, checkout),
                 ("diff", "--quiet", source, checkout, "--", *paths)):
        subprocess.run(["git", *args], cwd=ROOT, check=True, timeout=30)


def record() -> dict[str, Any]:
    value = json_object(RECORD)
    version, _ = select(ROOT, preview_native_aot=True)
    require(value.get("schema") == "amail-native-aot-preview-admission/v1" and value.get("version") == version
            and value["archives"].keys() == PLATFORMS.keys(), "preview admission does not cover this release")
    producer, staging = value["producer"], value["staging"]
    for run in (producer, staging):
        require(type(run["run_id"]) is int and run["run_id"] > 0
                and re.fullmatch(r"[0-9a-f]{40}", run["source_sha"]) is not None, "invalid source run")
    for item in [staging, *value["archives"].values()]:
        require(type(item["artifact_id"]) is int and item["artifact_id"] > 0, "invalid source artifact")
    for digest in [staging["receipt_sha256"], *(item["sha256"] for item in value["archives"].values())]:
        require(re.fullmatch(r"[0-9a-f]{64}", digest) is not None, "invalid preview digest")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=15).strip()
    closure(producer["source_sha"], staging["source_sha"], PACKAGED_INPUTS + WITNESSES)
    # An archived preview keeps its original witnesses even as current CI gains tests.
    closure(staging["source_sha"], head, PACKAGED_INPUTS)
    subprocess.run(["git", "diff", "--quiet", "HEAD", "--", *PACKAGED_INPUTS],
                   cwd=ROOT, check=True, timeout=30)
    return value


def check_run(run: dict[str, Any], workflow: str, event: str, jobs: set[str]) -> None:
    run_id = run["run_id"]
    value = github(f"runs/{run_id}")
    expected = {"id": run_id, "head_sha": run["source_sha"], "head_branch": BRANCH,
                "event": event, "path": f".github/workflows/{workflow}.yml",
                "run_attempt": 1, "status": "completed", "conclusion": "success"}
    require(all(value.get(key) == item for key, item in expected.items()), "source run is not accepted")
    listing = github(f"runs/{run_id}/attempts/1/jobs?per_page=100")
    succeeded = {row["name"] for row in listing["jobs"] if row["conclusion"] == "success"}
    require(listing["total_count"] == len(listing["jobs"]) and jobs <= succeeded,
            "required Native AOT or staging job did not succeed")


def artifact(run: dict[str, Any], artifact_id: int, name: str) -> None:
    info = github(f"artifacts/{artifact_id}")
    require(info.get("id") == artifact_id and info.get("name") == name and info.get("expired") is False
            and info["workflow_run"].get("id") == run["run_id"]
            and info["workflow_run"].get("head_sha") == run["source_sha"], "source artifact differs from admission")


def admit(value: dict[str, Any]) -> None:
    producer, staging = value["producer"], value["staging"]
    checked_jobs = {f"Native AOT {rid}" for rid in PLATFORMS} | {
        "TypeScript Worker roles and binding contracts", "Isolated HTTPS journey using both checked runtime artifacts",
    }
    if producer["run_id"] == staging["run_id"]:
        require(producer["source_sha"] == staging["source_sha"], "same-run staging has different source")
        check_run(producer, "ci", "workflow_dispatch",
                  {STAGING_PREFIX + name for name in checked_jobs} | {STAGING_JOB})
    else:
        check_run(producer, "rewrite-candidate", "push", checked_jobs)
        check_run(staging, "ci", "workflow_dispatch", {STAGING_JOB})
    for rid, item in value["archives"].items():
        artifact(producer, item["artifact_id"], f"amail-native-aot-candidate-{rid}-{producer['source_sha']}")
    artifact(staging, staging["artifact_id"], f"amail-native-aot-staging-acceptance-{staging['source_sha']}")
    outputs({"producer_run": str(producer["run_id"]),
             "native_artifacts": ",".join(str(item["artifact_id"]) for item in value["archives"].values()),
             "staging_run": str(staging["run_id"]), "staging_artifact": str(staging["artifact_id"])})


def package_name(version: str, target: str) -> str:
    return f"amail-v{version}-{target}{dict(TARGETS)[target]}"


def digest(path: Path, limit: int) -> str:
    require(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= limit, "invalid bundle member")
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def assemble(value: dict[str, Any], native: Path, receipt: Path, output: Path) -> None:
    files = {rid: package_name(value["version"], target) for rid, target in PLATFORMS.items()}
    require({p.name for p in native.iterdir()} == {*files.values(), *(f"{name}.sha256" for name in files.values())},
            "preview input is not the exact native archive set")
    for rid, name in files.items():
        expected = value["archives"][rid]["sha256"]
        require(digest(native / name, 128 * 1024 * 1024) == expected, f"{rid} archive changed")
        require(digest(native / f"{name}.sha256", 256) == hashlib.sha256(f"{expected}  {name}\n".encode()).hexdigest(),
                f"{rid} producer checksum changed")
    require(digest(receipt, 16_384) == value["staging"]["receipt_sha256"], "staging receipt changed")
    acceptance = json_object(receipt)
    windows = executable(native / files["win-x64"], PLATFORMS["win-x64"])
    require(acceptance.get("schema") == "device-staging-acceptance/v1" and acceptance.get("outcome") == "passed"
            and acceptance.get("cleanup") == "complete" and acceptance.get("run_attempt") == "1"
            and acceptance.get("run_id") == str(value["staging"]["run_id"])
            and acceptance.get("source_sha") == value["staging"]["source_sha"]
            and acceptance.get("binary_sha256") == hashlib.sha256(windows).hexdigest(), "Windows staging acceptance differs")
    output.mkdir(exist_ok=False, parents=True)
    for name in files.values():
        shutil.copyfile(native / name, output / name)
    evidence = value | {"publication": "unpublished-preview", "accepted_windows_sha256": acceptance["binary_sha256"]}
    (output / "PREVIEW-PROVENANCE.json").write_text(json.dumps(evidence, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="command", required=True)
    modes.add_parser("admit")
    packaging = modes.add_parser("assemble")
    for name in ("native", "receipt", "output"):
        packaging.add_argument(name, type=Path)
    args = parser.parse_args()
    value = record()
    if args.command == "admit":
        admit(value)
    else:
        assemble(value, args.native, args.receipt, args.output)


if __name__ == "__main__":
    main()
