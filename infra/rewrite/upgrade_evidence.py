"""Render or recheck v0.5.0 production inputs from one immutable staging run."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tarfile
from typing import Any
import zipfile

from .production_plan import deployment_plan, require
from .staging import SCOPES, uuid
from .worker_artifact import ROOT, safe_read, verify

REPO = "kleedaisuki/moesegfault-amail"
BRANCH = "codex/mailbox-leases-v0.5.0"
RUN = "48539795949"
SHA = "2496ff865c9d8cd6ba9101ae83a8156af363a719"
PLAN = ROOT / "infra/release/typescript-production-upgrade-v0.5.0.json"
TAIL = ("0021_lease_sessions.sql",)
BUNDLE = "amail-workers-typescript"
JOURNAL = "amail-typescript-staging-receipt"
DEVICE = "amail-native-aot-staging-acceptance"
COMBINED = "amail-combined-runtime-journey"
LINUX = "amail-native-aot-candidate-linux-x64"
WINDOWS = "amail-native-aot-candidate-win-x64"
STEMS = (BUNDLE, JOURNAL, DEVICE, COMBINED, LINUX, WINDOWS)
JOBS = {
    "TypeScript Worker roles and binding contracts", "Native AOT linux-x64", "Native AOT win-x64",
    "Isolated HTTPS journey using both checked runtime artifacts",
    "Inspect or replace the existing staging Worker versions",
    "Exercise the shipped Windows executable on the new staging runtime",
}
DEVICE_STEPS = {
    "Require checked Mail versions before the real-user journey",
    "Exercise real staging Identity and subscription navigation without authorization to spend",
    "Require that the same versions served the whole journey",
}
RUNTIME = ("workers/ts", "workers/deployment")


@dataclass(frozen=True)
class Producer:
    run: str = RUN
    source: str = SHA
    branch: str = BRANCH
    version: str = "v0.5.0"


ORIGINAL = Producer()


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def api(path: str) -> dict[str, Any]:
    raw = subprocess.check_output(["gh", "api", f"repos/{REPO}/actions/{path}"], cwd=ROOT, timeout=45)
    require(len(raw) < 2 * 1024 * 1024, "staging evidence response too large")
    result = json.loads(raw)
    require(isinstance(result, dict), "staging evidence response is not an object")
    return result


def complete(value: dict[str, Any], field: str) -> list[dict[str, Any]]:
    rows = value.get(field)
    require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows)
            and value.get("total_count") == len(rows), f"incomplete staging {field}")
    return rows


def production_source_match(producer: Producer = ORIGINAL) -> None:
    for args in (("merge-base", "--is-ancestor", producer.source, "HEAD"),
                 ("diff", "--quiet", producer.source, "HEAD", "--", *RUNTIME),
                 ("diff", "--quiet", "HEAD", "--", *RUNTIME)):
        subprocess.run(["git", *args], cwd=ROOT, check=True, timeout=30)


def artifact_coordinates(producer: Producer = ORIGINAL) -> dict[str, str]:
    run = api(f"runs/{producer.run}")
    require(run.get("id") == int(producer.run) and run.get("head_sha") == producer.source and run.get("head_branch") == producer.branch
            and run.get("path") == ".github/workflows/rewrite-candidate.yml" and run.get("event") == "workflow_dispatch"
            and run.get("run_attempt") == 1 and run.get("status") == "completed" and run.get("conclusion") == "success"
            and run.get("head_repository", {}).get("full_name") == REPO,
            "staging producer did not finish successfully from the reviewed source")
    jobs = complete(api(f"runs/{producer.run}/attempts/1/jobs?per_page=100"), "jobs")
    for title in JOBS:
        matched = [job for job in jobs if job.get("name") == title]
        require(len(matched) == 1 and matched[0].get("conclusion") == "success",
                f"expected successful hosted job: {title}")
        if title.startswith("Exercise the shipped Windows"):
            steps = {step["name"]: step.get("conclusion") for step in matched[0].get("steps", [])}
            require(all(steps.get(name) == "success" for name in DEVICE_STEPS),
                    "staging Windows witness was not surrounded by Mail readback")
    artifacts = complete(api(f"runs/{producer.run}/artifacts?per_page=100"), "artifacts")
    result: dict[str, str] = {}
    for stem in STEMS:
        matched = [entry for entry in artifacts if entry.get("name") == f"{stem}-{producer.source}"]
        require(len(matched) == 1 and matched[0].get("expired") is False
                and type(matched[0].get("id")) is int and matched[0]["id"] > 0
                and 0 < matched[0]["size_in_bytes"] <= 32 * 1024 * 1024,
                f"staging artifact unavailable: {stem}")
        result[stem] = str(matched[0]["id"])
    return result


def restore(root: Path, producer: Producer = ORIGINAL) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for stem in STEMS:
        target = root / stem
        target.mkdir()
        subprocess.run(["gh", "run", "download", producer.run, "--repo", REPO, "--name", f"{stem}-{producer.source}",
                        "--dir", str(target)], cwd=ROOT, check=True, timeout=90)


def small(folder: Path, name: str) -> bytes:
    raw = safe_read(folder / name)
    require(0 < len(raw) < 262_144, f"invalid evidence size: {name}")
    return raw


def executable(folder: Path, suffix: str, member: str, producer: Producer = ORIGINAL) -> str:
    stem = f"amail-{producer.version}-{suffix}"
    path = folder / stem
    sha = small(folder, stem + ".sha256").decode("ascii").split()[0]
    require(bool(re.fullmatch(r"[a-f0-9]{64}", sha)) and digest(safe_read(path)) == sha,
            "staging native archive checksum mismatch")
    if suffix.endswith(".zip"):
        with zipfile.ZipFile(path) as archive:
            require(archive.namelist().count(member) == 1, "invalid staged Windows archive inventory")
            return digest(archive.read(member))
    with tarfile.open(path, "r:gz") as archive:
        matches = [item for item in archive.getmembers() if item.name == member]
        require(len(matches) == 1 and matches[0].isfile(), "invalid staged Linux archive inventory")
        entry = archive.extractfile(matches[0])
        assert entry is not None
        with entry:
            return hashlib.file_digest(entry, "sha256").hexdigest()


def checked_plan(
    root: Path, coordinates: dict[str, str], producer: Producer = ORIGINAL,
) -> dict[str, Any]:
    production_source_match(producer)
    identity = {"kind": "hosted", "run_id": producer.run, "run_attempt": "1", "source_sha": producer.source}
    verify(root / BUNDLE, producer=identity)
    raw_manifest = small(root / BUNDLE, "manifest.json")
    sums = json.loads(raw_manifest)["files"]
    manifest_sha = digest(raw_manifest)
    roles, migrations = deployment_plan(root / BUNDLE, sums, mail_tail=TAIL)

    raw_journal = small(root / JOURNAL, f"staging-mail-apply-{producer.run}.jsonl")
    journal = [json.loads(line) for line in raw_journal.splitlines()]
    require(0 < len(journal) < 128, "invalid staging journal size")
    for line in journal:
        require(all(line.get(key) == value for key, value in identity.items())
                and line.get("schema") == "amail-ts-staging/v1" and line.get("realm") == "staging"
                and line.get("manifest_sha256") == manifest_sha, "staging journal names a different artifact")
    require(any(line.get("event") == "lease_schema_verified" and line.get("migration") == 21 for line in journal),
            "staging schema 0021 readback missing")
    last = journal[-1]
    require(last.get("event") == "deployment_verified" and set(last.get("roles", {})) == set(SCOPES["mail"]),
            "staging serving graph was not verified")
    staging_pins = {role: {field: uuid(pin[field]) for field in ("version_id", "deployment_id")}
                    for role, pin in last["roles"].items()}

    linux = executable(root / LINUX, "x86_64-unknown-linux-gnu.tar.gz", "amail", producer)
    windows = executable(root / WINDOWS, "x86_64-pc-windows-msvc.zip", "amail.exe", producer)
    raw_combined = small(root / COMBINED, "combined-result.json")
    combined = json.loads(raw_combined)
    outcomes = combined.get("outcomes", [])
    require(combined.get("worker_sha256") == sums["api.mjs"] and combined.get("native_sha256") == linux
            and "two readers share and renew a mailbox lease; a writer waits and then excludes readers" in outcomes
            and "the full envelope reaches the synthetic provider; retries reuse the daily charge and YOLO still records usage" in outcomes
            and "revoke and clear credentials; no nonfixture provider egress" in outcomes,
            "combined HTTPS journey does not cover the staged bytes and release behaviors")
    raw_device = small(root / DEVICE, "acceptance.json")
    device = json.loads(raw_device)
    require(device.get("schema") == "device-staging-acceptance/v1" and device.get("source_sha") == producer.source
            and device.get("run_id") == producer.run and device.get("run_attempt") == "1"
            and device.get("issuer") == "https://identity-staging.moesegfault.dev"
            and device.get("client_id") == "amail-cli-staging" and device.get("binary_sha256") == windows
            and device.get("outcome") == "passed" and device.get("cleanup") == "complete"
            and "daemon_restart_and_mail_read_without_terminal_profile_or_local_approval" in device.get("checks", []),
            "live staging Identity did not witness the expected native executable and lease path")
    return {
        "schema": "amail-typescript-production-plan/v1", "realm": "production",
        "writes": False, "requires_fresh_production_observation": True,
        "candidate": identity | {"artifact_id": coordinates[BUNDLE], "manifest_sha256": manifest_sha},
        "workers": roles, "migration_history": migrations, "mail_activation_order": list(SCOPES["mail"]),
        "staging": {"artifacts": coordinates, "roles": staging_pins, "journal_sha256": digest(raw_journal),
                    "combined_sha256": digest(raw_combined), "device_sha256": digest(raw_device),
                    "linux_sha256": linux, "windows_sha256": windows},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("render", "check"))
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--plan", type=Path, default=PLAN)
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    coordinates = artifact_coordinates()
    if args.download:
        restore(args.stage)
    plan = checked_plan(args.stage, coordinates)
    if args.operation == "render":
        with args.plan.open("x", encoding="utf-8") as file:
            file.write(json.dumps(plan, sort_keys=True, indent=2) + "\n")
    else:
        require(json.loads(safe_read(args.plan)) == plan, "reviewed production plan differs from staged evidence")
    print(f"PASS exact staged Worker, migration, and native witnesses from run {RUN}")


if __name__ == "__main__":
    main()
