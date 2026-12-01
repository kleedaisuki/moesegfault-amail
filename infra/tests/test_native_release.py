"""Exercise Native AOT release selection, recovery, and production admission."""

from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "infra/release"))

import check_ts_production as production
import verify_published_assets as published
from recover_bundle import validate
from select_runtime import DEVICE_JOB, native_matrix, select
from verify_published_assets import TARGETS, AssetError, expected_names, verify

SOURCE = "a" * 40
DEPLOYMENT = "00000000-0000-0000-0000-000000000001"
VERSION = "00000000-0000-0000-0000-000000000002"
JS = b"export default {}"


class NativeReleaseTest(unittest.TestCase):
    def setUp(self) -> None:
        (ROOT / ".temp").mkdir(exist_ok=True)

    def test_published_version_stays_rust_except_explicit_preview(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / ".temp") as folder:
            root = Path(folder)
            fixture(root, "0.4.0")
            cargo = root / "legacy/crates/amail/Cargo.toml"
            cargo.parent.mkdir(parents=True)
            cargo.write_text('[package]\nversion = "0.4.0"\n', encoding="utf-8")
            self.assertEqual(select(root), ("0.4.0", False))
            self.assertEqual(select(root, preview_native_aot=True), ("0.4.0", True))

    def test_future_release_selects_all_five_exact_asset_targets(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / ".temp") as folder:
            root = Path(folder)
            cli = fixture(root, "0.10.0")
            self.assertEqual(select(root), ("0.10.0", True))
            cli.write_text('    internal const string Version = "0.4.0";\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "versions must agree"):
                select(root)
        self.assertEqual({row["target"] for row in native_matrix()["include"]}, {name for name, _ in TARGETS})
        self.assertEqual({row["rid"] for row in native_matrix()["include"]},
                         {"linux-x64", "linux-arm64", "win-x64", "osx-arm64", "osx-x64"})
        self.assertEqual(native_matrix(macos_arm64_only=True)["include"],
                         [{"os": "macos-15", "target": "aarch64-apple-darwin", "rid": "osx-arm64"}])

    def test_future_version_round_trips_through_candidate_packager(self) -> None:
        helper = ROOT / "infra/rewrite/native_artifact.py"
        with tempfile.TemporaryDirectory(dir=ROOT / ".temp") as directory:
            root = Path(directory)
            staged, assets, installed = (root / name for name in ("staged", "assets", "installed"))
            staged.mkdir()
            (staged / "amail").write_bytes(b"verified binary bytes")
            subprocess.run([sys.executable, helper, "package", "linux-x64", "0.4.1", staged, assets],
                           check=True, timeout=15)
            self.assertTrue((assets / "amail-v0.4.1-x86_64-unknown-linux-gnu.tar.gz").is_file())
            subprocess.run([sys.executable, helper, "install", "linux-x64", "0.4.1", assets, installed],
                           check=True, timeout=15)
            self.assertEqual((installed / "amail").read_bytes(), (staged / "amail").read_bytes())

    def test_published_native_bundle_requires_both_layouts(self) -> None:
        legacy = expected_names("v0.4.0")
        self.assertEqual(len(legacy), 6)
        tag = "v0.4.1"
        split = {f"amail-{tag}-split-{target}{suffix}" for target, suffix in TARGETS}
        standalone = expected_names(tag, standalone_preview=True)
        self.assertEqual(expected_names(tag), standalone | split)

        with tempfile.TemporaryDirectory(dir=ROOT / ".temp") as folder:
            directory = Path(folder)
            manifest = directory / "SHA256SUMS"
            for name in sorted(standalone | split):
                (directory / name).write_bytes(name.encode("ascii"))
            manifest.write_text("".join(f"{hashlib.sha256(name.encode('ascii')).hexdigest()}  {name}\n"
                                        for name in sorted(standalone | split)), encoding="ascii")
            self.assertEqual(verify(directory, tag, trusted_manifest=manifest), 11)
            victim = min(split)
            (directory / victim).write_bytes(b"not the checked pair")
            with self.assertRaisesRegex(AssetError, "hash mismatch"):
                verify(directory, tag, trusted_manifest=manifest)
            for name in split:
                (directory / name).unlink()
            manifest.write_text("".join(line for line in manifest.read_text(encoding="ascii").splitlines(True)
                                        if line.split()[1] in standalone), encoding="ascii")
            with self.assertRaisesRegex(AssetError, "asset names differ"):
                verify(directory, tag, trusted_manifest=manifest)
            self.assertEqual(verify(directory, tag, trusted_manifest=manifest, standalone_preview=True), 6)

    def test_promoted_macos_requires_exact_original_digest_and_its_own_attestation(self) -> None:
        tag = "v0.4.1"
        names = expected_names(tag)
        mac_names = {name for name in names if name.endswith("-apple-darwin.tar.gz")}
        with tempfile.TemporaryDirectory(dir=ROOT / ".temp") as folder:
            root = Path(folder)
            directory = root / "assets"
            directory.mkdir()
            checksums = {}
            for name in names:
                body = name.encode("ascii")
                (directory / name).write_bytes(body)
                checksums[name] = hashlib.sha256(body).hexdigest()
            record = root / "promotion.json"
            record.write_text(json.dumps({
                "schema": "amail-macos-release-reuse/v1", "version": "0.4.1",
                "archives": {name: {"sha256": checksums[name]} for name in mac_names},
            }), encoding="utf-8")
            manifest = directory / "SHA256SUMS"

            def write_manifest() -> None:
                manifest.write_text("".join(f"{digest}  {name}\n" for name, digest in checksums.items()),
                                    encoding="ascii")

            write_manifest()
            with patch.object(published, "MACOS_PROMOTION_RECORD", record), patch.object(
                published.subprocess, "run", return_value=subprocess.CompletedProcess([], 0),
            ) as attestation:
                self.assertEqual(verify(directory, tag, repository="owner/repo", source_digest=SOURCE), 11)
                predicate_by_archive = {}
                for request in attestation.call_args_list:
                    flags = request.args[0]
                    name = Path(flags[3]).name
                    self.assertIn(f"refs/tags/{tag}", flags)
                    self.assertIn(SOURCE, flags)
                    if "--predicate-type" in flags:
                        predicate_by_archive[name] = flags[-1]
                self.assertEqual(predicate_by_archive,
                                 dict.fromkeys(mac_names, published.MACOS_PROMOTION_PREDICATE))
                changed = min(mac_names)
                (directory / changed).write_bytes(b"replaced")
                checksums[changed] = hashlib.sha256(b"replaced").hexdigest()
                write_manifest()
                attestation.reset_mock()
                with self.assertRaisesRegex(AssetError, "differs from the reviewed promotion"):
                    verify(directory, tag, repository="owner/repo", source_digest=SOURCE)
                attestation.assert_not_called()
        self.assertEqual(published.promoted_macos_digests("v0.4.2", expected_names("v0.4.2")), {})

    def test_native_recovery_requires_original_same_tag_staging_journey(self) -> None:
        tag, repo = "v0.4.1", "owner/repo"
        run = {"id": 7, "repository": {"full_name": repo}, "head_repository": {"full_name": repo},
               "path": ".github/workflows/release.yml", "event": "push", "head_branch": tag,
               "head_sha": SOURCE, "status": "completed", "conclusion": "failure"}
        required = ["Verify release source", "Assemble and verify release bundle",
                    *(f"Build {name}" for name, _ in TARGETS)]
        jobs = [{"name": name, "status": "completed", "conclusion": "success"}
                for name in required + [DEVICE_JOB]]
        artifacts = [{"name": f"release-bundle-{tag}", "expired": False, "id": 9}]
        self.assertEqual(validate(run, jobs, artifacts, repo, tag, SOURCE, 7), 9)
        with self.assertRaisesRegex(ValueError, "bundle incomplete"):
            validate(run, jobs[:-1], artifacts, repo, tag, SOURCE, 7)
        with self.assertRaisesRegex(ValueError, "untrusted recovery run"):
            validate(run | {"event": "workflow_dispatch"}, jobs, artifacts, repo, tag, SOURCE, 7)

    def test_offline_plan_pins_production_candidate_but_is_not_a_serving_receipt(self) -> None:
        scripts = production.script_names(ROOT)
        plan = json.loads(production.PLAN.read_text(encoding="utf-8"))
        source = plan["candidate"]["source_sha"]
        receipt = {
            "schema": "amail-typescript-production/v1", "realm": "production", "source_sha": source,
            "workers": {role: {"script": script, "deployment_id": DEPLOYMENT, "version_id": VERSION,
                               "module_sha256": plan["workers"][role]["module_sha256"]}
                        for role, script in scripts.items()},
        }
        with self.assertRaisesRegex(ValueError, "invalid production TypeScript receipt"):
            production.admit(production.PLAN, scripts)
        with tempfile.TemporaryDirectory(dir=ROOT / ".temp") as folder:
            path = Path(folder) / "simulated-production-receipt.json"
            path.write_text(json.dumps(receipt), encoding="utf-8")
            candidate, workers = production.admit(path, scripts)
            production.require_planned_bytes(production.PLAN, candidate, scripts, workers)
            with self.assertRaisesRegex(ValueError, "does not identify"):
                production.require_planned_bytes(production.PLAN, SOURCE, scripts, workers)
            receipt["workers"]["api"]["module_sha256"] = hashlib.sha256(JS).hexdigest()
            path.write_text(json.dumps(receipt), encoding="utf-8")
            candidate, workers = production.admit(path, scripts)
            with self.assertRaisesRegex(ValueError, "module differs"):
                production.require_planned_bytes(production.PLAN, candidate, scripts, workers)

    def test_v041_recovery_keeps_tagged_run_identity_when_macos_originals_were_promoted(self) -> None:
        tag, repo = "v0.4.1", "owner/repo"
        run = {"id": 7, "repository": {"full_name": repo}, "head_repository": {"full_name": repo},
               "path": ".github/workflows/release.yml", "event": "push", "head_branch": tag,
               "head_sha": SOURCE, "status": "completed", "conclusion": "failure"}
        names = ["Verify release source", "Assemble and verify release bundle", DEVICE_JOB,
                 "Restore reviewed macOS release archives",
                 *(f"Build {target}" for target, _ in TARGETS if not target.endswith("-apple-darwin"))]
        jobs = [{"name": name, "status": "completed", "conclusion": "success"} for name in names]
        artifacts = [{"name": f"release-bundle-{tag}", "expired": False, "id": 9}]
        self.assertEqual(validate(run, jobs, artifacts, repo, tag, SOURCE, 7), 9)
        failed = [job | {"conclusion": "failure"} if job["name"] == names[3] else job for job in jobs]
        with self.assertRaisesRegex(ValueError, "bundle incomplete"):
            validate(run, failed, artifacts, repo, tag, SOURCE, 7)
        with self.assertRaisesRegex(ValueError, "untrusted recovery run"):
            validate(run | {"event": "workflow_dispatch", "conclusion": "success"}, jobs, artifacts, repo, tag, SOURCE, 7)

    def test_production_rejects_staging_receipt_split_traffic_or_changed_bytes(self) -> None:
        scripts = production.script_names(ROOT)
        self.assertEqual(set(scripts), {"api", "maintenance", "ingress", "events", "trace-sink"})
        receipt = {"schema": "amail-typescript-production/v1", "realm": "production", "source_sha": SOURCE,
                   "workers": {role: {"script": script, "deployment_id": DEPLOYMENT, "version_id": VERSION,
                                      "module_sha256": hashlib.sha256(JS).hexdigest()}
                               for role, script in scripts.items()}}
        with tempfile.TemporaryDirectory(dir=ROOT / ".temp") as folder:
            path = Path(folder) / "typescript-production.json"
            with self.assertRaisesRegex(ValueError, "no separately admitted production TypeScript receipt"):
                production.admit(path, scripts)
            path.write_text(json.dumps(receipt | {"realm": "staging"}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "does not cover the runtime"):
                production.admit(path, scripts)
            path.write_text(json.dumps(receipt), encoding="utf-8")
            source, workers = production.admit(path, scripts)
            self.assertEqual(source, SOURCE)

        def provider(path: str, percentage: int = 100, code: bytes = JS) -> dict[str, Any]:
            if "/deployments?" in path:
                return {"deployments": [{"id": DEPLOYMENT, "strategy": "percentage",
                                         "versions": [{"version_id": VERSION, "percentage": percentage}]}]}
            role = next(role for role, script in scripts.items() if f"/{script}/" in path)
            name = f"{role}.mjs"
            return {"id": VERSION, "main_module": name,
                    "modules": [{"name": name, "content_type": "application/javascript+module",
                                 "content_base64": base64.b64encode(code).decode("ascii")}]}

        production.verify_live(scripts, workers, provider)
        with self.assertRaisesRegex(ValueError, "serving_single_version_unverified"):
            production.verify_live(scripts, workers, lambda path: provider(path, 50))
        with self.assertRaisesRegex(ValueError, "module bytes differ"):
            production.verify_live(scripts, workers, lambda path: provider(path, code=b"altered"))


def fixture(root: Path, version: str) -> Path:
    (root / "site").mkdir()
    (root / "site/package.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    (root / "native/amail").mkdir(parents=True)
    (root / "native/amail/amail.csproj").write_text(
        f"<Project><PropertyGroup><Version>{version}</Version></PropertyGroup></Project>", encoding="utf-8")
    cli = root / "native/amail/Program.cs"
    cli.write_text(f'    internal const string Version = "{version}";\n', encoding="utf-8")
    return cli


if __name__ == "__main__":
    unittest.main()
