"""Extract the exact published Rust baseline for a supported Native AOT runner."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import shutil
import tarfile
import tempfile
from urllib.request import urlopen
import zipfile

ROOT = Path(__file__).resolve().parents[2]
RELEASE = "v0.4.0"
REPOSITORY = "https://github.com/kleedaisuki/moesegfault-amail"
# Published from 9d5b4952ee557ebc4070198f189b98b719c48570, run 42077398389.
ASSETS: dict[str, tuple[str, str]] = {
    "linux-x64": ("x86_64-unknown-linux-gnu.tar.gz", "b4b00380fa00f5a854c9dd5125be7d86913fc66be5b14df551e108e4ef05ac64"),
    "linux-arm64": ("aarch64-unknown-linux-gnu.tar.gz", "abd39ef17b61207421192858ba49f591a45bd4476d853b8c34c2d05cdbb24d12"),
    "osx-x64": ("x86_64-apple-darwin.tar.gz", "9c77645b0de7e8f79d14e5b5f52652b72ca80e69959add980a3fd8de0ec985ca"),
    "osx-arm64": ("aarch64-apple-darwin.tar.gz", "25fd7589febca6c9d14fdfa9d6e361e35c1345564b25ab44301c21d3422e23ae"),
    "win-x64": ("x86_64-pc-windows-msvc.zip", "a7cc9e388c8b9410abd5936fcb78893f74932bd3ca5e5f7f8aee390b4db7001f"),
}


def install(rid: str, destination: Path, archive: Path | None) -> Path:
    suffix, sha256 = ASSETS[rid]
    name = f"amail-{RELEASE}-{suffix}"
    executable = "amail.exe" if rid == "win-x64" else "amail"
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".reference-", dir=destination) as directory:
        scratch = Path(directory)
        if archive is None:
            archive = scratch / name
            with urlopen(f"{REPOSITORY}/releases/download/{RELEASE}/{name}", timeout=45) as source:
                with archive.open("wb") as output:
                    shutil.copyfileobj(source, output)
        with archive.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != sha256:
                raise ValueError(f"checksum mismatch: {name}")
        extracted = scratch / executable
        if suffix.endswith(".zip"):
            with zipfile.ZipFile(archive) as payload:
                extracted.write_bytes(payload.read(executable))
        else:
            with tarfile.open(archive, "r:gz") as payload:
                member = payload.getmember(executable)
                data = payload.extractfile(member) if member.isfile() else None
                if data is None:
                    raise ValueError(f"missing executable: {name}")
                with data, extracted.open("wb") as output:
                    shutil.copyfileobj(data, output)
        extracted.chmod(0o755)
        return extracted.replace(destination / executable)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rid", choices=ASSETS)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    destination = args.out or ROOT / ".temp" / "ci" / "rewrite" / "reference" / args.rid
    print(install(args.rid, destination, args.archive))


if __name__ == "__main__":
    main()
