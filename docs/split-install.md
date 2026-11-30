# Install or roll back a split Native AOT bundle

Prefer the split bundle for a new Native AOT installation: `amail` is the
command-line client, while `amaild` owns local state and background work.
Install and upgrade both from one versioned archive. The standalone layout
remains available for existing one-file installations and scripts.

Take the platform's `-split-` archive and `SHA256SUMS` from the **same
release or workflow artifact**:

- **Published release:** use the assets of one tagged GitHub Release.
- **Unpublished release rehearsal:** use `release-bundle-<tag>` from a
  successful run linked in the [validation ledger](validation.md).
  Sign in to GitHub and download it from the run's **Artifacts** section, or
  [download the named artifact with GitHub CLI](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts).
  Unpack that outer download, but leave the platform archive intact for
  checksum verification. The rehearsal records its evidence on the run;
  it does not put `PREVIEW-PROVENANCE.json` in the bundle.
- **Separate staging or reviewed-archive preview:** keep
  `PREVIEW-PROVENANCE.json` if included in the bundle, or use the separate
  `REVIEWED-PROVENANCE.json` from the same run if it was a reviewed replay.

Use the version in the downloaded archive name, not the source-tree
version. This procedure only changes the local executable selection.

The pair is installed in a new directory under `$HOME/.amail/releases`.
Existing executables and `AMAIL_HOME` are unchanged. The examples select the
pair only in the current terminal; keep that terminal open to use the rollback
variables. Close other invoking clients before switching. The running daemon
is stopped through the previous CLI only after both new programs pass their
checks. A same-version standalone daemon can otherwise be reused by the new
CLI, so checking `amaild --version` alone is not activation.

Do not unpack a split archive over an existing installation or copy its two
programs separately. Both macOS programs declare 12.0 as their load minimum;
the hosted acceptance runs on 15 or newer. Keep the Rust installation on
older systems and use a side-by-side trial on macOS 12–14.

