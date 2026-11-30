# TypeScript Worker and C# native application feasibility

The target is a TypeScript Cloudflare backend and a C# Native AOT command
client and daemon. The original preview packages both local roles in one
executable; the alternative split is measured below. Treat the client/runtime
rewrite and Worker rewrite as independent replacements. Keep the released
Rust v0.4.0 client and current service as the compatibility baseline. See the active
[role topology](operations.md), [artifact contract](deployment-artifact-foundation.md),
and [credential contract](auth-storage.md).

## Cloudflare Worker

TypeScript is a viable replacement for the platform-facing Worker code.
Use the current compatibility date/flags and generate binding types with
[`wrangler types`](https://developers.cloudflare.com/workers/languages/typescript/).
Keep Worker names, event surfaces and bindings in place: fetch-only API, private
scheduled-only maintenance, email-only ingress, and separate lifecycle and
trace Queue consumers. Keep D1 migrations, R2 keys, routing-rule ownership, and
Queue payloads. A TypeScript bundle needs the same tests-to-deployment byte
identity as the current Rust/Wasm artifact, not a weaker promotion lane.

Start with message detail and archive retrieval, after the common authentication
and profile preflight and without another network hop. Narrow the storage
projection; the Rust query already omits actual body and embedding contents.
Detail needs one D1 lookup after preflight. Archive needs a visibility lookup,
one R2 GET, and a second visibility lookup after GET; return the native
[R2 stream](https://developers.cloudflare.com/r2/api/workers/workers-api-reference/)
unmodified. Keep the existing API headers, status and problem shape, no implicit
read mutation, and the owner/profile/generation/deletion/accepted-projection
rules, including a revoke or delete between R2 GET and the second lookup. Compare
both versions on the same seeded fixtures with the released CLI. Collect D1/R2
calls, CPU, time to first byte and full transfer for small and large ZIPs.

Defer provider submission, address reconciliation, Billing and scheduled or
queue-driven effects until their D1/R2 state and failure semantics are matched.
Each effect has one writer; an ambiguous send keeps its existing idempotency key
and is reconciled, never mirrored or blindly submitted again.
[Cloudflare gradual deployments](https://developers.cloudflare.com/workers/versions-and-deployments/gradual-deployments/#version-skew)
can mix request and binding versions. As in [F1 online schema evolution](https://research.google/pubs/online-asynchronous-schema-change-in-f1/),
old and new readers/writers must agree on shared state during rollout and
rollback. The read slice avoids this problem by changing no persisted format.
The complete rewrite uses no Rust/Wasm application dependency. Preserve the
exact-vector scorer and cursor boundary explicitly; use a bounded regular
expression implementation rather than assuming JavaScript `RegExp` is
equivalent to the Rust engine. Keep Rust under [legacy](../legacy/README.md)
as a behavioral oracle and rollback source.

## C# command client and daemon

Use .NET 10 [Native AOT](https://learn.microsoft.com/en-us/dotnet/core/deploying/native-aot/)
as the initial release candidate, with source-generated JSON. Preserve the
existing executable name, release archives and five build targets (Linux and
macOS x64/arm64, Windows x64), including minimum OS and native library
compatibility. Test execution from a clean install with no auxiliary app DLL/SO
or preinstalled .NET. Pin the SQLite source and compile flags if using
[static linkage](https://learn.microsoft.com/en-us/dotnet/core/deploying/native-aot/interop);
do not assume Native AOT embeds NuGet's native libraries.

Keep the same state ownership: the C# daemon owns OAuth secrets and refresh,
profile and lease state, durable sends, and lifecycle/sweep. Keep the daemon
singleton/start locks and credential lock; Unix `FileStream.Lock` uses POSIX
record locking, not the `flock` used by Rust. Preserve compatible Windows file
locking and detached spawn without inherited capture handles. Reuse
`AMAIL_HOME`, TOML and the current SQLite schemas, the platform keychain entry
and exact credential encoding (12-byte nonce, ciphertext plus 16-byte tag and
issuer/client AAD). Verify the native ChaCha20-Poly1305 capability on the
existing minimum platforms rather than silently requiring newer Windows/OpenSSL.
Preserve terminal fingerprint, enrollment, lease expiry and release. Device
login disconnect cancels before credential persistence; a disconnect after a
mail mutation was admitted is not a cancellation or permission to resubmit.
The client remains a short-lived parser and renderer. The daemon should use a
bounded execution queue, reject busy work before ACK, and release queued work
only after the ACK is successfully sent. Stream stdout/stderr and exit frames
per invocation; never redirect the daemon's process-wide console for a request.
Shutdown stops admission and drains admitted work before releasing the lock.

Keep v1 loopback framing and authenticated `Probe`/`Stop` for a predictable
handoff. The current client already gates `Execute` on application version.
Stop/drain the old daemon, then start the new client and daemon from the same
binary; rollback reverses that handoff without a directory reset or parallel
writers. A product candidate must exercise Rust → C# → Rust on the same
fixture home, including saved credentials, pending send key, profiles, and
refresh interruption, and drive the existing Windows browser and device login
journeys with the resulting native release binary. Reuse the existing suite for
ZIP, stdout JSONL and stderr machine schema parity; compare machine semantics,
not incidental JSON ordering or framework-generated help.
[McKeeman's differential testing](https://www.cs.tufts.edu/comp/150FP/archive/bill-mckeeman/DifferentailTesting.pdf)
is the comparison model; live external writes are never replayed to compare them.

### Separate Native AOT entry points

One file already runs as two processes: `amail` starts itself with `_daemon`.
Two binaries help only if they have different reachable code. In a split
design, `amail` owns argument parsing, local config and the existing v1
transport; `amaild` owns the credential vault, SQLite, refresh, profile state,
mail execution, and recovery. Keep a single user installation and lazy
startup, as with [GnuPG's on-demand agent](https://www.gnupg.org/documentation/manuals/gnupg/Invoking-GPG_002dAGENT.html).
Resolve the helper from the installed release, not `PATH`, and keep
`amail daemon status/stop`, detachment and same-home handoff unchanged.
Splitting neither warrants a wire revision nor adds another network hop.

The present config loader also migrates old SQLite stores. Reaching it from
the frontend retains SQLite even if the daemon entry point is gone. A real
split needs a lightweight migration check in the frontend and the same
locked migration operation in the helper; the CLI must wait for completion
before reading any migrated config. Likewise, the hidden telemetry flush
must retain behavior without making credential access reachable from the CLI.

The existing public shell instructions extract just `amail` by name. Do not
silently replace that single-binary contract with a missing-helper failure.
Co-install and verify the matching pair before making it active; an installer
can use versioned directories and switch one entry point rather than replace
two files independently. Retain the standalone download contract or adopt
an explicitly labelled bundle with an updated installer. Native AOT
[copies each app's required runtime subset](https://learn.microsoft.com/en-us/dotnet/core/deploying/native-aot/optimizing);
measure CLI process time and total package size separately.

The product now builds the two roots using `AmailFlavor=client` and
`AmailFlavor=daemon`. Default Native AOT builds still produce a standalone
`amail`; the additive `-split-` package keeps both executables side by side
and does not replace the public installation contract. Same-directory
resolution uses the existing detached startup, v1 handshake and state
locks. A missing companion fails before startup; an exited or mismatched
one fails rather than falling back to an arbitrary program on `PATH`.
The thin frontend delegates migration and the private daemon/telemetry
operations to the matching daemon without linking the SQLite runtime into
its own reachable code.

Before the product change, a scratch Debian x64 thin frontend started its adjacent `amaild` from an
installation path containing spaces. `config` used the original authenticated
v1 transport; the running process was the expected sibling, and `daemon stop`
and the absent readback worked. The existing Linux differential CLI suite also
passed for formats, local state, ZIPs and handoff. The prototype reuses the identical C# control
binary as `amaild` and omits the frontend's legacy migration and hidden
telemetry entry point. This isolates frontend startup; it does not establish
complete split parity, optimized daemon size, or Windows/macOS packaging.

Seventy-five rotating samples per command on the same host and toolchain
measured these warm-cache wall medians (ms). The resident rows used the same
C# daemon bytes for the monolith and split frontend:

| Command | One C# executable | Thin C# frontend | Published Rust |
| --- | ---: | ---: | ---: |
| `--version` | 15.21 | 7.71 | 4.96 |
| `discover` | 21.56 | 14.06 | 5.52 |
| `daemon status`, resident | 27.10 | 21.08 | 5.94 |
| `daemon status`, absent | 22.86 | 15.12 | 5.49 |
| `config`, resident | 59.76 | 43.55 | 17.18 |

Within-pair median savings were 5.79–8.85 ms; CPU savings were 5.6–7.6 ms.
The thin frontend shrank from 15,230,512 to 4,308,944 bytes, and median minor
faults for `--version` fell from 1,015 to 380. This is consistent with the
importance of touched pages reported in
[native-image startup research](https://www.dag.inf.usi.ch/wp-content/uploads/cgo25.pdf),
not evidence that file size alone predicts startup. The unoptimized pair
totals 19,539,456 bytes (+28.3%); the executable-only tarballs are about
7.34 MB (monolith) and 9.36 MB (pair). Raw pairs are in
`.temp/split-amail-probe/samples.json` while retained. An independent
sync-versus-async `Main` control found no clear timing effect; retaining
daemon-only code at the frontend root was the material difference here.

The product builds from the same source revision reproduced the result
after restoring the migration and telemetry paths. On Debian x64/.NET SDK
10.0.404, 70 rotating launches per condition measured these wall medians
(ms); file caches were warm, and resident runs used their own matching
daemon. The Rust column is the unchanged public v0.4.0 executable:

| Command | Standalone C# | Product split CLI | Published Rust |
| --- | ---: | ---: | ---: |
| `--version` | 10.90 | 6.31 | 3.87 |
| `discover` | 16.08 | 10.57 | 4.10 |
| `daemon status`, resident | 20.96 | 14.78 | 5.17 |
| `daemon status`, absent | 17.47 | 12.94 | 4.82 |
| `config`, resident | 46.70 | 39.80 | 16.00 |

Across 30 fresh-home pairs, `config` with actual companion spawn, executable
readback and authenticated stop took 93.68 → 87.60 ms (measured launch only);
the within-pair median was −7.79 ms. This is not cold filesystem-cache
evidence. The standalone executable is 15,234,640 bytes, the split frontend
4,313,232 bytes (−71.7%), and the companion 15,213,936 bytes (+28.2% total).
Raw samples are under `.temp/split-product-perf/` while retained.

## Local evidence

November 30, 2026; isolated synthetic data on Debian 13 x86-64 VM, no service or
provider traffic. Scratch sources and raw results are under
`.temp/rewrite-feasibility/` while retained locally.

| Probe | Result and scope |
| --- | --- |
| TypeScript archive with Wrangler 4.155.0 and workerd 1.20261023.1 | Strict type check against generated binding types. Applied migrations 0001–0020 to isolated D1 and seeded R2; streamed an 8,391,410-byte ZIP with byte equality and expected archive headers. Foreign, deleted, accepted-pending, and missing-object reads returned 404; unread state was unchanged. The fixture supplies a synthetic principal, not production OAuth/profile authorization or a revocation race. Repository-pinned workerd at the time of this probe cannot select the deployed 2026-09-25 compatibility date, so the probe used the newer runtime bundled with Wrangler. |
| .NET SDK 10.0.404, Microsoft.Data.Sqlite 10.0.14, Native AOT linux-x64 | Opened an old-schema unresolved-send fixture and authenticated an independent ChaCha20-Poly1305 vector using the existing layout/AAD. Default package failed with only the executable present (missing `libe_sqlite3.so`); `DirectPInvoke` with the system static SQLite archive worked from an exe-only directory. The latter still used OS libraries, including `libz`, and is not evidence for the minimum deployment image. |
| Native C# daemon handoff on Linux | C# probed the released Rust daemon. After stopping it, C# served protocol-v1 `Probe` and `Stop` to the released Rust CLI. A concurrent daemon could not acquire the same `daemon.lock` in either direction. The old CLI observed the C# daemon running and then stopped. The probe serves no `Execute` operation and does not establish a complete credential, profile, or pending-send handoff. |
| Warm Rust daemon, newly launched command process per sample | Checksum-verified released v0.4.0 and C# Native AOT probe produced identical successful `daemon status` JSON against the same daemon in an isolated home. With 15 warmups and 150 alternating-order samples per executable (no shell or network call), Rust median/p95 were **5.32/6.48 ms**, C# **14.21/17.05 ms**. This is a concrete launch-plus-IPC regression on this host, not a prediction about complete C# mail operations or other OSes. |

## Linux candidate profile and startup evidence

The integrated Native AOT candidate passed the
[profile journey](../scripts/v030_profile_journey.py) after statically linking
SQLite 3.46.0. In a separate two-terminal same-home exercise, the published Rust
v0.4.0 and C# executables each probed and stopped the other's daemon; a durable
profile kept its original UUID, a C#-created ephemeral profile remained visible
after rollback, and deactivation did not let another terminal seize the
reservation. A separate isolated HTTPS fixture exercised authenticated cloud
activation, permanent mailboxes with an empty generation, lease acquisition
and release (including acquisition when no capability was retained locally),
busy-lease errors, and already-expired profile release.

Native AOT linkage on Linux x64 exposed
[binutils PR32991](https://marc.info/?l=binutils&m=178362463035373&w=4):
GNU as 2.46.1 emitted a relaxable GOT relocation for a push of the SQLite
destructor callback. GNU ld 2.44 turned the push into a call, corrupting the
argument frame before the first SQLite database could open. Compiling the
private static SQLite archive with hidden visibility avoids that relocation;
the fixed link passes both the isolated SQLite reproducer and the actual
daemon profile journey.

Each sample below launched a fresh process and drained stdout/stderr. The
checksum-verified published Rust release and C# candidate from the working
checkout (executable SHA-256
`d92cc613757e132aa2d42dcee461d52017e5b37ea60cdf8db12b09b8ac4cfa3a`) used
separate synthetic homes with resident daemons, telemetry off, and no network.
The Debian 13 x86-64 VM processed five warmup and 40 measured pairs per command,
alternating executable order within the pairs. Raw samples, where retained,
are in `.temp/profile-rewrite-probe/linux-paired-profile-performance.json`.

| Command | Rust median / p95 (ms) | C# median / p95 (ms) |
| --- | ---: | ---: |
| `--version` | 4.22 / 5.75 | 11.89 / 15.97 |
| `discover` | 4.60 / 6.20 | 17.67 / 24.16 |
| `daemon status` | 5.13 / 6.64 | 21.69 / 28.01 |
| `config` (warm daemon) | 12.75 / 18.12 | 39.04 / 46.26 |

The local startup regression remains visible even for offline commands. The
measurements establish neither Linux distribution support nor behavior on
Windows, macOS, or deployed Identity and Mail.

### Two-candidate HTTPS journey

The Linux x64 C# Native AOT executable
`9102654e7c5a37df140ff9783ff6ab3ef080c59c2b60839e90aaa20b5b5463fd`
passed the Rust → C# → Rust state handoff and an independent localhost HTTPS
journey through TypeScript API bundle
`d359b2a57bc10614839e3613fcb41616ad5321cb2aa83b79429bc2a2614e8316`.
The API ran in workerd with compatibility date `2026-09-25`, existing D1
migrations and isolated R2. A synthetic OIDC issuer and real isolated Linux
Secret Service exercised PKCE, protected storage, signed access-token
validation, write-lease acquisition, and the logout revocation. Search/get
enforced ownership and kept the typed foreign-message error. ZIP bytes were
unchanged across R2, HTTPS and native extraction, with no implicit read
mutation; explicit mark/delete wrote the expected D1 state. The fixture
rejected all nonfixture provider egress. The script and digest-bound receipt,
where retained, are under `.temp/cli-rewrite/`.

The same journey also passed in both mixed combinations: published Rust CLI
with the TypeScript Worker, and candidate C# CLI with the checksum-verified
Rust Mail Worker from [device backend producer 42070608438](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/42070608438),
artifact `13435962042`. This exercises HTTP v2 independently of which runtime
switches first. Direct MIME ingest into the old Worker established the HTML-only
search text baseline; after the TypeScript renderer correction, 21 fixtures
matched byte for byte, including nested tables, row/column spans, list breaks,
inline code, link footnotes, and wide Unicode text.

The final service keeps asynchronous admission and workers but uses bounded
synchronous loopback I/O in the short-lived native frontend. Offline discovery
can write the shipped JSONL directly; the experimental version fast path was
not kept. On the same Linux VM with resident daemons and telemetry off, rotating
three executables over 40 measured samples per workload gave these medians:

| Command | Released Rust (ms) | Initial C# (ms) | Final C# (ms) |
| --- | ---: | ---: | ---: |
| `--version` | 5.30 | 13.12 | 13.25 |
| `discover` | 4.99 | 18.07 | 17.50 |
| `daemon status` | 5.48 | 21.49 | 20.75 |
| `config` (warm daemon) | 12.15 | 37.10 | 35.33 |

The raw samples are in `.temp/cli-rewrite/paired-final.json` where retained.
These local results establish behavior and expose the remaining startup cost;
they do not establish native platform coverage or deployed provider behavior.

### Follow-up: SQLite initialization and native loader cost

A Linux x64 syscall stack with symbols from the Native AOT debug companion
attributed the first ICU load to lazy `libc` resolution for `getenv`, not to
SQLite or TOML. An explicit
[direct P/Invoke](https://learn.microsoft.com/en-us/dotnet/core/deploying/native-aot/interop)
allowlist for Linux libc reduced `openat` calls from 124 to 29 for `daemon
status` without a config file; the highest `GLIBC_2.34` symbol stayed the same.
Neither this change nor moving SQLite provider initialization out of the
frontend produced a useful end-to-end latency improvement. On the same host,
with real TOML config, resident daemons, telemetry off, eight warmups and 70
rotating samples per executable, median `daemon status` times were Rust
5.56 ms, current C# 21.73 ms, deferred SQLite 21.59 ms and direct libc 21.05 ms.
Warm `config` was 13.31, 37.80, 37.39 and 37.37 ms respectively. Neither
experimental change was kept. Retain native Unicode behavior and the current
linkage instead of trading portability for syscall counts. Raw timings, where
retained, are in `.temp/rewrite-perf-current/paired-native-abi.json`.

### Follow-up: process floor, one-pass framing, and code size

A direct authenticated v1 Probe (no new client process) measured **0.163 ms**
median for Rust and **0.223 ms** for C# over 220 alternating loopback samples.
That **0.060 ms** difference does not explain the fresh-process status medians,
**5.38 ms** versus **21.01 ms**, on the same host. Sampled Native AOT startup
identified `RehydrateData` (34/109 CPU samples); disabling it through the pinned
[Native AOT target](https://github.com/dotnet/runtime/blob/v10.0.15/src/coreclr/nativeaot/BuildIntegration/Microsoft.NETCore.Native.targets#L244)
moved work into the dynamic loader rather than removing it. Warm resident status
improved only from 20.84 to 20.26 ms, the standard tar.gz grew 9.6%, and 40
alternating absent-status launches with the executable's pages evicted grew
from 64.93 to 75.59 ms median (shared libraries and OS caches could remain warm).
The relative ELF relocation count rose from 4,363 to 164,468. Keep the current
compiler default and the v1 framing.

On the Debian 13 x64 host, a .NET 10.0.404 Native AOT process that does
nothing took a median 4.71 ms over 90 rotating launches; one that only
configures the same UTF-8 console and prints the version line took 5.03 ms.
The published Rust `--version` took 4.69 ms and a local C# rebuild took
12.19 ms. The managed runtime floor alone does not explain the application
gap. Against an absent daemon, the same C# build took 18.97 ms, or 17.61 ms
with an [explicit ICU version override](https://learn.microsoft.com/en-us/dotnet/core/extensions/globalization-icu)
to this host's installed ICU 76. That override reduced `openat` calls from
124 to 54; it does not establish a portable optimization.

Two separate paired tests used new client processes, captured stdout/stderr,
isolated homes with TOML configuration, and warmed resident daemons where
indicated. Values are median wall milliseconds; compare within each row.

| Experiment | Samples per command and build | Resident `daemon status`, before → after | Absent `daemon status`, before → after | Resident `config`, before → after |
| --- | ---: | ---: | ---: | ---: |
| Encode the typed v1 operation and envelope in one JSON pass | 75 | 20.85 → 21.61 | 17.64 → 18.61 | 36.59 → 35.88 |
| [.NET size optimization](https://learn.microsoft.com/en-us/dotnet/core/deploying/native-aot/optimizing) | 100 | 24.27 → 23.85 | 19.33 → 19.26 | 35.15 → 35.20 |

The one-pass build passed the existing Rust/C# daemon handoff, profile, ZIP,
and byte-path journey. It did not improve the measured common commands enough
to change framing. The size build shrank the stripped executable from
15,230,544 to 14,813,968 bytes (2.7%) without useful latency improvement.
Whole-image size is not a startup working-set metric; research on
[profile-guided startup layout](https://www.dag.inf.usi.ch/wp-content/uploads/cgo25.pdf)
measures touched pages rather than the total size. The exact shipped Linux
artifact was independently included in the framing comparison: its resident
`daemon status` median was 21.10 ms versus 5.64 ms for published Rust.
Neither experimental change is retained. Local scripts and raw samples are
under `.temp/front-perf/` while retained.

The config read correction in `44755aa` was measured separately against the
previous hosted Native AOT executable on the same Debian x64 host. Both
processes ran `daemon status` with no resident daemon, pinned to one CPU; ten
warmups preceded 90 balanced-order pairs per condition. The median within-pair
change was +0.32 ms with no config and +0.30 ms with an existing config. The
stripped executables are the same size (15,148,776 bytes). Keep the direct read
that reports filesystem errors; the result does not explain the larger
Rust-to-C# process-launch gap. Raw pairs are in
`.temp/rewrite-header-parity/runtime-config-pinned-cpu.json` while retained.

### Hosted binary compatibility boundary

The four Unix artifacts from [candidate run 46441166660](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46441166660)
passed their native runner journeys. The archive digests were checked before
comparing executable headers with the published v0.4.0 binaries:

| Target | Released Rust | C# Native AOT candidate | Evidence |
| --- | --- | --- | --- |
| Linux x64 and arm64 | GLIBC_2.39 | GLIBC_2.34 | Highest versioned glibc symbol from `readelf --version-info` |
| macOS x64 | 10.12 | 12.0 | Mach-O minimum OS load command |
| macOS arm64 | 11.0 | 12.0 | Mach-O minimum OS load command |

These are binary characteristics, not an OS support matrix or evidence that the
old release ran every operation at its advertised load-command floor. Native AOT
still relies on OS facilities such as TLS and globalization libraries where
applicable.

The exact v0.4.1 x64 archives from [run 46527331263](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46527331263)
passed local Profile/SQLite, standalone-to-split daemon handoff, and UTF-8 ZIP
pack/unpack on AlmaLinux 9.9, with glibc 2.34, ICU 67.1 and OpenSSL 3.5.9.
The [manylinux](https://github.com/pypa/manylinux#docker-images) image was
`quay.io/pypa/manylinux_2_34_x86_64@sha256:994ad4b59d4eb3be4b84f177b001ef8d5fea57b81e83b4f9171dfcc4a6d6bdee`.
The container had no .NET installation and no network. Rust v0.4.0 failed
to load there (needs glibc 2.39); all three C# executables failed to load on
the glibc 2.28 AlmaLinux 8.10 image. This is x64 user-space evidence, not
confirmation for other kernels, arm64, or all distributions at that floor.

An unmodified Ubuntu 24.04 x64 image
(`ubuntu@sha256:562111b88caa79c71391c0c4d3c2114a7d5c35915c20561fd893cb1e07929e6b`)
ran Rust v0.4.0, but its lack of ICU made the C# client abort on a real
command even though both C# `--version` invocations succeeded. Installing
Ubuntu's `libicu74` (tested at `74.2-1ubuntu3.1`) restored installation and
local operation without installing .NET. Keep ICU enabled for Unicode
behavior; do not substitute invariant globalization to make a smoke test
pass. The [installer](split-install.md) checks an actual command in an
isolated home before it stops the old daemon or switches PATH.

Keep the original assets available; do not advertise the C#
candidate as a drop-in upgrade for pre-12 macOS or lower the Mach-O marker
without running the resulting runtime on the claimed older systems. See the
[.NET supported OS matrix](https://github.com/dotnet/core/blob/main/release-notes/10.0/supported-os.md).
The 12.0 load command is distinct from support and runtime validation. The
.NET 10 matrix checked on November 30, 2026 lists macOS 15, 26, and 27; the
available hosted runners for this project likewise start at 15. The repository
runner inventory had no self-hosted macOS host. Neither the 12.0 link target nor
the successful modern jobs establish end-to-end behavior on 12–14.

The pinned Native AOT 10.0.15 runtime's macOS object archives themselves carry
the 12.0 deployment target on both architectures, including the bootstrapper,
workstation GC, System.Native, and the Apple security and cryptography shims.
The [runtime build](https://github.com/dotnet/runtime/blob/v10.0.15/eng/native/configurecompiler.cmake#L733-L741)
sets the floor before building those objects. The SDK's
[`AppleMinOSVersion`](https://github.com/dotnet/runtime/blob/v10.0.15/src/coreclr/nativeaot/BuildIntegration/Microsoft.NETCore.Native.Unix.targets#L100-L104)
sets the application's compiler target, not the target used to build those
archives. The Intel executable also strongly links `CryptoKit.framework`,
introduced with Catalina (10.15); lowering the Mach-O marker cannot make it
load on 10.12. See [Apple's CryptoKit introduction](https://developer.apple.com/videos/play/wwdc2019/709/).

The exact [current preview](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46462642738/artifacts/15398747331)
gave a more promising result for Big Sur: all 533 arm64 and 537 x86-64 strong
Mach-O imports reported by `llvm-nm --undefined-only -m` matched their
architecture's [macOS 11.0 SDK text stubs](https://github.com/phracker/MacOSX-SDKs/tree/master/MacOSX11.0.sdk),
including library and symbol re-exports. This checks the static linker surface,
not availability of dynamically looked-up APIs, Objective-C methods, runtime
behavior, or compatibility with each Big Sur point release. Earlier .NET 8
Native AOT libraries used [11.0 for arm64 and 10.15 for Intel](https://github.com/dotnet/runtime/blob/v8.0.28/eng/native/configurecompiler.cmake#L682-L690);
that toolchain is [out of support](https://learn.microsoft.com/en-us/dotnet/core/install/macos#supported-versions)
and cannot restore 10.12.

For a Big Sur port, the next discriminating experiment is to rebuild the
pinned .NET 10 Native AOT runtime and native shims with an 11.0 target, then
link the app using the [runtime developer workflow](https://github.com/dotnet/runtime/blob/v10.0.15/docs/workflow/building/coreclr/nativeaot.md)
and exercise the same-home upgrade on a real macOS 11 host: TLS/OIDC,
credentials, SQLite, daemon IPC, and rollback. GitHub's
[current hosted runners](https://docs.github.com/en/actions/how-tos/write-workflows/choose-where-workflows-run/choose-the-runner-for-a-job#standard-github-hosted-runners-for-public-repositories)
start at macOS 15 on both architectures; the repository had no self-hosted
runners as of November 30, 2026. Keep the old release available for pre-12
systems rather than labeling either a relink-only binary or the Rust release
as a compatible C# artifact.

### Unix path byte compatibility

The Linux Rust release accepts a draft directory whose basename ends in the
byte `ff`. The .NET Native AOT entry point decoded that byte as `U+FFFD`
before command parsing. With both directory names present and different draft
bodies, Rust packed the byte-named draft while the original C# candidate
successfully packed the other draft. Test with an actual Unix argument vector,
not a shell string containing the literal replacement character.

The C# frontend recovers native argument bytes when the managed argv contains
`U+FFFD`, using [procfs](https://man7.org/linux/man-pages/man5/proc_pid_cmdline.5.html)
on Linux and [the native argv accessor](https://github.com/apple-oss-distributions/Libc/blob/main/include/crt_externs.h)
on macOS. `UnixArguments` carries undecodable bytes in an internal
[surrogate-escape representation](https://peps.python.org/pep-0383/); only path
operands accept it. The v1 `Unix`
IPC arrays remain byte-for-byte compatible with Rust, and `UnixPath` passes the
original bytes to the filesystem. Normal UTF-8 paths use the existing managed
operations. If the Linux raw argv snapshot is unavailable, a possibly lossy
argument cannot be used as a path. Archive entry names still require valid
UTF-8, independent of the outer filesystem path.

The existing wire `cwd` field is a JSON PathBuf; both Rust and C# reject an
unrepresentable working directory instead of dispatching a relative operation
against another path. The Rust CLI also completes some output operations (such
as `pack` and `unpack`) before trying to serialize the output PathBuf. When that
output contains non-UTF-8 bytes, both implementations leave the committed
artifact in place, print the daemon's existing uncertain-outcome error, and
exit `1`. They do not publish a JSON `path` containing replaced characters.
The cross-runtime Native AOT check exercises input/output names, path collisions,
ordinary UTF-8 filenames containing U+FFFD, and this post-commit behavior.

The state-root variables are a different boundary from argv.
`AMAIL_HOME`, fallback `HOME`, and the Linux legacy `XDG_DATA_HOME` lookup
follow [Rust's native environment strings](https://doc.rust-lang.org/std/env/fn.var_os.html).
The managed environment reader had selected the literal U+FFFD directory
instead of the byte-named state root. The C# port now preserves those bytes
through directory creation, daemon endpoint publication and native file
locks. At the SQLite boundary a [filename URI](https://www.sqlite.org/uri.html)
percent-encodes the original bytes instead of substituting characters; valid
UTF-8 paths retain the previous provider inputs.

Keep the native and serialized boundaries distinct. Rust can start, probe and
stop the daemon in a byte-named home; an ordinary forwarded command then
fails because v1 JSON cannot represent the home path. The replacement does
the same, including cross-runtime status and stop on the original endpoint.
An existing legacy database can migrate from a byte-named source, but the
legacy snapshot destination still requires Unicode. On a filesystem refusing
the raw name, the command must fail rather than touching a similarly named
Unicode directory.

On Unix, parent components must be resolved after following an earlier
symbolic link. The [.NET path implementation](https://raw.githubusercontent.com/dotnet/runtime/v10.0.15/src/libraries/System.Private.CoreLib/src/System/IO/Path.Unix.cs)
collapses parent components lexically before some managed filesystem calls,
whereas [kernel pathname lookup](https://man7.org/linux/man-pages/man7/path_resolution.7.html)
follows the link first. Mixing the two sent configuration, locks and ZIP
publication to different directories even when stdout reported success.
`RuntimeConfig` now keeps the configured home spelling for v1 IPC and JSON,
and resolves an exceptional state path once per process before local access.
The daemon binds accepted requests to that resolved state path. For archive
inputs and outputs, the existing byte-native filesystem path also handles
parent traversal. Ordinary paths and Windows retain their existing paths
through managed I/O.
Directory checks on the native path inspect metadata rather than opening a
directory for reading: search and write permissions suffice to create a
known child, even when listing the parent is disallowed.
