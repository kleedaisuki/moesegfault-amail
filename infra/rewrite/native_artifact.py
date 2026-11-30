"""Stage and archive one executable with the existing amail release layout."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import shutil
import tarfile
import zipfile

from reference import ASSETS, ROOT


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
    executable = "amail.exe" if rid == "win-x64" else "amail"
    if {path.name for path in staged.iterdir()} != {executable}:
        raise ValueError("unexpected native runtime file next to the verified executable")
    binary = staged / executable
    if binary.is_symlink() or not binary.is_file():
        raise ValueError("verified native executable is missing")
    assets.mkdir(parents=True, exist_ok=True)
    archive = assets / f"amail-v{version}-{ASSETS[rid][0]}"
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
    (assets / f"{archive.name}.sha256").write_text(f"{digest}  {archive.name}\n", encoding="ascii")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    tasks = parser.add_subparsers(dest="task", required=True)
    staging = tasks.add_parser("stage")
    staging.add_argument("rid", choices=ASSETS)
    staging.add_argument("publish", type=Path)
    staging.add_argument("output", type=Path)
    packaging = tasks.add_parser("package")
    packaging.add_argument("rid", choices=ASSETS)
    packaging.add_argument("version", choices=("0.4.0",))  # v0.4.0 wire parity candidate, not a published tag.
    packaging.add_argument("staged", type=Path)
    packaging.add_argument("assets", type=Path)
    args = parser.parse_args()
    if args.task == "stage":
        stage(args.rid, args.publish, args.output)
    else:
        package(args.rid, args.version, args.staged, args.assets)


if __name__ == "__main__":
    main()
