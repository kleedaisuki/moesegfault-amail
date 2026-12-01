"""Promote the four checked v0.4.1 macOS archives without a new macOS runner."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from native_aot_preview import github, require
from promote_candidate import json_object, outputs
from select_runtime import ROOT, native_matrix, select

RECORD = ROOT / "infra/release/macos-release-reuse.json"
JOB = "Restore reviewed macOS release archives"
VERSION = "0.4.1"
INPUTS = ("global.json", "native/amail", ".github/actions/publish-native-aot", "infra/release/select_runtime.py",
          "infra/rewrite/native_artifact.py", "infra/rewrite/cli_contract.py", "infra/rewrite/split_contract.py",
          "infra/rewrite/reference.py", "scripts/v030_profile_journey.py", "README.md", "LICENSE")
DOC_ONLY = {"native/amail/README.md"}
STEPS = {"Publish the Native AOT CLI and daemon", "Verify the shipped executable against the published Rust release",
         "Verify the shipped split pair against the published Rust release", "Check the newly built platform binary version",
         "Archive Unix binary", "Upload release archive", "Upload split release archive"}
SHA = re.compile(r"[0-9a-f]{64}")


def load_record(path: Path = RECORD) -> dict[str, Any]:
    value = json_object(path)
    expected = {f"amail-v{VERSION}-{layout}{target}-apple-darwin.tar.gz"
                for layout in ("", "split-") for target in ("aarch64", "x86_64")}
    require(value.get("schema") == "amail-macos-release-reuse/v1" and value.get("version") == VERSION
            and set(value.get("archives", {})) == expected, "macOS reuse inventory differs")
    producer = value["producer"]
    require(type(producer.get("run_id")) is int and producer["run_id"] > 0 and producer.get("attempt") == 1
            and re.fullmatch(r"[0-9a-f]{40}", producer["source_sha"]) is not None, "invalid macOS producer")
    for name, row in value["archives"].items():
        programs = {"amail", "amaild"} if "-split-" in name else {"amail"}
        require(type(row.get("artifact_id")) is int and row["artifact_id"] > 0
                and row.get("artifact_name") == name.replace(f"-v{VERSION}", "").removesuffix(".tar.gz")
                and SHA.fullmatch(row["sha256"]) is not None
                and re.fullmatch(r"sha256:[0-9a-f]{64}", row["artifact_digest"]) is not None
                and set(row["executables"]) == programs
                and all(SHA.fullmatch(digest) for digest in row["executables"].values()), "invalid macOS archive record")
    return value


def require_context(value: dict[str, Any]) -> str:
    sha = os.environ.get("GITHUB_SHA", "")
    require(os.environ.get("GITHUB_REPOSITORY") == "kleedaisuki/moesegfault-amail"
            and os.environ.get("GITHUB_EVENT_NAME") == "push" and os.environ.get("GITHUB_REF") == f"refs/tags/v{VERSION}"
            and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
            and re.fullmatch(r"[0-9a-f]{40}", sha) is not None, "macOS promotion requires the trusted v0.4.1 tag")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=15).strip()
    require(head == sha, "macOS promotion checkout differs from tag")
    for args in (("merge-base", "--is-ancestor", sha, "origin/main"),
                 ("merge-base", "--is-ancestor", value["producer"]["source_sha"], sha)):
        subprocess.run(["git", *args], cwd=ROOT, check=True, timeout=30)
    return sha


def require_closure(value: dict[str, Any], source: str) -> None:
    for args in (("diff", "--name-only", value["producer"]["source_sha"], source, "--", *INPUTS),
                 ("diff", "--name-only", "HEAD", "--", *INPUTS)):
        changed = subprocess.check_output(["git", *args], cwd=ROOT, text=True, timeout=30).splitlines()
        require(set(changed) <= DOC_ONLY, "macOS executable, package or acceptance inputs changed")


def require_original(value: dict[str, Any]) -> None:
    source = value["producer"]
    run = github(f"runs/{source['run_id']}/attempts/1")
    expected = {"id": source["run_id"], "head_sha": source["source_sha"], "head_branch": "codex/runtime-rewrite",
                "event": "workflow_dispatch", "path": ".github/workflows/release.yml", "run_attempt": 1,
                "status": "completed", "conclusion": "success"}
    require(all(run.get(k) == v for k, v in expected.items()), "macOS producer is not the successful first rehearsal")
    listing = github(f"runs/{source['run_id']}/attempts/1/jobs?per_page=100")
    require(listing.get("total_count") == len(listing["jobs"]), "incomplete macOS job listing")
    for target in ("aarch64", "x86_64"):
        jobs = [job for job in listing["jobs"] if job.get("name") == f"Build {target}-apple-darwin"]
        require(len(jobs) == 1 and jobs[0].get("status") == "completed" and jobs[0].get("conclusion") == "success"
                and STEPS <= {step["name"] for step in jobs[0]["steps"] if step.get("conclusion") == "success"},
                "original macOS build and archive checks did not pass")
    for row in value["archives"].values():
        info = github(f"artifacts/{row['artifact_id']}")
        require(info.get("id") == row["artifact_id"] and info.get("name") == row["artifact_name"]
                and info.get("expired") is False and info.get("digest") == row["artifact_digest"]
                and info["workflow_run"].get("id") == source["run_id"]
                and info["workflow_run"].get("head_sha") == source["source_sha"], "macOS original artifact metadata changed")


def verify_archive(path: Path, row: dict[str, Any]) -> None:
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 128 * 1024 * 1024,
            "invalid restored macOS archive")
    with path.open("rb") as stream:
        require(hashlib.file_digest(stream, "sha256").hexdigest() == row["sha256"], "macOS archive bytes changed")
    with tarfile.open(path, "r:gz") as archive:
        members = archive.getmembers()
        require(len(members) == len(row["executables"]) + 2
                and {member.name for member in members} == {*row["executables"], "README.md", "LICENSE"}
                and all(member.isfile() and member.size <= 128 * 1024 * 1024 for member in members),
                "macOS archive members differ")
        for name, digest in row["executables"].items():
            stream = archive.extractfile(name)
            require(stream is not None, "macOS executable missing")
            with stream:
                require(hashlib.file_digest(stream, "sha256").hexdigest() == digest, "macOS executable bytes changed")


def download_archive(path: Path, row: dict[str, Any]) -> None:
    with tempfile.TemporaryFile(dir=path.parent) as container:
        subprocess.run(["gh", "api", f"repos/kleedaisuki/moesegfault-amail/actions/artifacts/{row['artifact_id']}/zip"],
                       cwd=ROOT, stdout=container, check=True, timeout=90)
        require(0 < container.tell() <= 128 * 1024 * 1024, "invalid macOS artifact container")
        container.seek(0)
        require("sha256:" + hashlib.file_digest(container, "sha256").hexdigest() == row["artifact_digest"],
                "macOS artifact container digest changed")
        container.seek(0)
        with zipfile.ZipFile(container) as payload:
            entries = payload.infolist()
            require(len(entries) == 1 and entries[0].filename == path.name and not entries[0].is_dir()
                    and 0 < entries[0].file_size <= 128 * 1024 * 1024, "macOS artifact contains unexpected members")
            with payload.open(path.name) as content, path.open("xb") as output:
                shutil.copyfileobj(content, output, length=1024 * 1024)
    verify_archive(path, row)


def restore(value: dict[str, Any], directory: Path, provenance: Path, source: str) -> None:
    require(not directory.exists() and not provenance.exists()
            and not provenance.resolve().is_relative_to(directory.resolve()), "macOS output already exists or contains provenance")
    directory.mkdir(parents=True)
    for name, row in value["archives"].items():
        download_archive(directory / name, row)
    provenance.parent.mkdir(parents=True, exist_ok=True)
    with provenance.open("x", encoding="utf-8") as output:
        output.write(json.dumps({"schema": "amail-macos-release-promotion/v1", "publication": "reviewed-originals",
                                 "promotion_source_sha": source, "promotion_run_id": os.environ["GITHUB_RUN_ID"],
                                 "originals": value}, sort_keys=True, indent=2) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    commands.add_parser("admit")
    copy = commands.add_parser("restore")
    copy.add_argument("directory", type=Path)
    copy.add_argument("provenance", type=Path)
    args = parser.parse_args()
    value = load_record()
    source = require_context(value)
    require(select(ROOT) == (VERSION, True), "macOS promotion version differs")
    require_closure(value, source)
    require_original(value)
    if args.mode == "restore":
        restore(value, args.directory, args.provenance, source)
    else:
        matrix = native_matrix()
        matrix["include"] = [row for row in matrix["include"] if not row["rid"].startswith("osx-")]
        outputs({"reuse_macos": "true", "build_matrix": json.dumps(matrix, separators=(",", ":"))})


if __name__ == "__main__":
    main()
