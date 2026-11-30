"""Assemble the same-run split preview without publishing a public release."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .native_artifact import archive_name, executable_names, install
from .reference import ASSETS
from .staging import WITNESS_MANIFEST_SHA256, WITNESS_PRODUCER
from .worker_artifact import ROOT, provenance

REPO = "kleedaisuki/moesegfault-amail"
REQUIRED_JOBS = {
    *(f"Native AOT {rid}" for rid in ASSETS),
    "TypeScript Worker roles and binding contracts",
    "Isolated HTTPS journey using both checked runtime artifacts",
    "Exercise the shipped Windows executable on the new staging runtime",
}
STAGING_PINS = {"WITNESS_PRODUCER", "WITNESS_MANIFEST_SHA256"}


def digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def load(path: Path) -> dict[str, Any]:
    if path.is_symlink() or path.stat().st_size > 64 * 1024:
        raise ValueError(f"invalid preview receipt: {path.name}")
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise TypeError(f"invalid preview receipt: {path.name}")
    return value


def github(path: str) -> dict[str, Any]:
    result = subprocess.check_output(["gh", "api", f"repos/{REPO}/actions/{path}"], cwd=ROOT, timeout=40)
    if len(result) > 1024 * 1024:
        raise ValueError("unbounded GitHub Actions metadata")
    return json.loads(result)


def original_staging(sha: str) -> dict[str, Any]:
    # Read the pins from the accepted checkout, not today's staging epoch.
    raw = subprocess.check_output(["git", "show", f"{sha}:infra/rewrite/staging.py"], cwd=ROOT, timeout=30)
    pins: dict[str, Any] = {}
    for node in ast.parse(raw).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in STAGING_PINS:
                if name in pins:
                    raise ValueError("ambiguous historical staging pin")
                pins[name] = ast.literal_eval(node.value)
    if pins.keys() != STAGING_PINS:
        raise ValueError("missing historical staging pins")
    return pins["WITNESS_PRODUCER"] | {"manifest_sha256": pins["WITNESS_MANIFEST_SHA256"]}


def admit_source(run: str, evidence: Path) -> None:
    if re.fullmatch(r"[1-9][0-9]{0,19}", run) is None:
        raise ValueError("invalid original split candidate run")
    metadata = github(f"runs/{run}")
    sha = metadata["head_sha"]
    expected = {"id": int(run), "head_branch": "codex/runtime-rewrite", "event": "workflow_dispatch",
                "status": "completed", "conclusion": "success", "run_attempt": 1}
    if (re.fullmatch(r"[a-f0-9]{40}", sha) is None
            or metadata["head_repository"]["full_name"] != REPO
            or metadata["path"] not in (".github/workflows/ci.yml", ".github/workflows/rewrite-candidate.yml")
            or any(metadata.get(key) != value for key, value in expected.items())):
        raise ValueError("the original split candidate is not an accepted run")
    listing = github(f"runs/{run}/attempts/1/jobs?per_page=100")
    jobs = listing["jobs"]
    passed = {job["name"].rsplit(" / ", 1)[-1] for job in jobs if job["conclusion"] == "success"}
    if listing["total_count"] != len(jobs) or not REQUIRED_JOBS <= passed:
        raise ValueError("the original run did not pass platform, HTTPS and live staging checks")
    subprocess.run(["git", "merge-base", "--is-ancestor", sha, "HEAD"], cwd=ROOT, timeout=30, check=True)
    original_site = subprocess.check_output(["git", "show", f"{sha}:site/package.json"], cwd=ROOT, timeout=30)
    version = json.loads(original_site)["version"]
    archive_name("linux-x64", version, "split")
    source = {"kind": "hosted", "source_sha": sha, "run_id": run, "run_attempt": "1"}
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(json.dumps({"candidate": source, "staging_worker": original_staging(sha)}), encoding="utf-8")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print(f"run={run}\nsha={sha}\nversion={version}", file=output)


def assemble(artifacts: Path, version: str, output: Path, scratch: Path, evidence: dict[str, Any]) -> None:
    source = evidence["candidate"]
    if source.get("kind") != "hosted" or source.get("run_attempt") != "1":
        raise ValueError("the split preview requires first-attempt hosted evidence")
    sha = source["source_sha"]
    prefix = "amail-native-aot-split"
    staging = artifacts / f"{prefix}-staging-acceptance-{sha}"
    device = load(staging / "staging-device" / "acceptance.json")
    mail = load(staging / "staging-journey" / "acceptance.json")
    combined = load(artifacts / f"amail-combined-split-runtime-journey-{sha}" / "combined-result.json")
    current = load(artifacts / f"amail-workers-typescript-{sha}" / "manifest.json")
    if not (current.get("producer") == source
            and device.get("schema") == "device-staging-acceptance/v1" and device.get("outcome") == "passed"
            and device.get("source_sha") == sha and device.get("run_id") == source["run_id"]
            and device.get("run_attempt") == source["run_attempt"] and device.get("cleanup") == "complete"
            and mail.get("schema") == "amail-rewrite-staging-inbound/v1" and mail.get("run_id") == source["run_id"]
            and mail.get("mime_fixture") == "archived_rust_header_values"
            and mail.get("outcome") == "native_pkce_smtp_zip_search_delete_and_cleanup_verified"
            and combined.get("worker_sha256") == current["files"]["api.mjs"]):
        raise ValueError("split preview acceptance differs from the checked run")

    record = {"schema": "amail-native-aot-split-preview/v1", "publication": "unpublished-preview",
              "candidate": source, "version": version, "staging_worker": evidence["staging_worker"]}
    packages: dict[str, Any] = {}
    streams: list[Path] = []
    with tempfile.TemporaryDirectory(prefix="split-preview-", dir=scratch) as temporary:
        for rid in ASSETS:
            assets = artifacts / f"{prefix}-{rid}-{sha}"
            extracted = Path(temporary) / rid
            install(rid, version, assets, extracted, layout="split")
            cli, daemon = (digest(extracted / item) for item in executable_names(rid, "split"))
            if rid == "win-x64" and any((cli, daemon) != (proof["binary_sha256"], proof["daemon_sha256"])
                                        for proof in (device, mail)):
                raise ValueError("Windows split preview does not match the live acceptance pair")
            if rid == "linux-x64" and (cli, daemon) != (combined["native_sha256"], combined["daemon_sha256"]):
                raise ValueError("Linux split preview does not match the combined acceptance pair")
            archive = assets / archive_name(rid, version, "split")
            streams.append(archive)
            packages[rid] = {"archive": archive.name, "archive_sha256": digest(archive),
                             "cli_sha256": cli, "daemon_sha256": daemon}

    output.mkdir(parents=True, exist_ok=False)
    for path in streams:
        shutil.copyfile(path, output / path.name)
    (output / "SHA256SUMS").write_bytes("".join(
        f"{packages[rid]['archive_sha256']}  {packages[rid]['archive']}\n" for rid in sorted(packages)
    ).encode("ascii"))
    (output / "PREVIEW-PROVENANCE.json").write_text(
        json.dumps(record | {"packages": packages}, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version")
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--admit-source")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    scratch = ROOT / ".temp"
    if args.evidence and not args.evidence.resolve().is_relative_to(scratch):
        parser.error("evidence must stay within the project .temp")
    if args.admit_source:
        if not args.evidence or any((args.version, args.artifacts, args.output)):
            parser.error("--admit-source requires only --evidence")
        admit_source(args.admit_source, args.evidence)
        return
    if not all((args.version, args.artifacts, args.output)):
        parser.error("--version, --artifacts and --output are required for assembly")
    if not args.output.resolve().is_relative_to(scratch):
        parser.error("output must stay within the project .temp")
    evidence = load(args.evidence) if args.evidence else {
        "candidate": provenance(),
        "staging_worker": WITNESS_PRODUCER | {"manifest_sha256": WITNESS_MANIFEST_SHA256},
    }
    assemble(args.artifacts, args.version, args.output, scratch, evidence)


if __name__ == "__main__":
    main()
