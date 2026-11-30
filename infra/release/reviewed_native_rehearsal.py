"""Replay the original checked Native AOT release archives without rebuilding.

This admission is only for the non-publishing rehearsal. Successful platform
jobs retain their original attempt identities even when a sibling runner was
unavailable; neither source run is relabelled as a complete release.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from native_aot_preview import artifact, closure, digest, github, require
from promote_candidate import executable, json_object, outputs
from select_runtime import ROOT, native_matrix, select
from verify_published_assets import TARGETS, expected_names, verify

sys.path.insert(0, str(ROOT))
from infra.rewrite.native_artifact import executable_names, split_members
from infra.rewrite.staging import (
    WITNESS_MANIFEST_SHA256,
    WITNESS_PRODUCER,
    WITNESS_RECEIPT_SHA256,
)

RECORD = ROOT / "infra/release/reviewed-native-rehearsal.json"
BRANCH = "codex/runtime-rewrite"
INPUTS = ("global.json", "native/amail", "workers/ts", "workers/deployment", ".github/actions/publish-native-aot", "README.md", "LICENSE",
          "site/package.json", "skills/amail", "docs/split-install.md", "infra/rewrite/native_artifact.py",
          "infra/rewrite/cli_contract.py", "infra/rewrite/split_contract.py", "infra/rewrite/split_install_contract.py",
          "infra/rewrite/reference.py", "scripts/v030_profile_journey.py", "scripts/staging_device_journey.mjs",
          "scripts/device_journey.mjs", "scripts/approval_journey.mjs")
PLATFORMS = {row["rid"]: row["target"] for row in native_matrix()["include"]}
CHECKS = {
    "real_native_device_login_manual_code_explicit_approval_and_protected_session",
    "real_browser_denial_leaves_no_native_session",
    "billing_short_code_manual_entry_hosted_review_cancel_and_unchanged_entitlement",
    "owned_cloud_and_local_profile_released", "native_refresh_revoked", "local_session_removed",
    "original_prelogin_local_profile_released",
}
REQUIRED_STEPS = {
    "Publish the Native AOT CLI and daemon", "Verify the shipped executable against the published Rust release",
    "Verify the shipped split pair against the published Rust release", "Check the newly built platform binary version",
    "Upload release archive", "Upload split release archive",
}


def load_record(path: Path = RECORD) -> dict[str, Any]:
    value = json_object(path)
    version, native = select(ROOT)
    require(native and value.get("schema") == "amail-reviewed-native-rehearsal/v1"
            and value.get("version") == version, "reviewed rehearsal version differs")
    require(set(value["sources"]) == {"primary", "arm"}, "reviewed sources differ")
    expected = expected_names(f"v{version}") - {f"amail-agent-skill-v{version}.zip"}
    require(set(value["archives"]) == expected, "reviewed native archive inventory differs")
    for key, source in value["sources"].items():
        require(type(source.get("run_id")) is int and source["run_id"] > 0 and source.get("attempt") == 1
                and re.fullmatch(r"[a-f0-9]{40}", source["source_sha"]) is not None
                and source["conclusion"] == ("failure" if key == "primary" else "success"), "invalid original source")
    for name, item in value["archives"].items():
        key = "arm" if name.endswith("-aarch64-apple-darwin.tar.gz") else "primary"
        require(item.get("source") == key and type(item.get("artifact_id")) is int and item["artifact_id"] > 0
                and item.get("artifact_name") == name.replace(f"-v{version}", "").removesuffix(".tar.gz").removesuffix(".zip")
                and re.fullmatch(r"[a-f0-9]{64}", item["sha256"]) is not None
                and re.fullmatch(r"sha256:[a-f0-9]{64}", item["artifact_digest"]) is not None,
                "invalid original archive")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=15).strip()
    for source in value["sources"].values():
        closure(source["source_sha"], head, INPUTS)
    subprocess.run(["git", "diff", "--quiet", "HEAD", "--", *INPUTS], cwd=ROOT, check=True, timeout=30)
    return value


def check_source(key: str, source: dict[str, Any]) -> None:
    run = github(f"runs/{source['run_id']}/attempts/{source['attempt']}")
    expected = {"id": source["run_id"], "head_sha": source["source_sha"], "head_branch": BRANCH,
                "event": "workflow_dispatch", "path": ".github/workflows/release.yml", "status": "completed",
                "conclusion": source["conclusion"], "run_attempt": source["attempt"]}
    require(all(run.get(k) == v for k, v in expected.items()), "original source attempt differs")
    listing = github(f"runs/{source['run_id']}/attempts/{source['attempt']}/jobs?per_page=100")
    require(listing.get("total_count") == len(listing["jobs"]), "incomplete original job listing")
    targets = {target for rid, target in PLATFORMS.items() if (rid == "osx-arm64") == (key == "arm")}
    for target in targets:
        jobs = [job for job in listing["jobs"] if job.get("name") == f"Build {target}"]
        require(len(jobs) == 1 and jobs[0].get("status") == "completed" and jobs[0].get("conclusion") == "success",
                "original platform job did not pass")
        steps = {step["name"] for step in jobs[0]["steps"] if step.get("conclusion") == "success"}
        require(REQUIRED_STEPS <= steps, "original platform checks did not pass")


def admit(value: dict[str, Any]) -> None:
    for key, source in value["sources"].items():
        check_source(key, source)
    for item in value["archives"].values():
        source = value["sources"][item["source"]]
        artifact(source, item["artifact_id"], item["artifact_name"])
        info = github(f"artifacts/{item['artifact_id']}")
        require(info.get("digest") == item["artifact_digest"], "original artifact container digest differs")
    def ids(key: str, *, windows: bool = False) -> str:
        return ",".join(str(item["artifact_id"]) for name, item in sorted(value["archives"].items())
                        if item["source"] == key and (not windows or name.endswith("-x86_64-pc-windows-msvc.zip")))
    outputs({"primary_run": str(value["sources"]["primary"]["run_id"]),
             "arm_run": str(value["sources"]["arm"]["run_id"]), "primary_artifacts": ids("primary"),
             "arm_artifacts": ids("arm"), "windows_artifacts": ids("primary", windows=True), "version": value["version"]})


def check_archives(value: dict[str, Any], directory: Path, *, windows_only: bool = False) -> dict[str, dict[str, bytes]]:
    expected = {name: item for name, item in value["archives"].items()
                if not windows_only or name.endswith("-x86_64-pc-windows-msvc.zip")}
    if windows_only:
        require(directory.is_dir() and not directory.is_symlink() and {p.name for p in directory.iterdir()} == set(expected),
                "Windows input inventory differs")
    result: dict[str, dict[str, bytes]] = {}
    for rid, target in PLATFORMS.items():
        if windows_only and rid != "win-x64":
            continue
        for split in (False, True):
            name = f"amail-v{value['version']}-{'split-' if split else ''}{target}{dict(TARGETS)[target]}"
            path = directory / name
            require(digest(path, 128 * 1024 * 1024) == expected[name]["sha256"], "original archive bytes differ")
            names = executable_names(rid, "split" if split else "standalone")
            result[name] = split_members(rid, path, names) if split else {names[0]: executable(path, target)}
    return result


def install_windows(value: dict[str, Any], directory: Path, standalone: Path, split: Path) -> None:
    contents = check_archives(value, directory, windows_only=True)
    require(not standalone.exists() and not split.exists() and standalone != split, "Windows installation already exists")
    for name, binaries in contents.items():
        destination = split if "-split-" in name else standalone
        destination.mkdir(parents=True, exist_ok=False)
        for binary, data in binaries.items():
            (destination / binary).write_bytes(data)


def verify_receipt(path: Path, binaries: dict[str, bytes], *, split: bool) -> dict[str, Any]:
    digest(path, 64 * 1024)
    receipt = json_object(path)
    expected = {"schema": "device-staging-acceptance/v1", "outcome": "passed", "cleanup": "complete",
                "issuer": "https://identity-staging.moesegfault.dev", "client_id": "amail-cli-staging",
                "login": "persisted", "billing": "pending_handoff_then_cancelled",
                "run_id": os.environ["GITHUB_RUN_ID"], "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"],
                "source_sha": os.environ["GITHUB_SHA"], "binary_sha256": hashlib.sha256(binaries["amail.exe"]).hexdigest()}
    if split:
        expected["daemon_sha256"] = hashlib.sha256(binaries["amaild.exe"]).hexdigest()
    require(all(receipt.get(k) == v for k, v in expected.items()) and isinstance(receipt.get("checks"), list)
            and len(receipt["checks"]) == len(CHECKS) and set(receipt["checks"]) == CHECKS,
            "device receipt does not attest the original executable set")
    require(split or "daemon_sha256" not in receipt, "standalone receipt contains a companion")
    return receipt


def verify_bundle(value: dict[str, Any], directory: Path, standalone: Path, split: Path, provenance: Path) -> None:
    require(not provenance.resolve().is_relative_to(directory.resolve()), "provenance must remain outside the bundle")
    require(os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and os.environ.get("GITHUB_REF") == f"refs/heads/{BRANCH}",
            "reviewed rehearsal requires the rewrite workflow dispatch")
    require(re.fullmatch(r"[1-9][0-9]*", os.environ["GITHUB_RUN_ID"]) is not None
            and os.environ.get("GITHUB_RUN_ATTEMPT") == "1", "invalid rehearsal run identity")
    require(verify(directory, f"v{value['version']}", trusted_manifest=directory / "SHA256SUMS") == 11,
            "reviewed bundle inventory differs")
    contents = check_archives(value, directory)
    windows = {name: binaries for name, binaries in contents.items() if name.endswith("-x86_64-pc-windows-msvc.zip")}
    accepted = {"standalone": verify_receipt(standalone, next(v for k, v in windows.items() if "-split-" not in k), split=False),
                "split": verify_receipt(split, next(v for k, v in windows.items() if "-split-" in k), split=True)}
    evidence = {"schema": "amail-reviewed-native-rehearsal-result/v1", "publication": "unpublished-rehearsal",
                "run_id": os.environ["GITHUB_RUN_ID"], "source_sha": os.environ["GITHUB_SHA"], "originals": value,
                "accepted_windows": {layout: {k: v for k, v in item.items() if k in ("binary_sha256", "daemon_sha256")}
                                     for layout, item in accepted.items()},
                "device_receipts": {"standalone": digest(standalone, 64 * 1024), "split": digest(split, 64 * 1024)},
                "staging_device_bracket": {"verification": "enforced by workflow before-and-after serving readback",
                                           "producer": WITNESS_PRODUCER, "manifest_sha256": WITNESS_MANIFEST_SHA256,
                                           "rollout_sha256": WITNESS_RECEIPT_SHA256}}
    provenance.parent.mkdir(parents=True, exist_ok=True)
    with provenance.open("x", encoding="utf-8") as output:
        output.write(json.dumps(evidence, sort_keys=True, indent=2) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="command", required=True)
    modes.add_parser("admit")
    install = modes.add_parser("install-windows")
    for name in ("archives", "standalone", "split"):
        install.add_argument(name, type=Path)
    bundle = modes.add_parser("verify-bundle")
    for name in ("directory", "standalone", "split", "provenance"):
        bundle.add_argument(name, type=Path)
    args = parser.parse_args()
    value = load_record()
    if args.command == "admit":
        admit(value)
    elif args.command == "install-windows":
        install_windows(value, args.archives, args.standalone, args.split)
    else:
        verify_bundle(value, args.directory, args.standalone, args.split, args.provenance)


if __name__ == "__main__":
    main()
