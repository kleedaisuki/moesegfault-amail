"""Exercise exact macOS archive promotion without running a macOS binary."""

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
import reuse_macos_release as reuse


class MacosReleaseReuseTest(unittest.TestCase):
    def test_record_covers_both_complete_original_layouts(self) -> None:
        value = reuse.load_record()
        self.assertEqual(value["producer"]["run_id"], 46527331263)
        self.assertEqual(len(value["archives"]), 4)
        self.assertEqual(sum(len(row["executables"]) for row in value["archives"].values()), 6)
        reuse.require_closure(value, "HEAD")
        with (patch.object(reuse.subprocess, "check_output", return_value="native/amail/Program.cs\n"),
              self.assertRaisesRegex(ValueError, "inputs changed")):
            reuse.require_closure(value, "HEAD")

    def test_original_attempt_and_required_steps_are_not_interchangeable(self) -> None:
        value = reuse.load_record()
        producer = value["producer"]
        run = {"id": producer["run_id"], "head_sha": producer["source_sha"], "head_branch": "codex/runtime-rewrite",
               "event": "workflow_dispatch", "path": ".github/workflows/release.yml", "run_attempt": 1,
               "status": "completed", "conclusion": "success"}
        jobs = {"total_count": 2, "jobs": [{"name": f"Build {target}-apple-darwin", "status": "completed",
                 "conclusion": "success", "steps": [{"name": name, "conclusion": "success"} for name in reuse.STEPS]}
                 for target in ("aarch64", "x86_64")]}
        artifacts = [{"id": row["artifact_id"], "name": row["artifact_name"], "expired": False,
                      "digest": row["artifact_digest"], "workflow_run": {"id": producer["run_id"], "head_sha": producer["source_sha"]}}
                     for row in value["archives"].values()]
        with patch.object(reuse, "github", side_effect=[run, jobs, *artifacts]):
            reuse.require_original(value)
        changed = deepcopy(jobs)
        changed["jobs"][0]["steps"][0]["conclusion"] = "skipped"
        with patch.object(reuse, "github", side_effect=[run, changed]), self.assertRaisesRegex(ValueError, "did not pass"):
            reuse.require_original(value)
        with patch.object(reuse, "github", return_value=run | {"run_attempt": 2}), self.assertRaisesRegex(ValueError, "first rehearsal"):
            reuse.require_original(value)
        altered = deepcopy(artifacts)
        altered[0]["digest"] = "sha256:" + "0" * 64
        with patch.object(reuse, "github", side_effect=[run, jobs, *altered]), self.assertRaisesRegex(ValueError, "metadata changed"):
            reuse.require_original(value)

    def test_tag_context_keeps_main_ancestry_and_first_attempt(self) -> None:
        value = reuse.load_record()
        sha = "b" * 40
        environment = {"GITHUB_REPOSITORY": "kleedaisuki/moesegfault-amail", "GITHUB_EVENT_NAME": "push",
                       "GITHUB_REF": "refs/tags/v0.4.1", "GITHUB_SHA": sha, "GITHUB_RUN_ATTEMPT": "1"}
        with patch.dict(os.environ, environment, clear=True), patch.object(reuse.subprocess, "check_output", return_value=sha):
            with patch.object(reuse.subprocess, "run") as ancestry:
                self.assertEqual(reuse.require_context(value), sha)
                self.assertEqual(ancestry.call_count, 2)
                self.assertEqual(ancestry.call_args_list[0].args[0], ["git", "merge-base", "--is-ancestor", sha, "origin/main"])
            with (patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch"}),
                  self.assertRaisesRegex(ValueError, "trusted v0.4.1 tag")):
                reuse.require_context(value)

    def test_restore_checks_container_archive_members_and_executable_bytes(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / ".temp") as folder:
            root = Path(folder)
            name = "amail-v0.4.1-split-aarch64-apple-darwin.tar.gz"
            archive = root / name
            with tarfile.open(archive, "w:gz") as payload:
                for member, content in {"amail": b"client", "amaild": b"daemon", "README.md": b"readme", "LICENSE": b"license"}.items():
                    info = tarfile.TarInfo(member)
                    info.size, info.mode = len(content), 0o755
                    payload.addfile(info, io.BytesIO(content))
            container = io.BytesIO()
            with zipfile.ZipFile(container, "w") as payload:
                payload.writestr(name, archive.read_bytes())
            row: dict[str, Any] = {"artifact_id": 1, "artifact_digest": "sha256:" + hashlib.sha256(container.getvalue()).hexdigest(),
                                  "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                                  "executables": {"amail": hashlib.sha256(b"client").hexdigest(),
                                                  "amaild": hashlib.sha256(b"daemon").hexdigest()}}
            value = {"archives": {name: row}}
            def download(*args: Any, **kwargs: Any) -> None:
                kwargs["stdout"].write(container.getvalue())
            with patch.object(reuse.subprocess, "run", side_effect=download), patch.dict(os.environ, {"GITHUB_RUN_ID": "42"}):
                reuse.restore(value, root / "restored", root / "proof.json", "b" * 40)
                self.assertEqual((root / "restored" / name).read_bytes(), archive.read_bytes())
                self.assertEqual(json.loads((root / "proof.json").read_text())["originals"], value)
                altered = deepcopy(value)
                altered["archives"][name]["artifact_digest"] = "sha256:" + "0" * 64
                with self.assertRaisesRegex(ValueError, "container digest changed"):
                    reuse.restore(altered, root / "bad-container", root / "bad.json", "b" * 40)
            reuse.verify_archive(archive, row)
            altered_row = deepcopy(row)
            altered_row["executables"]["amaild"] = "0" * 64
            with self.assertRaisesRegex(ValueError, "executable bytes changed"):
                reuse.verify_archive(archive, altered_row)
            archive.write_bytes(archive.read_bytes() + b"changed")
            with self.assertRaisesRegex(ValueError, "archive bytes changed"):
                reuse.verify_archive(archive, row)


if __name__ == "__main__":
    unittest.main()
