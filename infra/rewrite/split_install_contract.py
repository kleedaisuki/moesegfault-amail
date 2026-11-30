"""Run the documented Windows split installation and rollback on real binaries."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

if __package__:
    from .native_artifact import archive_name
    from .reference import ROOT
else:
    from native_artifact import archive_name
    from reference import ROOT


def command(binary: Path, environment: dict[str, str], *arguments: str) -> dict[str, Any]:
    result = subprocess.run([str(binary), *arguments], env=environment, capture_output=True,
                            text=True, encoding="utf-8", check=True, timeout=30)
    value = json.loads(result.stdout)
    if not isinstance(value, dict):
        raise TypeError("expected one native command result")
    return value


def documented_commands(name: str) -> tuple[str, str]:
    text = (ROOT / "docs/split-install.md").read_text(encoding="utf-8")
    snippets = re.findall(r"```powershell\n(.*?)\n```", text, re.DOTALL)
    placeholder = "amail-v<version>-split-x86_64-pc-windows-msvc.zip"
    if len(snippets) != 2 or snippets[0].count(placeholder) != 1:
        raise ValueError("the documented Windows install and rollback snippets are ambiguous")
    return snippets[0].replace(placeholder, name), snippets[1]


def digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def exercise(assets: Path, reference: Path, version: str, powershell: str) -> None:
    name = archive_name("win-x64", version, "split")
    archive = assets / name
    checksum = archive.with_name(name + ".sha256").read_text(encoding="ascii")
    if checksum.splitlines() != [f"{digest(archive)}  {name}"]:
        raise ValueError("the checked split archive differs from its producer checksum")
    install, rollback = documented_commands(name)
    scratch = ROOT / ".temp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="install ", dir=scratch) as directory:
        root = Path(directory)
        for case in ("success", "missing-record", "wrong-checksum"):
            base = root / case
            downloads, user, home, previous_bin = (base / item for item in (
                "downloads 'quote", "home", "state", "old bin",
            ))
            for path in (downloads, user, home, previous_bin):
                path.mkdir(parents=True)
            previous = previous_bin / "amail.exe"
            shutil.copy2(reference, previous)
            previous_digest = digest(previous)
            shutil.copy2(archive, downloads / name)
            manifest = checksum if case == "success" else (
                "" if case == "missing-record" else f"{'0' * 64}  {name}\n"
            )
            (downloads / "SHA256SUMS").write_text(manifest, encoding="ascii")
            (home / "config.toml").write_text("yolo=true\n", encoding="utf-8")
            environment = os.environ | {
                "AMAIL_HOME": str(home), "AMAIL_TELEMETRY": "off", "AMAIL_TERMINAL_ID": "split-install-contract",
                "AMAIL_API_BASE": "https://mail.example.test", "AMAIL_ISSUER": "https://identity.example.test",
                "AMAIL_CLIENT_ID": "synthetic", "PATH": str(previous_bin) + os.pathsep + os.environ.get("PATH", ""),
                "AMAIL_INSTALL_USER_HOME": str(user), "AMAIL_INSTALL_STATE": str(home),
            }
            command(previous, environment, "config")
            before = command(previous, environment, "daemon", "status")
            environment["AMAIL_INSTALL_PREVIOUS_PID"] = str(before["pid"])
            prefix = ("Set-Variable -Name HOME -Value $env:AMAIL_INSTALL_USER_HOME -Force\n"
                      "$fixtureOriginalPath = $env:Path\n"
                      "$ProgressPreference = 'SilentlyContinue'\n")
            if case == "success":
                checks = r'''
$ErrorActionPreference = 'Stop'
if (-not $AMAILPreviewBin) { throw 'Documented installation did not activate.' }
if ($env:Path -cne "$AMAILPreviewBin;$AMAILPreviewOldPath") { throw 'Activation did not select the installed pair.' }
$client = Join-Path $AMAILPreviewBin 'amail.exe'
$daemon = Join-Path $AMAILPreviewBin 'amaild.exe'
& $client config | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Installed client could not start its daemon.' }
$state = & $client daemon status | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or $state.running -ne $true) { throw 'Installed daemon did not become ready.' }
if ((Get-Process -Id $state.pid).Path -ine $daemon) { throw 'The client did not start its physical sibling.' }
if ($state.pid -eq [int]$env:AMAIL_INSTALL_PREVIOUS_PID) { throw 'The previous daemon was not stopped.' }
'''
                checks += rollback + r'''

if ($env:Path -cne $fixtureOriginalPath) { throw 'Rollback did not restore PATH.' }
& $AMAILPreviewPrevious config | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'The previous installation no longer runs.' }
$state = & $AMAILPreviewPrevious daemon status | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or (Get-Process -Id $state.pid).Path -ine $AMAILPreviewPrevious) { throw 'Rollback did not restore the previous daemon.' }
if ($env:AMAIL_HOME -cne $env:AMAIL_INSTALL_STATE) { throw 'Installation changed AMAIL_HOME.' }
if (Get-ChildItem -LiteralPath (Join-Path $HOME '.amail\releases') -Filter '.split-install-*') { throw 'Staging files remain after success.' }
Write-Output 'PASS documented Windows install, physical sibling and authenticated rollback'
exit 0
'''
            else:
                checks = r'''
$ErrorActionPreference = 'Stop'
if ($AMAILPreviewBin -or $env:Path -cne $fixtureOriginalPath) { throw 'An invalid package changed the selection.' }
$state = & $AMAILPreviewPrevious daemon status | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or $state.pid -ne [int]$env:AMAIL_INSTALL_PREVIOUS_PID) { throw 'An invalid package stopped the previous daemon.' }
if (Test-Path -LiteralPath (Join-Path $HOME '.amail\releases')) { throw 'An invalid checksum created an installation.' }
Write-Output 'PASS documented Windows checksum failure preserves the previous daemon and PATH'
exit 0
'''
            encoded = base64.b64encode((prefix + install + "\n" + checks).encode("utf-16le")).decode("ascii")
            try:
                result = subprocess.run(
                    [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                    cwd=downloads, env=environment, capture_output=True, text=True, encoding="utf-8",
                    errors="replace", check=False, timeout=90,
                )
                if result.returncode != 0:
                    raise AssertionError(f"documented Windows {case}: {result.stderr[-4096:]}")
                if digest(previous) != previous_digest:
                    raise AssertionError("the previous executable was overwritten")
                for line in result.stdout.splitlines():
                    if line.startswith("PASS "):
                        print(line)
            finally:
                subprocess.run([str(previous), "daemon", "stop"], env=environment,
                               capture_output=True, timeout=30, check=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--powershell", default="pwsh")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("this documented installation contract runs on Windows")
    exercise(args.assets.resolve(strict=True), args.reference.resolve(strict=True), args.version, args.powershell)


if __name__ == "__main__":
    main()
