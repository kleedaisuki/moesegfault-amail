"""Admit immutable Worker and native producer bytes plus staged deployment evidence."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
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
RECOVERY_JOURNAL = "amail-v051-staging-recovery"
RECOVERY_DEVICE = "amail-v051-staging-device"
RECOVERY_WORKFLOW = "rewrite-staging-v051-recovery.yml"
RECOVERY_TITLE = "v0.5.1 staging Mail recovery resume"
APPLY_JOB = "Inspect or replace the existing staging Worker versions"
APPLY_STEP = "Apply the checked revision without changing the existing staging topology"
DEVICE_JOB = "Exercise the shipped Windows executable on the new staging runtime"
RECOVERY_JOB = "Recover original staging Worker upload without replay"
RECOVERY_OPERATION = "Verify the original upload and recover the staging graph"
RECOVERY_DEVICE_JOB = "Witness the original v0.5.1 Windows archive on recovered staging"
JOBS = {
    "TypeScript Worker roles and binding contracts", "Native AOT linux-x64", "Native AOT win-x64",
    "Isolated HTTPS journey using both checked runtime artifacts",
    APPLY_JOB, DEVICE_JOB,
}
DEVICE_STEPS = (
    "Require checked Mail versions before the real-user journey",
    "Exercise real staging Identity and subscription navigation without authorization to spend",
    "Require that the same versions served the whole journey",
)
RUNTIME = ("workers/ts", "workers/deployment")


@dataclass(frozen=True)
class Producer:
    run: str = RUN
    source: str = SHA
    branch: str = BRANCH
    version: str = "v0.5.0"


ORIGINAL = Producer()
V051_PARTIAL = Producer("48782757091", "293b1602995d0cabe1d6b6a1be11e2dcf7041dca", "main", "v0.5.1")
V051_WINDOWS_BROWSER = "amail-native-aot-windows-browser"
V051_ORIGINAL_ARTIFACTS = {
    BUNDLE: "16522133121", JOURNAL: "16520154162", COMBINED: "16522098960",
    LINUX: "16520658194", WINDOWS: "16522232960", V051_WINDOWS_BROWSER: "16522222895",
}
RUN_ID = re.compile(r"[1-9][0-9]{0,19}")
SOURCE_ID = re.compile(r"[a-f0-9]{40}")


@dataclass(frozen=True)
class RecoveredStage:
    run: str
    source: str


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


def find_job(jobs: list[dict[str, Any]], title: str, conclusion: str) -> dict[str, Any]:
    matched = [job for job in jobs if job.get("name") == title]
    require(len(matched) == 1 and matched[0].get("conclusion") == conclusion,
            f"expected {conclusion} hosted job: {title}")
    return matched[0]


def verify_steps(job: dict[str, Any], names: tuple[str, ...]) -> None:
    steps = job.get("steps", [])
    observed = tuple(step.get("name") for step in steps if step.get("name") in names
                     and step.get("conclusion") == "success")
    require(observed == names and sum(step.get("name") in names for step in steps) == len(names),
            "staging Windows witness was not surrounded by Mail readback")


def verify_recovered_stage(producer: Producer, recovery: RecoveredStage) -> None:
    require(producer == V051_PARTIAL and bool(RUN_ID.fullmatch(recovery.run))
            and bool(SOURCE_ID.fullmatch(recovery.source)) and recovery.run != producer.run,
            "unreviewed split staging provenance")
    row = api(f"runs/{recovery.run}")
    require(row.get("id") == int(recovery.run) and row.get("head_sha") == recovery.source
            and row.get("head_branch") == "main" and row.get("event") == "workflow_dispatch"
            and row.get("run_attempt") == 1 and row.get("status") == "completed" and row.get("conclusion") == "success"
            and row.get("display_title") == RECOVERY_TITLE and row.get("path") == f".github/workflows/{RECOVERY_WORKFLOW}"
            and row.get("head_repository", {}).get("full_name") == REPO,
            "recovered staging run did not succeed from trusted main")
    for args in (("merge-base", "--is-ancestor", producer.source, recovery.source),
                 ("merge-base", "--is-ancestor", recovery.source, "HEAD"),
                 ("diff", "--quiet", producer.source, recovery.source, "--", *RUNTIME,
                  "scripts/staging_device_journey.mjs")):
        subprocess.run(["git", *args], cwd=ROOT, check=True, timeout=30)
    jobs = complete(api(f"runs/{recovery.run}/attempts/1/jobs?per_page=100"), "jobs")
    verify_steps(find_job(jobs, RECOVERY_JOB, "success"), (RECOVERY_OPERATION,))
    verify_steps(find_job(jobs, RECOVERY_DEVICE_JOB, "success"), DEVICE_STEPS)


def selected_artifacts(producer: Producer, recovery: RecoveredStage | None) -> dict[str, tuple[str, str]]:
    if recovery is None:
        return {stem: (producer.run, f"{stem}-{producer.source}") for stem in STEMS}
    return {stem: (producer.run, f"{stem}-{producer.source}") for stem in V051_ORIGINAL_ARTIFACTS} | {
        stem: (recovery.run, f"{stem}-{recovery.run}") for stem in (RECOVERY_JOURNAL, RECOVERY_DEVICE)}


def artifact_coordinates(producer: Producer = ORIGINAL, recovery: RecoveredStage | None = None) -> dict[str, str]:
    if recovery is not None:
        verify_recovered_stage(producer, recovery)
    run = api(f"runs/{producer.run}")
    conclusion = "failure" if recovery else "success"
    require(run.get("id") == int(producer.run) and run.get("head_sha") == producer.source and run.get("head_branch") == producer.branch
            and run.get("path") == ".github/workflows/rewrite-candidate.yml" and run.get("event") == "workflow_dispatch"
            and run.get("run_attempt") == 1 and run.get("status") == "completed" and run.get("conclusion") == conclusion
            and run.get("head_repository", {}).get("full_name") == REPO,
            "staging producer outcome differs from the reviewed source")
    jobs = complete(api(f"runs/{producer.run}/attempts/1/jobs?per_page=100"), "jobs")
    for title in JOBS:
        if recovery and title in {APPLY_JOB, DEVICE_JOB}:
            continue
        job = find_job(jobs, title, "success")
        if title == DEVICE_JOB:
            verify_steps(job, DEVICE_STEPS)
    if recovery is not None:
        apply = find_job(jobs, APPLY_JOB, "failure")
        require([job.get("name") for job in jobs if job.get("conclusion") == "failure"] == [APPLY_JOB]
                and [step.get("name") for step in apply.get("steps", []) if step.get("conclusion") == "failure"] == [APPLY_STEP],
                "the original operator run did not stop at the reviewed staging apply step")
        find_job(jobs, DEVICE_JOB, "skipped")
        verify_steps(find_job(jobs, "Native AOT win-x64", "success"),
                     ("Exercise Windows browser approval and protected credentials",))
    inventory = {number: complete(api(f"runs/{number}/artifacts?per_page=100"), "artifacts")
                 for number in ({producer.run, recovery.run} if recovery else {producer.run})}
    result: dict[str, str] = {}
    for stem, (number, name) in selected_artifacts(producer, recovery).items():
        matched = [entry for entry in inventory[number] if entry.get("name") == name]
        require(len(matched) == 1 and matched[0].get("expired") is False
                and type(matched[0].get("id")) is int and matched[0]["id"] > 0
                and 0 < matched[0]["size_in_bytes"] <= 32 * 1024 * 1024,
                f"staging artifact unavailable: {stem}")
        result[stem] = str(matched[0]["id"])
    if recovery is not None:
        require(all(result[name] == identifier for name, identifier in V051_ORIGINAL_ARTIFACTS.items()),
                "original v0.5.1 artifact coordinates changed")
    return result


def restore(root: Path, producer: Producer = ORIGINAL, recovery: RecoveredStage | None = None) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for stem, (number, name) in selected_artifacts(producer, recovery).items():
        if stem == V051_WINDOWS_BROWSER:
            continue  # Its original build job and immutable artifact are checked separately.
        target = root / stem
        target.mkdir()
        subprocess.run(["gh", "run", "download", number, "--repo", REPO, "--name", name,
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


def recovered_pins(
    original_path: Path, raw: bytes, producer: Producer, recovery: RecoveredStage, manifest: str,
) -> dict[str, dict[str, str]]:
    from .staging_v051 import ACTIVATION, API_VERSION, ORIGINAL_MANIFEST, RETAINED, original_journal

    require(producer == V051_PARTIAL and manifest == ORIGINAL_MANIFEST, "unexpected recovered staging manifest")
    original = original_journal(original_path)
    names = SCOPES["mail"]
    context = {"kind": "hosted", "run_id": recovery.run, "run_attempt": "1", "source_sha": recovery.source,
               "schema": "amail-ts-staging/v1", "realm": "staging", "manifest_sha256": manifest,
               "recovery_source_run": producer.run, "recovery_source_sha": producer.source}
    rows = [json.loads(line) for line in raw.splitlines()]
    require(len(rows) == 16 and all(isinstance(row, dict) and all(row.get(key) == value for key, value in context.items())
                                    for row in rows), "staging recovery journal names different inputs")
    facts = [{key: value for key, value in row.items() if key not in context} for row in rows]
    before = {name: asdict(pin) for name, pin in original.previous.items()}
    versions = {name: pin.version_id for name, pin in original.previous.items()}
    versions["api"] = uuid(API_VERSION)
    versions["maintenance"] = uuid(facts[9].get("version_id"))
    require(all(versions[name] != original.previous[name].version_id for name in ACTIVATION),
            "recovered staging replacement reused a predecessor")
    expected: list[dict[str, Any]] = [
        {"event": "started", "scope": "mail"},
        {"event": "scope", "selected": list(names), "untouched": ["identity-test-inbox", "role-monitor"], "writes": True},
        {"event": "predecessor", "roles": before, "cron": original.cron},
        {"event": "lease_schema_verified", "migration": 21},
        *({"event": "version_reused", "role": name, "version_id": versions[name]} for name in RETAINED),
        {"event": "recovered_upload_verified", "role": "api", "version_id": versions["api"]},
        {"event": "upload_requested", "role": "maintenance"},
        {"event": "upload_returned", "role": "maintenance", "version_id": versions["maintenance"]},
        {"event": "candidate_versions_verified", "versions": versions},
    ]
    current = before.copy()
    for index, name in enumerate(ACTIVATION):
        deployment = uuid(facts[12 + index * 2].get("deployment_id"))
        require(deployment != original.previous[name].deployment_id, "recovered staged deployment did not change")
        current[name] = {"version_id": versions[name], "deployment_id": deployment}
        expected.extend([{"event": "deployment_requested", "role": name, "version_id": versions[name]},
                         {"event": "deployment_returned", "role": name, **current[name]}])
    expected.append({"event": "deployment_verified", "roles": current})
    require(facts == expected, "staging recovery did not prove the reviewed predecessor, upload, and serving pins")
    return current


def checked_plan(
    root: Path, coordinates: dict[str, str], producer: Producer = ORIGINAL, recovery: RecoveredStage | None = None,
) -> dict[str, Any]:
    production_source_match(producer)
    identity = {"kind": "hosted", "run_id": producer.run, "run_attempt": "1", "source_sha": producer.source}
    verify(root / BUNDLE, producer=identity)
    raw_manifest = small(root / BUNDLE, "manifest.json")
    sums = json.loads(raw_manifest)["files"]
    manifest_sha = digest(raw_manifest)
    roles, migrations = deployment_plan(root / BUNDLE, sums, mail_tail=TAIL)

    original_name = f"staging-mail-apply-{producer.run}.jsonl"
    raw_original = small(root / JOURNAL, original_name)
    recovered: dict[str, Any] = {}
    if recovery is None:
        raw_journal = raw_original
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
    else:
        raw_journal = small(root / RECOVERY_JOURNAL, f"staging-mail-resume-{recovery.run}.jsonl")
        staging_pins = recovered_pins(root / JOURNAL / original_name, raw_journal, producer, recovery, manifest_sha)
        recovered["recovery"] = {"run_id": recovery.run, "source_sha": recovery.source, "run_attempt": "1",
                                 "original_journal_sha256": digest(raw_original)}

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
    raw_device = small(root / (RECOVERY_DEVICE if recovery else DEVICE), "acceptance.json")
    device = json.loads(raw_device)
    witness = recovery or producer
    require(device.get("schema") == "device-staging-acceptance/v1" and device.get("source_sha") == witness.source
            and device.get("run_id") == witness.run and device.get("run_attempt") == "1"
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
        "staging": recovered | {"artifacts": coordinates, "roles": staging_pins, "journal_sha256": digest(raw_journal),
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
