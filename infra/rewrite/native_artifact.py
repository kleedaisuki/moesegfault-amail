"""Stage and archive one executable with the existing amail release layout."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import re
import shutil
import tarfile
import zipfile

from reference import ASSETS, ROOT


def archive_name(rid: str, version: str) -> str:
    if re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", version) is None:
        raise ValueError(f"invalid stable release version: {version!r}")
    return f"amail-v{version}-{ASSETS[rid][0]}"


def stage(rid: str, publish: Path, output: Path) -> None:
    executable = "amail.exe" if rid == "win-x64" else "amail"
    binary = publish / executable
    if not binary.is_file() or binary.is_symlink():
        raise ValueError(f"missing native executable: {binary}")
    output.mkdir(parents=True, exist_ok=False)
    staged = output / executable
    shutil.copy2(binary, staged)
    staged.chmod(0o755)
    # The CI executes this directory without any adjacent SQLite/managed library.


def package(rid: str, version: str, staged: Path, assets: Path) -> None:
    archive = assets / archive_name(rid, version)
    executable = "amail.exe" if rid == "win-x64" else "amail"
    if {path.name for path in staged.iterdir()} != {executable}:
        raise ValueError("unexpected native runtime file next to the verified executable")
    binary = staged / executable
    if binary.is_symlink() or not binary.is_file():
        raise ValueError("verified native executable is missing")
    assets.mkdir(parents=True, exist_ok=True)
    members = ((binary, executable), (ROOT / "README.md", "README.md"), (ROOT / "LICENSE", "LICENSE"))
    if rid == "win-x64":
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as payload:
            for source, name in members:
                payload.write(source, name)
    else:
        with tarfile.open(archive, "w:gz") as payload:
            for source, name in members:
                payload.add(source, arcname=name, recursive=False)
    with archive.open("rb") as payload:
        digest = hashlib.file_digest(payload, "sha256").hexdigest()
    (assets / f"{archive.name}.sha256").write_bytes(f"{digest}  {archive.name}\n".encode("ascii"))


def install(rid: str, version: str, assets: Path, output: Path) -> None:
    """Restore only the verified executable, accepting either checksum line ending."""
    executable = "amail.exe" if rid == "win-x64" else "amail"
    archive = assets / archive_name(rid, version)
    checksum = archive.with_name(archive.name + ".sha256")
    if (archive.is_symlink() or not archive.is_file() or archive.stat().st_size > 128 * 1024 * 1024
            or checksum.is_symlink() or not checksum.is_file() or checksum.stat().st_size > 256):
        raise ValueError("native package or checksum is missing or oversized")
    with archive.open("rb") as payload:
        digest = hashlib.file_digest(payload, "sha256").hexdigest()
    if checksum.read_text(encoding="ascii").splitlines() != [f"{digest}  {archive.name}"]:
        raise ValueError("native archive does not match its producer checksum")
    output.mkdir(parents=True, exist_ok=False)
    binary = output / executable
    if rid == "win-x64":
        with zipfile.ZipFile(archive) as payload:
            binary.write_bytes(payload.read(executable))
    else:
        with tarfile.open(archive, "r:gz") as payload:
            entry = payload.getmember(executable)
            data = payload.extractfile(entry) if entry.isfile() else None
            if data is None:
                raise ValueError("native executable is not a regular tar entry")
            with data, binary.open("wb") as target:
                shutil.copyfileobj(data, target)
    binary.chmod(0o755)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    tasks = parser.add_subparsers(dest="task", required=True)
    staging = tasks.add_parser("stage")
    staging.add_argument("rid", choices=ASSETS)
    staging.add_argument("publish", type=Path)
    staging.add_argument("output", type=Path)
    packaging = tasks.add_parser("package")
    packaging.add_argument("rid", choices=ASSETS)
    packaging.add_argument("version")
    packaging.add_argument("staged", type=Path)
    packaging.add_argument("assets", type=Path)
    installing = tasks.add_parser("install")
    installing.add_argument("rid", choices=ASSETS)
    installing.add_argument("version")
    installing.add_argument("assets", type=Path)
    installing.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.task != "stage":
        try:
            archive_name(args.rid, args.version)
        except ValueError as error:
            parser.error(str(error))
    if args.task == "stage":
        stage(args.rid, args.publish, args.output)
    elif args.task == "package":
        package(args.rid, args.version, args.staged, args.assets)
    else:
        install(args.rid, args.version, args.assets, args.output)


if __name__ == "__main__":
    main()
