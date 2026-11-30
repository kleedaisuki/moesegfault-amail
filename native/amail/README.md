# amail Native AOT CLI and daemon

One executable provides the terminal client and its local daemon. The daemon
owns credentials, terminal profiles, cloud mailbox leases, and send recovery.
It uses the v1 loopback endpoint and the existing `AMAIL_HOME` state. A Rust
daemon from an earlier installation can be inspected and stopped; stop it
before executing commands with the C# client on that home. The diagnostic
opt-out and command-output formats are unchanged.

The native release matrix is Linux x64/arm64, macOS x64/arm64, and Windows x64.
Build on the target OS and architecture. The Python build helper downloads the
original locked SQLite amalgamation, verifies the archive hash, and compiles a
private static library, so the CLI requires no adjacent SQLite library.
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
