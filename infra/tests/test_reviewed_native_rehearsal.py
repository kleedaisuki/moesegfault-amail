"""Exercise the exact archived Native AOT rehearsal admission and device binding."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
import zipfile
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "infra/release"))
import reviewed_native_rehearsal as rehearsal


class ReviewedNativeRehearsalTest(unittest.TestCase):
    def test_record_matches_current_runtime_and_complete_archive_inventory(self) -> None:
        value = rehearsal.load_record()
        self.assertEqual(len(value["archives"]), 10)
        self.assertEqual(value["sources"]["primary"]["conclusion"], "failure")
        self.assertEqual(value["sources"]["arm"]["conclusion"], "success")

    def test_failed_sibling_does_not_replace_required_successful_platform_steps(self) -> None:
        value = rehearsal.load_record()
        source = value["sources"]["primary"]
        run = {"id": source["run_id"], "head_sha": source["source_sha"], "head_branch": rehearsal.BRANCH,
               "event": "workflow_dispatch", "path": ".github/workflows/release.yml", "status": "completed",
               "conclusion": "failure", "run_attempt": 1}
        jobs = [{"name": f"Build {target}", "status": "completed", "conclusion": "success",
                 "steps": [{"name": step, "conclusion": "success"} for step in rehearsal.REQUIRED_STEPS]}
                for rid, target in rehearsal.PLATFORMS.items() if rid != "osx-arm64"]
        listing = {"total_count": len(jobs), "jobs": jobs}
        with patch.object(rehearsal, "github", side_effect=[run, listing]):
            rehearsal.check_source("primary", source)
        changed = deepcopy(listing)
        changed["jobs"][0]["steps"][0]["conclusion"] = "skipped"
        with patch.object(rehearsal, "github", side_effect=[run, changed]), self.assertRaisesRegex(ValueError, "checks did not pass"):
            rehearsal.check_source("primary", source)
        with patch.object(rehearsal, "github", return_value=run | {"run_attempt": 2}), self.assertRaisesRegex(ValueError, "attempt differs"):
            rehearsal.check_source("primary", source)

    def test_original_windows_archives_extract_and_bound_receipts(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / ".temp") as temp:
            root = Path(temp)
            value = fixture(root)
            archives = root / "windows"
            archives.mkdir()
            for name in value["archives"]:
                if name.endswith("-x86_64-pc-windows-msvc.zip"):
                    (archives / name).write_bytes((root / "dist" / name).read_bytes())
            rehearsal.install_windows(value, archives, root / "standalone", root / "split")
            self.assertEqual((root / "standalone/amail.exe").read_bytes(), b"standalone win-x64")
            self.assertEqual((root / "split/amaild.exe").read_bytes(), b"daemon win-x64")
            victim = next(archives.glob("*split*.zip"))
            victim.write_bytes(victim.read_bytes() + b"changed")
            with self.assertRaisesRegex(ValueError, "archive bytes differ"):
                rehearsal.check_archives(value, archives, windows_only=True)

    def test_bundle_requires_original_bytes_and_both_real_device_receipt_hashes(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / ".temp") as temp:
            root = Path(temp)
            value = fixture(root)
            with patch.dict(os.environ, environment(), clear=False):
                standalone = receipt(root / "single.json", split=False)
                split = receipt(root / "split.json", split=True)
                rehearsal.verify_bundle(value, root / "dist", standalone, split, root / "proof.json")
                proof = json.loads((root / "proof.json").read_text())
                self.assertEqual(proof["publication"], "unpublished-rehearsal")
                self.assertEqual(proof["originals"], value)
                changed = json.loads(split.read_text()) | {"daemon_sha256": "0" * 64}
                split.write_text(json.dumps(changed))
                with self.assertRaisesRegex(ValueError, "original executable set"):
                    rehearsal.verify_bundle(value, root / "dist", standalone, split, root / "bad-proof.json")
                with self.assertRaisesRegex(ValueError, "outside the bundle"):
                    rehearsal.verify_bundle(value, root / "dist", standalone, split, root / "dist/proof.json")

    def test_wrong_realm_or_missing_cleanup_never_attests_device_success(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / ".temp") as temp, patch.dict(os.environ, environment(), clear=False):
            path = receipt(Path(temp) / "receipt.json", split=False)
            original = json.loads(path.read_text())
            for delta in ({"issuer": "https://identity.moesegfault.dev"}, {"cleanup": "incomplete"}, {"checks": []},
                          {"run_attempt": "2"}, {"source_sha": "b" * 40}):
                path.write_text(json.dumps(original | delta))
                with self.assertRaisesRegex(ValueError, "original executable set"):
                    rehearsal.verify_receipt(path, {"amail.exe": b"standalone win-x64"}, split=False)


def environment() -> dict[str, str]:
    return {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": f"refs/heads/{rehearsal.BRANCH}",
            "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": "a" * 40}


def receipt(path: Path, *, split: bool) -> Path:
    data: dict[str, Any] = {"schema": "device-staging-acceptance/v1", "outcome": "passed", "cleanup": "complete",
                          "issuer": "https://identity-staging.moesegfault.dev", "client_id": "amail-cli-staging",
                          "login": "persisted", "billing": "pending_handoff_then_cancelled", "run_id": "123",
                          "run_attempt": "1", "source_sha": "a" * 40, "checks": sorted(rehearsal.CHECKS),
                          "binary_sha256": hashlib.sha256(b"client win-x64" if split else b"standalone win-x64").hexdigest()}
    if split:
        data["daemon_sha256"] = hashlib.sha256(b"daemon win-x64").hexdigest()
    path.write_text(json.dumps(data))
    return path


def fixture(root: Path) -> dict[str, Any]:
    value: dict[str, Any] = {"version": "0.4.1", "archives": {}}
    dist = root / "dist"
    dist.mkdir()
    for rid, target in rehearsal.PLATFORMS.items():
        for split in (False, True):
            name = f"amail-v0.4.1-{'split-' if split else ''}{target}{dict(rehearsal.TARGETS)[target]}"
            binary = "amail.exe" if rid == "win-x64" else "amail"
            files = {binary: f"{'client' if split else 'standalone'} {rid}".encode(), "README.md": b"readme", "LICENSE": b"license"}
            if split:
                files["amaild.exe" if rid == "win-x64" else "amaild"] = f"daemon {rid}".encode()
            path = dist / name
            if path.suffix == ".zip":
                with zipfile.ZipFile(path, "w") as archive:
                    for entry, content in files.items():
                        archive.writestr(entry, content)
            else:
                with tarfile.open(path, "w:gz") as archive:
                    for entry, content in files.items():
                        item = tarfile.TarInfo(entry)
                        item.size, item.mode = len(content), 0o755
                        archive.addfile(item, io.BytesIO(content))
            value["archives"][name] = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    (dist / "amail-agent-skill-v0.4.1.zip").write_bytes(b"checked skill")
    sums = "".join(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n" for path in sorted(dist.iterdir()))
    (dist / "SHA256SUMS").write_text(sums)
    return value


if __name__ == "__main__":
    unittest.main()
