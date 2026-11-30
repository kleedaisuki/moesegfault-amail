"""Exercise the complete standalone and split archive installation paths."""

from __future__ import annotations

import hashlib
import io
import os
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

from . import native_artifact as artifact


class NativeArtifactTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(dir=artifact.ROOT / ".temp")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def publish(self, rid: str, *, split: bool) -> Path:
        directory = self.root / rid / "publish with spaces"
        directory.mkdir(parents=True)
        names = artifact.executable_names(rid, "split" if split else "standalone")
        for name in names:
            (directory / name).write_bytes(("checked " + name).encode())
        (directory / "amail.pdb").write_bytes(b"not a runtime dependency")
        return directory

    def checksum(self, archive: Path) -> None:
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        archive.with_name(archive.name + ".sha256").write_text(f"{digest}  {archive.name}\n", encoding="ascii")

    def test_split_round_trip_keeps_both_original_executables_on_all_targets(self) -> None:
        for rid in artifact.ASSETS:
            with self.subTest(rid=rid):
                publish = self.publish(rid, split=True)
                staged, assets, installed = (publish.parent / name for name in ("staged", "assets", "installed"))
                artifact.stage(rid, publish, staged, layout="split")
                names = artifact.executable_names(rid, "split")
                self.assertEqual({path.name for path in staged.iterdir()}, set(names))
                artifact.package(rid, "0.4.1", staged, assets, layout="split")
                self.assertIn("-split-", artifact.archive_name(rid, "0.4.1", "split"))
                artifact.install(rid, "0.4.1", assets, installed, layout="split")
                self.assertEqual({path.name for path in installed.iterdir()}, set(names))
                for name in names:
                    self.assertEqual((installed / name).read_bytes(), (publish / name).read_bytes())
                    self.assertEqual(stat.S_IMODE((installed / name).stat().st_mode), 0o755)

    def test_default_standalone_layout_and_cli_remain_unchanged(self) -> None:
        helper = artifact.ROOT / "infra/rewrite/native_artifact.py"
        for rid in ("linux-x64", "win-x64"):
            with self.subTest(rid=rid):
                publish = self.publish(rid, split=False)
                staged, assets, installed = (publish.parent / name for name in ("staged", "assets", "installed"))
                commands = (("stage", rid, publish, staged), ("package", rid, "0.4.1", staged, assets),
                            ("install", rid, "0.4.1", assets, installed))
                for arguments in commands:
                    subprocess.run([sys.executable, helper, *arguments], check=True, timeout=15)
                self.assertEqual(artifact.archive_name(rid, "0.4.1"), f"amail-v0.4.1-{artifact.ASSETS[rid][0]}")
                name, = artifact.executable_names(rid)
                self.assertEqual({path.name for path in installed.iterdir()}, {name})
                self.assertEqual((installed / name).read_bytes(), (publish / name).read_bytes())

    def test_split_packaging_ignores_builder_times_and_permissions(self) -> None:
        for rid in ("linux-x64", "win-x64"):
            with self.subTest(rid=rid):
                publish = self.publish(rid, split=True)
                staged, first, second = (publish.parent / name for name in ("staged", "first", "second"))
                artifact.stage(rid, publish, staged, layout="split")
                artifact.package(rid, "0.4.1", staged, first, layout="split")
                for binary in staged.iterdir():
                    os.utime(binary, (1234567890, 1234567890))
                    binary.chmod(0o700)
                artifact.package(rid, "0.4.1", staged, second, layout="split")
                name = artifact.archive_name(rid, "0.4.1", "split")
                self.assertEqual((first / name).read_bytes(), (second / name).read_bytes())

    def test_wrong_or_incomplete_layout_never_creates_a_stage_or_archive(self) -> None:
        rid = "linux-x64"
        publish = self.publish(rid, split=False)
        staged, assets = (publish.parent / name for name in ("staged", "assets"))
        with self.assertRaisesRegex(ValueError, "missing native executable"):
            artifact.stage(rid, publish, staged, layout="split")
        self.assertFalse(staged.exists())
        (publish / "amaild").write_bytes(b"daemon")
        artifact.stage(rid, publish, staged, layout="split")
        with self.assertRaisesRegex(ValueError, "unexpected native runtime files"):
            artifact.package(rid, "0.4.1", staged, assets)
        self.assertFalse(assets.exists())
        (staged / "amaild").unlink()
        (staged / "amaild").symlink_to(staged / "amail")
        with self.assertRaisesRegex(ValueError, "verified native executable"):
            artifact.package(rid, "0.4.1", staged, assets, layout="split")
        self.assertFalse(assets.exists())

    def test_split_install_rejects_bad_checksum_before_creating_output(self) -> None:
        rid = "linux-x64"
        publish = self.publish(rid, split=True)
        staged, assets, installed = (publish.parent / name for name in ("staged", "assets", "installed"))
        artifact.stage(rid, publish, staged, layout="split")
        artifact.package(rid, "0.4.1", staged, assets, layout="split")
        archive = assets / artifact.archive_name(rid, "0.4.1", "split")
        with archive.open("ab") as payload:
            payload.write(b"changed")
        with self.assertRaisesRegex(ValueError, "producer checksum"):
            artifact.install(rid, "0.4.1", assets, installed, layout="split")
        self.assertFalse(installed.exists())

    def test_split_install_requires_exact_regular_archive_members(self) -> None:
        for rid in ("linux-x64", "win-x64"):
            for alteration in ("missing", "extra", "duplicate", "symlink"):
                with self.subTest(rid=rid, alteration=alteration):
                    assets = self.root / f"{rid}-{alteration}"
                    assets.mkdir()
                    archive = assets / artifact.archive_name(rid, "0.4.1", "split")
                    names = [*artifact.executable_names(rid, "split"), "README.md", "LICENSE"]
                    if alteration == "missing":
                        names.pop(1)
                    elif alteration == "extra":
                        names.append("../external")
                    elif alteration == "duplicate":
                        names.append(names[0])
                    if rid == "win-x64":
                        self.zip_fixture(archive, names, symlink=alteration == "symlink")
                    else:
                        self.tar_fixture(archive, names, symlink=alteration == "symlink")
                    self.checksum(archive)
                    installed = assets / "installed"
                    with self.assertRaisesRegex(ValueError, "exact regular file set"):
                        artifact.install(rid, "0.4.1", assets, installed, layout="split")
                    self.assertFalse(installed.exists())

    @staticmethod
    def tar_fixture(archive: Path, names: list[str], *, symlink: bool) -> None:
        with tarfile.open(archive, "w:gz") as payload:
            for index, name in enumerate(names):
                member = tarfile.TarInfo(name)
                if symlink and index == 1:
                    member.type = tarfile.SYMTYPE
                    member.linkname = names[0]
                    payload.addfile(member)
                else:
                    member.size = 3
                    payload.addfile(member, io.BytesIO(b"exe"))

    @staticmethod
    def zip_fixture(archive: Path, names: list[str], *, symlink: bool) -> None:
        with zipfile.ZipFile(archive, "w") as payload:
            for index, name in enumerate(names):
                member = zipfile.ZipInfo(name)
                member.create_system = 3
                member.external_attr = (stat.S_IFLNK if symlink and index == 1 else stat.S_IFREG) << 16
                payload.writestr(member, b"exe")


if __name__ == "__main__":
    unittest.main()
