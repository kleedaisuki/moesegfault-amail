"""Select the release runtime without replacing any published Rust version."""

from __future__ import annotations

import argparse
import json
import re
import tomllib
from pathlib import Path
from xml.etree import ElementTree

from verify_published_assets import LAST_RUST, TARGETS


ROOT = Path(__file__).resolve().parents[2]
DEVICE_JOB = "Verify new native device login on staging"
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
NATIVE_PLATFORMS = (
    ("ubuntu-24.04", "x86_64-unknown-linux-gnu", "linux-x64"),
    ("ubuntu-24.04-arm", "aarch64-unknown-linux-gnu", "linux-arm64"),
    ("windows-latest", "x86_64-pc-windows-msvc", "win-x64"),
    ("macos-latest", "aarch64-apple-darwin", "osx-arm64"),
    ("macos-15-intel", "x86_64-apple-darwin", "osx-x64"),
)


def require_version(value: str) -> tuple[int, int, int]:
    if (match := VERSION.fullmatch(value)) is None:
        raise ValueError(f"invalid stable release version: {value!r}")
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch)


def uses_native_aot(tag: str) -> bool:
    return require_version(tag.removeprefix("v")) > LAST_RUST


def select(root: Path, *, preview_native_aot: bool = False) -> tuple[str, bool]:
    site = json.loads((root / "site/package.json").read_text(encoding="utf-8"))["version"]
    native = uses_native_aot(site) or preview_native_aot
    if native:
        project = ElementTree.parse(root / "native/amail/amail.csproj")
        versions = [node.text for node in project.findall("./PropertyGroup/Version")]
        source = (root / "native/amail/Program.cs").read_text(encoding="utf-8")
        cli = re.findall(r'^\s*internal const string Version = "([^"]+)";$', source, re.M)
        if versions != [site] or cli != [site]:
            raise ValueError("site, native project, and CLI versions must agree")
    else:
        with (root / "legacy/crates/amail/Cargo.toml").open("rb") as cargo:
            if tomllib.load(cargo)["package"]["version"] != site:
                raise ValueError("site and historical Rust CLI versions must agree")
    return site, native


def native_matrix(*, macos_arm64_only: bool = False) -> dict[str, list[dict[str, str]]]:
    rows = [{"os": runner, "target": target, "rid": rid}
            for runner, target, rid in NATIVE_PLATFORMS]
    if len(rows) != len(TARGETS) or {row["target"] for row in rows} != {name for name, _ in TARGETS}:
        raise ValueError("native release matrix differs from the public download contract")
    if macos_arm64_only:
        rows = [row | {"os": "macos-15"} for row in rows if row["rid"] == "osx-arm64"]
    return {"include": rows}


def worker_versions(root: Path) -> tuple[str, str]:
    source = (root / "workers/ts/src/api.ts").read_text(encoding="utf-8")
    service = re.findall(r'^const serviceVersion = "([^"]+)";$', source, re.M)
    api = re.findall(r'^const apiVersion = "([1-9][0-9]*)";$', source, re.M)
    if len(service) != 1 or len(api) != 1:
        raise ValueError("mail Worker version metadata is ambiguous")
    require_version(service[0])
    return service[0], api[0]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("field", choices=("version", "matrix", "worker"))
    parser.add_argument("--preview-native-aot", action="store_true")
    parser.add_argument("--macos-arm64-only", action="store_true")
    args = parser.parse_args()
    if args.macos_arm64_only and args.field != "matrix":
        parser.error("--macos-arm64-only requires the matrix command")
    if args.field == "version":
        version, native = select(ROOT, preview_native_aot=args.preview_native_aot)
        print(f"{version} {str(native).lower()}")
    elif args.field == "matrix":
        print(json.dumps(native_matrix(macos_arm64_only=args.macos_arm64_only), separators=(",", ":")))
    else:
        service, api = worker_versions(ROOT)
        print(f"v{service} {api}")


if __name__ == "__main__":
    main()
