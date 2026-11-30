"""Build the locked legacy SQLite amalgamation as a Native AOT static library."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import platform
import subprocess
import sys
import tarfile
from urllib.request import urlopen

VERSION = "0.30.1"
ARCHIVE = f"libsqlite3-sys-{VERSION}.crate"
URL = f"https://static.crates.io/crates/libsqlite3-sys/{ARCHIVE}"
SHA256 = "2e99fb7a497b1e3339bc746195567ed8d3e24945ecd636e3619d20b9de9e9149"
TARGETS = {
    "linux-x64": ("Linux", "x64"),
    "linux-arm64": ("Linux", "arm64"),
    "osx-x64": ("Darwin", "x64"),
    "osx-arm64": ("Darwin", "arm64"),
    "win-x64": ("Windows", "x64"),
}
DEFINES = (
    "SQLITE_CORE", "SQLITE_DEFAULT_FOREIGN_KEYS=1", "SQLITE_ENABLE_API_ARMOR",
    "SQLITE_ENABLE_COLUMN_METADATA", "SQLITE_ENABLE_DBSTAT_VTAB", "SQLITE_ENABLE_FTS3",
    "SQLITE_ENABLE_FTS3_PARENTHESIS", "SQLITE_ENABLE_FTS5", "SQLITE_ENABLE_JSON1",
    "SQLITE_ENABLE_LOAD_EXTENSION=1", "SQLITE_ENABLE_MEMORY_MANAGEMENT",
    "SQLITE_ENABLE_RTREE", "SQLITE_ENABLE_STAT4", "SQLITE_SOUNDEX", "SQLITE_THREADSAFE=1",
    "SQLITE_USE_URI", "HAVE_USLEEP=1", "HAVE_ISNAN", "_POSIX_THREAD_SAFE_FUNCTIONS",
)


def fetch_amalgamation(output: Path) -> Path:
    archive = output / ARCHIVE
    if not archive.exists():
        with urlopen(URL, timeout=30) as response:
            contents = response.read(8 * 1024 * 1024 + 1)
        if len(contents) > 8 * 1024 * 1024 or hashlib.sha256(contents).hexdigest() != SHA256:
            raise RuntimeError("legacy SQLite archive digest mismatch")
        archive.write_bytes(contents)
    elif hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise RuntimeError("cached legacy SQLite archive digest mismatch")

    source = output / "sqlite3.c"
    with tarfile.open(archive, "r:gz") as compressed:
        member = compressed.extractfile(f"libsqlite3-sys-{VERSION}/sqlite3/sqlite3.c")
        if member is None:
            raise RuntimeError("SQLite archive missing amalgamation")
        with member:
            source.write_bytes(member.read())
    return source


def build(rid: str, output: Path) -> Path:
    target_os, target_arch = TARGETS[rid]
    host_machine = platform.machine().lower()
    host_arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(host_machine)
    if platform.system() != target_os or host_arch != target_arch:
        raise RuntimeError(f"{rid} requires a native {target_os} {target_arch} build agent")
    output.mkdir(parents=True, exist_ok=True)
    source = fetch_amalgamation(output)
    if target_os == "Windows":
        obj = output / "sqlite3.obj"
        library = output / "e_sqlite3.lib"
        subprocess.run(["cl", "/nologo", "/c", "/O2", "/MT", f"/Fo{obj}",
                        *["/D" + name for name in DEFINES], str(source)],
                       cwd=output, check=True, stdout=sys.stderr)
        subprocess.run(["lib", "/nologo", f"/out:{library}", str(obj)],
                       cwd=output, check=True, stdout=sys.stderr)
    else:
        obj = output / "sqlite3.o"
        library = output / "libe_sqlite3.a"
        # The archive is private to the executable. Hidden visibility also prevents newer
        # assemblers emitting interposable GOT relocations that older linkers mis-relax (PR32991).
        subprocess.run(["cc", "-c", "-O2", "-fPIC", "-fvisibility=hidden", *["-D" + name for name in DEFINES],
                        str(source), "-o", str(obj)], cwd=output, check=True, stdout=sys.stderr)
        subprocess.run(["ar", "rcs", str(library), str(obj)], cwd=output, check=True, stdout=sys.stderr)
    return library


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rid", required=True, choices=TARGETS)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    print(build(args.rid, args.out.resolve()), flush=True)


if __name__ == "__main__":
    main()
