# amail Native AOT CLI and daemon

The default standalone executable provides the terminal client and its local daemon. The daemon
owns credentials, terminal profiles, cloud mailbox leases, and send recovery.
It uses the v1 loopback endpoint and the existing `AMAIL_HOME` state. A Rust
daemon from an earlier installation can be inspected and stopped; stop it
before executing commands with the C# client on that home. The diagnostic
opt-out and command-output formats are unchanged.

The native release matrix is Linux x64/arm64, macOS x64/arm64, and Windows x64.
Build on the target OS and architecture. The Python build helper downloads the
original locked SQLite amalgamation, verifies the archive hash, and compiles a
private static library, so the CLI requires no adjacent SQLite library.
The Linux builds still use the host's ICU library for Unicode; see the
[Linux prerequisites](../../docs/split-install.md) before upgrading a minimal
image. None of the layouts requires an installed .NET runtime.
The hosted Mach-O artifacts declare macOS 12.0; the older Rust download has
lower load-command floors. Do not offer this candidate as an upgrade for
pre-12 macOS. Refer to the [compatibility evidence](../../docs/runtime-rewrite-feasibility.md#hosted-binary-compatibility-boundary)
for the tested artifacts and remaining platform limits.

Example on a Linux x64 build host:

```sh
sqlite=$(python native/amail/build_sqlite.py --rid linux-x64 --out .temp/native/sqlite)
dotnet publish native/amail/amail.csproj -c Release -r linux-x64 --self-contained \
  -p:RestoreLockedMode=true -p:SqliteNativeLibrary="$sqlite" -o .temp/native/amail
```

On Windows, run the build from an x64 Visual Studio Developer Shell so `cl`
and `lib` are available. The project uses a NuGet lock file per native RID.
The symbol file in publish output is for diagnostics, not an executable
dependency. Test and ship the same native executable; see the
[rewrite candidate workflow](../../.github/workflows/rewrite-candidate.yml).

## Split bundle

`AmailFlavor=client` publishes a thin `amail` executable;
`AmailFlavor=daemon` publishes `amaild`. Publish them to separate directories,
then install both files together from the same versioned bundle. The default
`AmailFlavor=standalone` keeps the original one-file installation contract.
Each flavor has an isolated intermediate/output directory and uses the same
per-RID package lock and static SQLite input.

The client resolves its companion beside its own executable, never from
`PATH`, and starts it lazily using the same authenticated v1 protocol.
`amail daemon status` and `amail daemon stop` remain the user-facing controls.
Running `amaild` directly serves in the foreground. Missing companions produce
an installation error; mismatched versions are rejected before migration or
state access. The client delegates legacy-home migration to the matching
companion under the existing migration/credential locks, and waits before
reading the migrated configuration. Hidden daemon and telemetry entry points
retain their behavior without rooting credentials or SQLite in the client.

Use the separately named `amail-v<version>-split-<target>` archive for this
layout. Extract both programs into the same directory; install and replace
them as one version, not independently. Check the companion with
`amaild --version`; use `amail` for ordinary commands. The split preview is
assembled by the [staging workflow](../../docs/operations.md#runtime-rewrite--c-native-aot-and-typescript)
from the tested pair for each target, with no public release side effects.
See [installing and rolling back a split preview](../../docs/split-install.md)
for verified side-by-side installation without overwriting an existing CLI.
