"""Stage checked Native AOT executables without changing the standalone layout."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import re
import shutil
import stat
import tarfile
import zipfile
from pathlib import Path
from typing import Literal

if __package__:
    from .reference import ASSETS, ROOT
else:
    from reference import ASSETS, ROOT

Layout = Literal["standalone", "split"]


def executable_names(rid: str, layout: Layout = "standalone") -> tuple[str, ...]:
    if layout not in ("standalone", "split"):
        raise ValueError(f"unknown native layout: {layout!r}")
    ASSETS[rid]
    suffix = ".exe" if rid == "win-x64" else ""
    names = ("amail", "amaild") if layout == "split" else ("amail",)
    return tuple(name + suffix for name in names)


def archive_name(rid: str, version: str, layout: Layout = "standalone") -> str:
    if re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", version) is None:
        raise ValueError(f"invalid stable release version: {version!r}")
    executable_names(rid, layout)
    variant = "split-" if layout == "split" else ""
    return f"amail-v{version}-{variant}{ASSETS[rid][0]}"


def stage(rid: str, publish: Path, output: Path, *, layout: Layout = "standalone") -> None:
    names = executable_names(rid, layout)
    for name in names:
        binary = publish / name
        if not binary.is_file() or binary.is_symlink():
            raise ValueError(f"missing native executable: {binary}")
    output.mkdir(parents=True, exist_ok=False)
    for name in names:
        staged = output / name
        shutil.copy2(publish / name, staged)
        staged.chmod(0o755)
    # CI runs exactly this directory, without adjacent managed or SQLite libraries.


def package(rid: str, version: str, staged: Path, assets: Path, *, layout: Layout = "standalone") -> None:
    archive = assets / archive_name(rid, version, layout)
    names = executable_names(rid, layout)
    if {path.name for path in staged.iterdir()} != set(names):
        raise ValueError("unexpected native runtime files next to the verified executable")
    for name in names:
        if (staged / name).is_symlink() or not (staged / name).is_file():
            raise ValueError("verified native executable is missing")
    assets.mkdir(parents=True, exist_ok=True)
    members = (*((staged / name, name) for name in names),
               (ROOT / "README.md", "README.md"), (ROOT / "LICENSE", "LICENSE"))
    if layout == "split":
        package_split(rid, archive, members, names)
    elif rid == "win-x64":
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


def package_split(rid: str, archive: Path, members: tuple[tuple[Path, str], ...], names: tuple[str, ...]) -> None:
    """Keep split archive bytes stable across extraction times and builder hosts."""
    if rid == "win-x64":
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as payload:
            for source, name in members:
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = (stat.S_IFREG | (0o755 if name in names else 0o644)) << 16
                payload.writestr(info, source.read_bytes())
        return
    with (archive.open("wb") as raw,
          gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0) as compressed,
          tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as payload):
        for source, name in members:
            info = tarfile.TarInfo(name)
            info.size = source.stat().st_size
            info.mode = 0o755 if name in names else 0o644
            with source.open("rb") as content:
                payload.addfile(info, content)


def split_members(rid: str, archive: Path, names: tuple[str, ...]) -> dict[str, bytes]:
    expected = {*names, "README.md", "LICENSE"}
    if rid == "win-x64":
        with zipfile.ZipFile(archive) as payload:
            members = payload.infolist()
            if (len(members) != len(expected) or {member.filename for member in members} != expected
                    or any(member.is_dir() or stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG)
                           or member.file_size > 128 * 1024 * 1024 for member in members)):
                raise ValueError("split native archive does not contain the exact regular file set")
            return {name: payload.read(name) for name in names}
    with tarfile.open(archive, "r:gz") as payload:
        members = payload.getmembers()
        if (len(members) != len(expected) or {member.name for member in members} != expected
                or any(not member.isfile() or member.size > 128 * 1024 * 1024 for member in members)):
            raise ValueError("split native archive does not contain the exact regular file set")
        result: dict[str, bytes] = {}
        for name in names:
            content = payload.extractfile(name)
            assert content is not None
            with content:
                result[name] = content.read()
        return result


def install(rid: str, version: str, assets: Path, output: Path, *, layout: Layout = "standalone") -> None:
    """Restore the checked executable set, accepting either checksum line ending."""
    names = executable_names(rid, layout)
    executable = names[0]
    archive = assets / archive_name(rid, version, layout)
    checksum = archive.with_name(archive.name + ".sha256")
    if (archive.is_symlink() or not archive.is_file() or archive.stat().st_size > 128 * 1024 * 1024
            or checksum.is_symlink() or not checksum.is_file() or checksum.stat().st_size > 256):
        raise ValueError("native package or checksum is missing or oversized")
    with archive.open("rb") as payload:
        digest = hashlib.file_digest(payload, "sha256").hexdigest()
    if checksum.read_text(encoding="ascii").splitlines() != [f"{digest}  {archive.name}"]:
        raise ValueError("native archive does not match its producer checksum")
    if layout == "split":
        binaries = split_members(rid, archive, names)
        output.mkdir(parents=True, exist_ok=False)
        for name, content in binaries.items():
            binary = output / name
            binary.write_bytes(content)
            binary.chmod(0o755)
        return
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
    for task in (staging, packaging, installing):
        task.add_argument("--layout", choices=("standalone", "split"), default="standalone")
    args = parser.parse_args()
    if args.task != "stage":
        try:
            archive_name(args.rid, args.version, args.layout)
        except ValueError as error:
            parser.error(str(error))
    if args.task == "stage":
        stage(args.rid, args.publish, args.output, layout=args.layout)
    elif args.task == "package":
        package(args.rid, args.version, args.staged, args.assets, layout=args.layout)
    else:
        install(args.rid, args.version, args.assets, args.output, layout=args.layout)


if __name__ == "__main__":
    main()