On GNU/Linux, Native AOT does not require the .NET runtime, but it does
require the distribution's ICU (International Components for Unicode)
library. Install it first on small images that omit it:
[`libicu70` on Ubuntu 22.04](https://packages.ubuntu.com/jammy/libicu70),
[`libicu74` on Ubuntu 24.04](https://packages.ubuntu.com/noble/libicu74), or
`libicu` on RHEL and AlmaLinux. Do not enable globalization-invariant mode
as a substitute for ICU.

## Bash: Linux or macOS

Open **Bash** in the download directory and replace `archive=` with the exact
archive filename. Targets are
`x86_64-unknown-linux-gnu`, `aarch64-unknown-linux-gnu`,
`x86_64-apple-darwin`, or `aarch64-apple-darwin`.

```bash
archive='amail-v<version>-split-<target>.tar.gz'
AMAIL_PREVIEW_OLD_PATH=$PATH
AMAIL_PREVIEW_PREVIOUS=$(type -P amail || true)

amail_install_split() (
  archive=$1
  previous=$2
  if [[ ! $archive =~ ^amail-v([0-9]+\.[0-9]+\.[0-9]+)-split-([A-Za-z0-9_-]+)\.tar\.gz$ ]]; then
    printf '%s\n' 'Choose the exact split archive filename first.' >&2
    exit 1
  fi
  version=${BASH_REMATCH[1]}
  entry=$(awk -v file="$archive" '$2 == file { n++; line=$0 } END { if (n != 1) exit 1; print line }' SHA256SUMS) || exit 1
  read -r expected member <<< "$entry"
  [[ $expected =~ ^[0-9a-f]{64}$ && $member == "$archive" ]] || exit 1
  if command -v sha256sum >/dev/null; then
    actual=$(sha256sum "$archive") || exit 1
  else
    actual=$(shasum -a 256 "$archive") || exit 1
  fi
  [[ ${actual%% *} == "$expected" ]] || { printf '%s\n' 'Archive checksum differs; installation unchanged.' >&2; exit 1; }

  releases="$HOME/.amail/releases"
  mkdir -p "$releases" || exit 1
  stage=$(mktemp -d "$releases/.split-install.XXXXXX") || exit 1
  trap 'if [[ -n $stage ]]; then rm -rf -- "$stage"; fi' EXIT
  tar -xzf "$archive" -C "$stage" amail amaild || exit 1
  for program in amail amaild; do
    [[ -f "$stage/$program" && ! -L "$stage/$program" ]] || exit 1
    found=$("$stage/$program" --version) || exit 1
    [[ $found == "$program $version" ]] || { printf '%s\n' 'Program version differs; installation unchanged.' >&2; exit 1; }
  done
  probe="$stage/.amail-install-check"
  if ! status=$(ulimit -c 0; AMAIL_HOME="$probe" AMAIL_TELEMETRY=off "$stage/amail" daemon status) ||
     [[ $status != '{"running":false}' ]]; then
    printf '%s\n' 'New amail failed its startup check; the previous installation and daemon are unchanged.' >&2
    exit 1
  fi
  rm -rf -- "$probe" || exit 1
  destination="$releases/${archive%.tar.gz}-${expected:0:12}-${stage##*.}"
  [[ ! -e $destination ]] || exit 1
  mv "$stage" "$destination" || exit 1
  stage=''

  if [[ -n $previous ]]; then
    status=$("$previous" daemon status) || exit 1
    if [[ $status != '{"running":false}' ]]; then
      "$previous" daemon stop >&2 || exit 1
    fi
  fi
  printf '%s\n' "$destination"
)

if AMAIL_PREVIEW_BIN=$(amail_install_split "$archive" "$AMAIL_PREVIEW_PREVIOUS"); then
  export PATH="$AMAIL_PREVIEW_BIN:$AMAIL_PREVIEW_OLD_PATH"
  hash -r
  amail --version
  "$AMAIL_PREVIEW_BIN/amaild" --version
  printf 'Selected preview directory: %s\n' "$AMAIL_PREVIEW_BIN"
else
  printf '%s\n' 'Preview not activated; the previous PATH and installation remain selected.' >&2
fi
```

The new directory is immutable after activation. If stopping the old daemon
fails, its directory remains selected; the newly verified directory is merely
an inactive copy. Do not retry an uncertain mail command to test installation.
Use the read-only local `amail daemon status` instead.

To roll back in the same terminal:

```bash
if [[ -n ${AMAIL_PREVIEW_BIN:-} ]]; then
  status=$("$AMAIL_PREVIEW_BIN/amail" daemon status) &&
    { [[ $status == '{"running":false}' ]] || "$AMAIL_PREVIEW_BIN/amail" daemon stop; } &&
    export PATH="$AMAIL_PREVIEW_OLD_PATH"
  hash -r
fi
if [[ -n ${AMAIL_PREVIEW_PREVIOUS:-} ]]; then
  "$AMAIL_PREVIEW_PREVIOUS" --version
fi
```

For later terminals, prepend the printed `AMAIL_PREVIEW_BIN` directory to
`PATH` in your shell configuration. Retain the previous PATH entry and stop the
selected daemon before switching it back. Keep old directories until no
process uses them; there is no need to remove them during a switch.

## PowerShell: Windows x64

Open PowerShell in the download directory and replace `archive=` with the
exact Windows split archive filename. This uses no administrator privileges,
symbolic links, system service, or permanent PATH edit.

```powershell
$archive = 'amail-v<version>-split-x86_64-pc-windows-msvc.zip'
$AMAILPreviewOldPath = $env:Path
$previous = Get-Command amail -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
$AMAILPreviewPrevious = if ($previous) { $previous.Path } else { $null }

function Install-AmailSplit([string] $Archive, [string] $Previous) {
  $ErrorActionPreference = 'Stop'
  if ($Archive -cnotmatch '^amail-v(?<version>[0-9]+\.[0-9]+\.[0-9]+)-split-x86_64-pc-windows-msvc\.zip$') {
    throw 'Choose the exact split archive filename first.'
  }
  $version = $Matches.version
  $lines = @(Get-Content -LiteralPath .\SHA256SUMS | Where-Object { $_.EndsWith("  $Archive", [StringComparison]::Ordinal) })
  if ($lines.Count -ne 1 -or $lines[0] -cnotmatch '^([0-9a-f]{64})  ([A-Za-z0-9_.-]+)$') { throw 'Missing or invalid checksum record.' }
  $expected = $Matches[1]
  if ($Matches[2] -cne $Archive -or (Get-FileHash -Algorithm SHA256 -LiteralPath $Archive).Hash -ine $expected) { throw 'Archive checksum differs.' }

  $releases = Join-Path $HOME '.amail\releases'
  New-Item -ItemType Directory -Force -Path $releases | Out-Null
  $suffix = [Guid]::NewGuid().ToString('N')
  $stage = Join-Path $releases ".split-install-$suffix"
  New-Item -ItemType Directory -Path $stage | Out-Null
  try {
    Expand-Archive -LiteralPath $Archive -DestinationPath $stage
    foreach ($program in 'amail', 'amaild') {
      $file = Get-Item -LiteralPath (Join-Path $stage "$program.exe")
      if ($file.PSIsContainer -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Expected a regular executable.' }
      $found = & $file.FullName --version
      if ($LASTEXITCODE -ne 0 -or $found -cne "$program $version") { throw 'Program failed or its version differs.' }
    }
    $name = $Archive.Substring(0, $Archive.Length - 4)
    $destination = Join-Path $releases "$name-$($expected.Substring(0, 12))-$suffix"
    [IO.Directory]::Move($stage, $destination)
    $stage = $null
    if ($Previous) {
      $statusText = & $Previous daemon status
      if ($LASTEXITCODE -ne 0) { throw 'Could not authenticate the previous daemon state.' }
      $status = $statusText | ConvertFrom-Json
      if ($status.running -eq $true) {
        $stoppedText = & $Previous daemon stop
        if ($LASTEXITCODE -ne 0 -or ($stoppedText | ConvertFrom-Json).stopped -ne $true) { throw 'Previous daemon did not confirm stop.' }
      } elseif ($status.running -ne $false) { throw 'Previous daemon state is not understood.' }
    }
    return $destination
  } finally {
    if ($stage -and (Test-Path -LiteralPath $stage)) { Remove-Item -LiteralPath $stage -Recurse -Force }
  }
}

try {
  $AMAILPreviewBin = Install-AmailSplit $archive $AMAILPreviewPrevious
  $env:Path = "$AMAILPreviewBin;$AMAILPreviewOldPath"
  & (Join-Path $AMAILPreviewBin 'amail.exe') --version
  & (Join-Path $AMAILPreviewBin 'amaild.exe') --version
  Write-Host "Selected preview directory: $AMAILPreviewBin"
} catch {
  Write-Error "Preview not activated; previous PATH and installation remain selected: $_"
}
```

To roll back in the same terminal:

```powershell
if ($AMAILPreviewBin) {
  $client = Join-Path $AMAILPreviewBin 'amail.exe'
  $statusText = & $client daemon status
  if ($LASTEXITCODE -ne 0) { throw 'Could not authenticate the current daemon state.' }
  $status = $statusText | ConvertFrom-Json
  if ($status.running -eq $true) {
    $stoppedText = & $client daemon stop
    if ($LASTEXITCODE -ne 0 -or ($stoppedText | ConvertFrom-Json).stopped -ne $true) { throw 'Daemon did not confirm stop.' }
  } elseif ($status.running -ne $false) { throw 'Current daemon state is not understood.' }
  $env:Path = $AMAILPreviewOldPath
}
if ($AMAILPreviewPrevious) { & $AMAILPreviewPrevious --version }
```

To make the selection persistent later, add the verified versioned directory
at the beginning of your **user** PATH in Windows settings. Keep the prior
directory available for rollback. New terminals inherit the changed user
PATH; already open terminals keep their own selection. Stop the active
daemon before using a different installation against the same `AMAIL_HOME`.
