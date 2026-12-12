# Product validation and release status

This is the single current acceptance ledger. Historical reviews/experiments are
in Git history, not competing current-state documents. Evidence recorded on
2026-10-02 is not a fresh inventory or permission to repeat production actions.

## 2026-12-12 — Contact monitoring and outbound recovery

[Refresh 48983826814](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48983826814)
recorded healthy routing at 14:10 UTC. At source `f907230`,
[staging](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48984130894)
and [production](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48984220294)
applied only Mail D1 migration 0022. Production read back the revised view,
removed failure triggers and complete migration history at 14:14 UTC. Global
policy remained allowed, contact readiness was 1 and the live API and release
checks passed. Staging remained held. The v0.5.1 Workers and clients stayed in
place. This confirms service-level admission, not a recipient delivery.

## Runtime rewrite — production TypeScript

On 2026-12-01, [production run 46571353788](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46571353788)
activated and independently read back all five TypeScript Mail Workers on the
exact module bytes from [checked producer 46515439009](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46515439009),
artifact `15424222670`, source `a5f114b5e09bedca210d9c6a26e63992c8e9192b`.
The new graph uses the same D1 schema 0020, D1/R2 binding targets, Queue
ownership, Cron, direct routing and outbound policy. The two staging-only
or dormant peripheral roles were not deployed. Public `/health` returned
`ok`, service `0.3.1`, API `2`; this health check is not a mail-delivery test.

[Inspection 46571165585](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46571165585)
recorded the five Rust predecessors for rollback in
[journal 15450602329](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46571165585/artifacts/15450602329).
The apply consumed that same predecessor checksum. The
[apply journal 15450587619](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46571353788/artifacts/15450587619)
and [receipt 15450557668](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46571353788/artifacts/15450557668)
agree for all five roles. The original receipt is admitted unchanged at
[`infra/release/typescript-production.json`](../infra/release/typescript-production.json).
Earlier inspections `46570754575` and `46570995823` made no provider writes:
three read views omitted opt-in Cloudflare Issues for the trace sink. The
inspector now recognizes omitted and explicitly disabled Issues without
changing the deployed capture settings.

## Runtime rewrite — staging candidate

The five active Mail staging roles switched from Rust/Wasm to the TypeScript
candidate in [run 46446922811](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46446922811).
The original checked source `fe0c37dacab9d4b6a9dfa84ef446b67f4d6c14cc` and
[producer run 46444908316](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46444908316)
supplied the five already-uploaded and verified modules. The initial deployment
stopped after the trace-sink POST because its response did not have the
serving-list shape. Readback proved that exact sink version was already serving;
the resume never uploaded again or replayed that POST. It switched only events,
API, ingress and maintenance, then verified all five active versions plus
domains, queue ownership, capture settings and Cron. The immutable recovery
receipt is artifact `15392466629`. No schema, bindings, routes, queues, or
production resources were changed. The independent role monitor and Identity
test inbox were not switched by this operation.

The producer passed the seven-role Worker contracts, five native Native AOT
runner jobs, Windows Chromium approval/device credential flows, and the
isolated combined HTTPS journey. The recovery's actual staging Windows step
stopped at checksum parsing before invoking the client; it was not a hosted
real-user acceptance result. The public release at that point was Rust v0.4.0.

[Run 46447704811](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46447704811)
later activated the corrected HTML renderer in API `d3c994b5-c109-4714-8a20-e60e90c127f6`
and maintenance `e4623740-6896-4e8e-a769-1cde5d4beb19`. The same tested bundle
contained byte-identical events, ingress and trace-sink modules; readback
retained their existing deployments. All five roles and their topology were
verified again. The update receipt is artifact `15391947065`.

The deployed versions were read back before and after real Windows acceptance
in [run 46450094776](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46450094776).
That workflow used original Windows package artifact `15393830266`, not a
rebuild. Its executable SHA-256 is
`3004250f3d99bca15a40dafc4ecc66e2116fb9e6501e0e3278aa33780bffa9a6`, the same
binary that passed the producer's isolated Chromium approval and device journeys.
Receipt `15394096547` records real staging Identity approval and protected local
credential persistence, denial without a native session, billing short-code
navigation and cancellation without changing entitlements, cloud/local profile
release, and native/browser revocation. No spending or production changes.

The shared Native AOT build later exposed an early Windows timer wakeup in the
synthetic local-expiry case. Source `0a82ad4` waits until the monotonic clock
admits another poll; the existing assertion still requires zero token requests.
[Run 46453458761](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46453458761)
passed all seven approval and thirteen device cases for Windows package
`15395410980` (browser receipts `15394918259`). The archive, simulated browser
receipts, and [real staging retest 46454177913](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46454177913)
all identify executable SHA-256
`58d59d7c6ee01175b1bbe6ddd8477f50daa006b211528aae092239ba64532d39`.
Real-user receipt `15394754758` passed the same checks and cleanup without
changing any Worker version. The corrected Linux x64 package also passed the
isolated HTTPS journey using the same staged API module and a disposable
Secret Service; a separate Linux expiry probe processed sixteen one-second
grants with a two-second polling interval and captured zero token requests.

The follow-up candidate [46454177854](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46454177854)
passed all five Native AOT jobs, the Worker contracts, and the isolated HTTPS
combination on the shared release build path. Neither that source-only run nor
the Unix path work below changed any staging Worker deployment.

On Linux, the published Rust v0.4.0 CLI/daemon and the revised C# Native AOT
CLI/daemon both passed the byte-native path journey. It covered distinct raw and
literal replacement-character names, pack/unpack with raw input and output,
legacy post-commit reporting for an output PathBuf unrepresentable as JSON,
and rejection of a lossy working directory before command dispatch. The Rust
frontend also sent a raw path through the existing v1 channel to a resident C#
daemon. Two isolated HTTPS runs against the exact staged TypeScript API module
confirmed byte-identical ZIPs for sync, read and mailbox export to raw paths,
with no implicit mark-read or external provider calls. These Linux results do
not establish behavior on macOS filesystems that reject non-UTF-8 names.

The first hosted Unix path run [46459476579](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46459476579)
passed Windows, macOS Intel/Apple Silicon and Linux x64, but caught a Linux
arm64 directory-open error in the rewritten path check. The arm64 Linux UAPI
overrides `O_DIRECTORY` and `O_NOFOLLOW` relative to x64. The correction also
uses the linked .NET native layer's fixed-signature create and directory-entry
operations rather than relying on Darwin arm64's variadic argument placement
or platform-specific `dirent` layouts. The corrected Linux x64 Native AOT
binary passed the raw path and no-overwrite contracts again.

[Run 46460473098](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46460473098)
passed all five Native AOT targets, all Worker boundary checks, and the isolated
combined journey. Linux x64 and arm64 exercised byte-native paths against the
published Rust executable. Both macOS runners exercised a native UTF-8 name
containing U+FFFD; their filesystem refused creation of a non-UTF-8 filename,
so the run does not establish byte-name behavior on other macOS filesystems.
An independent extraction of the shipped Linux x64 archive passed the combined
HTTPS journey with the checked Worker bundle; its modules, runtime configuration,
and SQL migration hash map were identical to the bundle already on staging.

The exact Windows package `15399880186`, its seven browser approval and thirteen
device checks (`15397554911`), and the successful
[real staging run 46461121213](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46461121213)
all match executable SHA-256
`b2342029fd02d56b99ef2cd2fb3bd7649f4764fe25186901aef47f9a43cd39af`.
The real staging receipt is `15399515689`; cleanup completed, spending remained
unchanged, and both readbacks matched the existing staging Worker versions.

The ordinary release assembler produced the
[Native AOT preview](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46462642738/artifacts/15398747331)
without rebuilding the accepted Windows, Linux, or macOS archives. Each of the
five downloaded archives is byte-for-byte identical to its hosted producer
archive; all six files, including the Agent Skill, pass the assembled
`SHA256SUMS`. `PREVIEW-PROVENANCE.json` links the archived inputs to the
successful native, browser, and staging runs. The tag, production checks,
public Release, and public site were not changed.
The [later assembly run](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46467031422)
verified that extending the isolated outbound witness does not invalidate the
retained preview: the provenance and all five native archives still match
the original bytes and all six release checksums pass.

[Staging run 46463325338](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46463325338)
also passed real Windows native browser PKCE, Mail authorization and the
read-only discovery/policy/events checks with the same executable. Permanent
alias creation returned `409 address_limit`, before any SMTP submission. D1
and routing readbacks found no test alias to remove; the checked Worker
versions were unchanged.

[Staging run 46463867242](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46463867242)
reused the same Windows executable, with a run-owned temporary alias instead
of changing the account's permanent quota. Real native PKCE and two SMTP
submissions passed through the retained TypeScript ingress and Mail API.
The native CLI and daemon verified the SMTP receipts, message and reply
metadata, ZIP/body/inline/attachment contents, composed searches, explicit
read-state changes, and deletion. Cleanup retired the exact alias and route,
verified no active fixture mail remained, released the owned user profile,
and stopped the daemon. The before/after readbacks matched the same deployed
Worker versions. Content-free receipt [15399509427](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46463867242/artifacts/15399509427)
binds this result to executable SHA-256
`b2342029fd02d56b99ef2cd2fb3bd7649f4764fe25186901aef47f9a43cd39af`.
This inbound receipt does not establish amail outbound provider acceptance.

The exact checked Linux x64 preview executable
(`89db9409a231104c4771a62ca3a5ee7543f37f21b0f1c42a070b8d1048d65a71`) and
staging-equivalent API module
(`d84c2d65610feef6703ca97fa86d0dbcd1d78b514a3a6933f3d9c4935e77511c`)
also passed the isolated outbound HTTPS journey. Held policy reached neither
the provider fixture nor the send journal. After a partial 202 response, the
published Rust v0.4.0 daemon recovered the original C#-created key and send ID
from the same home; C# then read the Rust-written local receipt and retrieved
the exact original outbound ZIP. The journey also passed with C# alone
recovering after daemon restart. Changed payloads and repeated unknown outcomes
made no extra provider calls. The fixture observed exactly one call for each
of two intents, including binary attachment bytes and the deliberately
ambiguous provider response. This uses a local Email binding adapter and real
workerd D1/R2, not provider acceptance or live delivery.

The expanded test was promoted into the ordinary candidate workflow.
[Run 46465742989](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46465742989)
exposed a browser-fixture problem: mutating a read-only DOMException message
obscured the original failure on Windows. The corrected fixture keeps the
original cause and one bounded loopback timeout without relaxing its approval
or origin assertions. [Run 46467174998](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46467174998)
passed all five Native AOT jobs, the Worker contracts, the Windows browser
journeys, and the isolated HTTPS recovery job. Its combined receipt
`15402510851` is byte-identical to a separate run using its exact Linux
executable and the staged API module.

[Staging run 46466864783](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46466864783)
then used the exact accepted Windows executable
(`b2342029fd02d56b99ef2cd2fb3bd7649f4764fe25186901aef47f9a43cd39af`) for
one live native self-send on the protected synthetic account's existing
managed permanent mailbox. The preflight proved the literal retained route,
included allowance and disabled overage. One scoped grant was consumed under
unchanged global hold. A positive provider receipt admitted same-key replay,
which returned the same local message and provider IDs. The actual delivered
event matched the indexed event and recipient, and the self-delivered message
had the expected header and ZIP/body contents. The task-owned messages were
removed; the baseline mailbox/route was left in place and the owned lease,
profile and daemon were released. Both readbacks matched the same TypeScript
Worker versions. The content-free
[receipt 15402845014](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46466864783/artifacts/15402845014)
attests only to the isolated staging realm, not production outbound admission.

The two independent staging Workers switched to the same checked TypeScript
artifact `15393415259`. Each run read back the exact module and serving
version, with private routes closed:

| Role | Verified deployment | Serving version | Receipt |
| --- | --- | --- | --- |
| Role monitor | [46451952622](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46451952622) | `288e0a6e-3955-45c4-a915-84c9bf6cf26a` | `15394587452` |
| Identity test inbox | [46452194059](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46452194059) | `61a2549f-0c3c-4787-ac25-584911f2455f` | `15394881356` |

Role monitor's automatic capture was explicitly restored to the checked source
policy before the version switch; its existing five-minute Cron, D1 binding,
and detached Mail trace Queue state were preserved. The inbox had capture off
in the authoritative Worker resource and needed no settings mutation. These
two receipts attest provider state, not after-switch delivery of live probe
email. Both roles passed isolated event fixtures on the promoted Worker build.

The [Native AOT release build](../.github/workflows/release.yml) is wired for
subsequent stable versions without renaming the five public archive targets.
Linux x64 was verified with an isolated v0.4.1 version bump, including package
and extraction, Rust interchange, and daemon/profile behavior. Public release
still requires same-run Windows staging evidence and separately admitted exact
production TypeScript modules. Published Rust v0.4.0 and production were not
changed by the rewrite staging work.

HTML-only drafts with a preformatted tab exposed a visible mismatch with the
released Rust CLI: C# retained the tab in `body.txt`. The corrected Native AOT
version matches the released CLI's eight-display-column padding, including
leading/trailing tabs, wide/combining characters and wrapping, and preserves
the original `body.html` bytes. The
[five-platform producer 46471147864](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46471147864)
passed the differential archive check and isolated HTTPS journey. Its Worker
manifest file map is identical to the already staged production-plan candidate.
The exact Windows executable passed
[real staging device acceptance 46472023912](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46472023912)
with the same staging versions before and after, and cleanup completed.
[Preview artifact 15404895269](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46472473555/artifacts/15404895269)
is the refreshed unpublished bundle: all six checksums pass, and all five
native archives exactly match their checked producer files.

The manual TypeScript production lane was rehearsed locally using the exact
checked Worker artifact and production TOML, with a stateful Cloudflare response
fixture instead of live production calls. Inspection submitted no writes; the
happy path uploaded and matched every module before the first activation. The
same harness blocked changed predecessor fingerprints, corrupt upload readback
and post-upload graph drift. A simulated deployment with a lost acknowledgement
remained an unresolved journal intent and did not replay the request. This proves
the control flow, not current production graph admission or a serving receipt.
The protected production workflow was not dispatched.

The next rehearsal reproduced a cross-run failure: a lost upload
acknowledgment can leave the original serving checksum unchanged. The normal
apply now admits the original completed inspection run, its typed journal and
the earlier operation journals under the existing writer lock. Offline tests
reject replay after a lost upload even with a newer inspection that observes
the same pins, and reject unproven or expired history. This is a production
workflow prerequisite, not live production evidence.

The isolated archived Rust comparison exposed ordinary MIME header leading
padding and a bare quoted local part being stored differently in TypeScript.
The [checked rollout 46474069588](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46474069588)
passed the MIME/Worker and five Native AOT jobs, the isolated combined journey,
and the same-run Windows staging identity check. This replaced only the staging
API (version `9c10089c-e128-437b-a0df-8962ff0dc67b`); the other six module
digests and deployment inputs were unchanged. The provider's rollout journal
`15404553482` shows the retained Mail roles and exact API activation.
[Preview 15404328362](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46475313417/artifacts/15404328362)
contains the same-run checked five archives; their checksum list and bytes
matched after independent download. This narrow correction did not yet cover
grouped or mixed quoted recipients and malformed encoded-word cases.

Mail witnesses [46475482207](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46475482207)
and [46475489916](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46475489916)
then passed against the updated staging API with the identical Windows binary
from rollout `46474069588`. Receipts `15407080078` and `15405912574` attest
real scoped inbound and self-send, including feedback, replay and cleanup.
That candidate plan retained the independent monitor's original proof because
the module, config and migration inputs were byte-identical. The production
workflow was not dispatched.

The next correction uses the archived Rust Worker (producer `42070608438`) as
the compatibility oracle, not the standards' idealized behavior. The exact
TypeScript Worker artifact `15406442866` matched that oracle for 50 `To`, 50
`Reply-To`, and 24 `Subject` ingest fixtures in isolated workerd. The subject
checks compare the stored D1 value and the R2 archive manifest; the direct
decoder also matched the Rust `mailparse 0.16.1` dependency for 4,032 inputs.
The previous Worker differed on 17 `To` and 10 `Subject` cases in those sets.
The distinguishing cases are retained in the
[archive](../workers/ts/test/archive.test.mjs) and
[header](../workers/ts/test/mime-header.test.mjs) regressions.
The correction is confined to inbound projection, not outbound delivery
addresses or the SMTP envelope. Rollout
[`46478880801`](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46478880801)
changed the staging API (version `d415b2e0-42a6-41a7-8c24-76816370c1a8`) and
maintenance (version `cc3a5fc6-f5cb-4971-aa5d-4f5451f9163b`) modules. Journal
`15407153237` records the unchanged trace sink, events and ingress deployments.
The other five Worker modules are byte-identical to the preceding candidate.
The independent role-monitor proof remains valid.

The same source snapshot fixes local C# configuration lookup: a genuinely
missing `config.toml` still selects defaults, while a directory at that path
reports the operating-system error instead of starting the daemon with the
wrong profile. The checked Native AOT Linux x64 executable matched the released
Rust executable for both cases and when the file is a dangling symbolic link.
All five hosted Native AOT jobs and the isolated combined journey passed;
both independently downloaded macOS archives still declare a 12.0 Mach-O
minimum. This validation does not replace the existing pre-12 Rust option.
The same-run [Windows device receipt](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46478880801/artifacts/15407174025)
matches the exact binary used for the
[refreshed preview](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46481959504/artifacts/15405979563).
All six preview checksums passed and the five archived binaries match the
original producer bytes. Public release and production checks were skipped.

On staging, [scoped outbound run 46479823960](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46479823960)
passed with the same Windows binary: one provider acceptance, idempotent
replay, feedback, self-delivery, and cleanup. Its receipt is `15406589919`.
The first extended inbound attempt `46479817756` received two successful SMTP
DATA receipts but timed out on exact subjects. [Readback 46481827778](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46481827778)
proved the temporary route was absent, the alias was retired, and D1 had no
active or residual messages. This cannot reconstruct the original headers:
temporary-alias release atomically fences subsequent writes and scrubs existing
headers before scheduled cleanup. The revised probe correlates provider
Message-IDs while the alias is live, then tests subject, recipients, archive and
search independently; cleanup checks retirement and content scrub, not erased
subject values. It uses CRLF wire framing and a registered UTF-7 encoded word
with a stable decoded subject, while malformed adjacency remains a direct
archived-vs-candidate workerd regression.

The revised [inbound run 46482606879](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46482606879)
passed: the two SMTP receipts matched exactly two CLI-visible messages, with
the expected archived headers, ZIPs, relation search, explicit read/delete,
and independently verified temporary-route retirement and D1 scrub. Receipt
`15408262786` binds the same Windows executable as device and outbound
acceptance. Stage serving versions matched the checked artifact before and
after both live mail runs. The refreshed offline production candidate plan
incorporates the two receipts; production was not contacted or changed.

The [public Rust compatibility run 46483900875](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46483900875)
used the exact Windows executable extracted from the published v0.4.0 archive,
not the Native AOT candidate. It passed the same real staging native login,
two-message SMTP, MIME, ZIP, relation search and temporary-route cleanup
journey. The five TypeScript serving versions matched the checked bundle
before and after. The [distinct receipt](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46483900875/artifacts/15408592770)
is pinned separately in the offline production plan: it proves existing
clients need not upgrade for the tested inbound contract.

The installed Rust CLI also accepts `--human` and `--machine` inherited from
different command levels, while rejecting a same-level conflict. The C#
correction matches an exact Linux comparison across 125 three-level
placements and forwards the mixed modes to a resident daemon. The
[five-platform candidate 46484188216](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46484188216)
passed the native differential and combined HTTPS checks; its 35 Worker
members are byte-identical to the checked staging bundle. The
[macOS manual](../site/src/pages/manual.md) now checks the archive and launches
the candidate before replacing the installed executable. An incompatible
Mach-O, failed version command, incorrect version and stale checksum all
preserved the previous file in the local install fixture. The split Linux
client/daemon prototype is a separate measurement, not these release assets.

The separate product entry points now build as an additive Native AOT layout.
The [split candidate 46487107535](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46487107535)
passed all five native platform jobs, including exact sibling-process
readback, missing/incompatible companion handling, and Windows approval and
device smoke tests. On Linux, an independent install from the package
matched both executables byte for byte and passed the published Rust
handoff suite, authenticated stop, and lock-blocked legacy SQLite/config
migration followed by successful recovery. The installed pair also passed
all eleven isolated HTTPS checks against the checked staging API module,
including pending-send recovery after restart and Rust rollback. The same
source's default standalone archive still installs just one executable
and passed the existing Linux differential contract. Independently downloaded
split archives passed all five checksums and exact-member validation. Both
programs in each macOS architecture's archive declare a 12.0 minimum;
splitting does not change the pre-12 support boundary.

The same split run then passed live Windows Identity device login and clean
revocation, followed by real SMTP (two receipt matches), archived header
values, ZIP and relationship search, address retirement, and D1 cleanup.
The [paired receipts](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46487107535/artifacts/15410433433)
record both executable hashes from the exact Windows archive. Staging
matched the checked TypeScript files before and after; no Worker deployment
was attempted. The initial assembler inherited a skipped provider deploy.
[Assembly-only run 46490026893](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46490026893)
reused the five exact checked archives and the original receipts without
rebuilding or replaying mail. The
[split preview](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46490026893/artifacts/15410998066)
has those five unchanged archives, their checksums and paired executable
provenance. Production and the public Release were untouched.

The standalone [0.4.1 candidate](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46492453372)
passed all five native platforms, combined HTTPS and real Windows device
login and cleanup. The corresponding
[unpublished release preview](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46493525259/artifacts/15412788982)
passed all six checksum entries; its five native archives match the producer
byte for byte. It was tested against the then-serving TypeScript bundle and
does not attest any future Worker change. The Astro candidate site and a
simulated published render both passed the 0.4.1 gate, including exact asset
names and the retained v0.4.0 Rust fallback. Public v0.4.0 is unchanged.

The 0.4.1 C# candidate also restores unordered-list text previously dropped
when HTML generators wrap or embed list content without a direct `li`.
Fifteen actual draft ZIP fixtures compare exact text and untouched HTML with
the public Rust binary. Ordered lists retain their different direct-item
rule.

The separate TypeScript search correction matches the pinned legacy
[`regex-syntax` semantics](https://docs.rs/crate/regex-syntax/0.8.11) for
padded counted repetitions, spaced lazy suffixes in extended mode, and
braced Unicode scalars with Unicode character classes disabled. Before the
fix, the checked Worker rejected two accepted queries and returned an extra
hit for the third. The corrected Workerd HTTP API matched the archived
Rust result codes and exact hit IDs in all seven queries, including the
three upcoming live SMTP search cases. A direct engine comparison matched
23,040 counted-grammar and 1,288 curated syntax trials. Type checking and
the 16 Worker component tests passed. This is separate from the preceding
0.4.1 native preview.

The [0.4.1 split candidate](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46493322425)
passed all five native targets, the isolated HTTPS journey, real Windows
device and ownership-scoped inbound use, and assembly. The documented
PowerShell install/rollback itself selected the physical new `amaild.exe`,
then restored the old binary and exactly the preceding PATH of the same
PowerShell process. Wrong and missing checksums left the old daemon running.
The [unpublished split preview](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46493322425/artifacts/15414285720)
matches all five original archives byte for byte. Both macOS programs still
declare macOS 12.0 as their minimum.

The subsequent [regex rollout](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46493992013)
changed only `api.mjs` out of 35 artifact members. The Worker deployment job
verified version `d2013c0a-0044-4b6d-99dc-9c6c961266b4` on staging and retained
the other four active Mail versions. The same hosted Worker bytes match
archived Rust at the Workerd HTTP boundary. That run does not qualify as
an accepted five-platform native producer: an independent macOS arm64
first-use `profile list` race exited 1 without captured stderr, although both
0.4.1 previews with the same native inputs passed that runner. A bounded
Linux replay (60 clean homes, six simultaneous clients on one CPU per
home) did not reproduce it. The fixture now reports bounded synthetic
stderr rather than masking the reason; no runtime retry or relaxation was
added. The new staged bytes required new live evidence.

On those new staging bytes,
[0.4.1 C# inbound acceptance](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46495448263)
matched both SMTP receipts and verified the three legacy regex cases using
the actual archived signal and reply. The receipt `15415056149` binds both
the MIME and regex fixtures; cleanup and before/after serving readbacks passed.
The [public Rust v0.4.0 replay](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46495616938)
also passed these same cases, both SMTP receipts and cleanup on the unchanged
staging versions. Its independent receipt is `15414512910`.
The [real outbound replay](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46497095945)
verified one provider acceptance, idempotent replay, feedback and
self-delivery, then cleanup (`15413598779`). The refreshed offline production
plan pins all three receipts, the verified staging versions and exact module
bytes. It is not a production serving receipt.

The next HTML-only candidate separately fixes an empty-link difference in
both surfaces. `amail pack` matches the published Rust `html2text` 0.13
behavior in 16 exact draft ZIP cases: a link with only direct whitespace
disappears (`AB`), an anchor without `href` still separates text (`A B`),
and surviving wrapped content can retain a link reference. In the Worker,
31 relevant real Workerd inbound cases match the archived 0.16 renderer.
The complete bundled ingress-to-archive fixture fails against the previously
staged bytes (`A B`) and passes on the corrected bundle (`AB`), including an
authenticated search hit and an HTML-only download (no synthesized
`body.txt` member). Three malformed Worker block/anchor cases and one C#
whitespace-only paragraph inside an anchor still differ in block layout.
The [HTML projection rollout](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46499946176)
changed `api.mjs` and `maintenance.mjs` out of 35 artifact members. The
[deployment journal](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46499946176/artifacts/15419635291)
verified API `ebe4fc94-6407-48af-9a51-14ee34701319` and maintenance
`fb588c44-a0a2-47e9-a046-ae9002f3a6ef`, with the other three Mail roles
unchanged. The exact deployed modules match the local Workerd candidate.
All five standalone Native AOT targets and the combined HTTPS test passed
in that producer. Its separate standalone online job was canceled before it
ran any steps when the split online job entered the default staging queue.
The newer standalone producer is not an admitted release preview. The
[independent C# inbound witness](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46500824514)
used the exact checked Windows executable anyway and passed real SMTP,
search, archive, cleanup and serving-version brackets (receipt `15417333374`).

The [preferred split candidate 46500795842](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46500795842)
passed five native builds, isolated HTTPS, the documented Windows install
and rollback, and real Windows device login and inbound SMTP, search, archive
and cleanup on the unchanged staging deployment. Both Windows receipts
bind the same client and daemon hashes. All five archives in the
[unpublished split preview](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46500795842/artifacts/15419587049)
match the original checked archives byte for byte. All four Mach-O members
declare macOS 12.0. No production service or public release was modified.

The [public Rust inbound replay](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46502364034)
and the [one-acceptance outbound replay](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46503507391)
also passed against those exact staged versions. The refreshed offline plan
binds both receipts (`15419548781`, `15420190726`), the C# inbound receipt,
and all 35 checked Worker members. It does not attest production serving.

A controlled six-request v1 admission burst against the published Rust and
the checked C# daemon independently returned pre-execution busy ACKs on both
(9/30 and 10/30 respectively); every admitted request succeeded. The
concurrent-start fixture now distinguishes that exact outcome, verifies
rejected synthetic reads after the burst drains, and checks that the same
daemon remains active. All other errors still fail the test. This does not
identify the earlier macOS failure, which did not preserve stderr.

The next candidate closes the recorded block-boundary differences. The C#
renderer now separates eager block starts from deferred ends; 70 actual
draft ZIP comparisons against the public Rust executable match (22 differed
before), and the permanent CLI contract gained 28 related cases. The TypeScript
renderer discards empty projected paragraphs and filters description-list
children. Its sanitizer uses the legacy div fragment context: templated
fragment parsing would incorrectly retain orphan table rows/cells. Exact text
projection and archived `body.html` match in 68 Workerd cases against the
archived Rust Worker. The full ingress integration reproduces the previous
`AB` vs `A\n\nB` difference and checks the corrected stored ZIP bytes.

HTML without a stylesheet parses directly as a fragment. With a stylesheet,
CSS selectors run on the original document before fragment repair, preserving
old styling when invalid nested tables move: simply forcing standards-mode
parsing before selectors drops the original match. In 40 alternating pairs
of 20 local inbound-archive calls, compared with the checked predecessor,
the within-pair median changed by +0.024 ms/message for short HTML,
-0.082 ms/message for 120 unstyled links, and +1.28 ms/message for 60
stylesheet-affected links. These are local end-to-end archive measurements,
not Worker fleet latency estimates.

The [block projection rollout](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46507087699)
passed the hosted Worker gates and changed the same two modules, API and
maintenance. The exact deployed bytes match the locally tested modules. The
[deployment journal](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46507087699/artifacts/15421287633)
verifies API `dcaccbbc-55b2-4d03-ae73-13aa5f160652` and maintenance
`ea839b0b-cfac-4580-8aee-2765757aa290`, with the other three roles unchanged.
That run's macOS arm64 job was never assigned a runner and ran no steps;
its combined and online jobs were skipped. The independent release rehearsal
below exercised the same source on arm64. Locally, the exact Linux x64 split
release pair passed all eleven HTTPS checks against the staged API module,
including restart recovery and Rust rollback; this is separate evidence,
not a completed combined job on the canceled run.
The [independent C# inbound replay](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46509167818)
passed SMTP, archive, search, cleanup and serving brackets on those exact
versions using the staged producer's checked Windows executable. The
[public Rust inbound replay](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46510187605)
and [outbound replay](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46510390563)
passed on the same pair of Worker versions. Outbound proved one provider
acceptance, idempotent retry, feedback, self-delivery and cleanup. All three
receipts and all 35 Worker members are pinned by the updated offline plan;
no production serving receipt was created.

The [non-publishing release rehearsal](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46507093304)
built and exercised the standalone and split layouts on Linux x64 and arm64,
macOS x64 and arm64, and Windows x64. The Windows builder ran the versioned
install and rollback guide. The same-run Windows archives passed real device
login independently; the standalone and paired receipt hashes match the
executables inside their archives. The
[assembled bundle](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46507093304/artifacts/15421467962)
contains ten platform archives plus the Agent Skill and one verified checksum
manifest. All five split archives have exactly the expected members. All four
macOS split executables declare a 12.0 load floor; these hosted runs do not
exercise macOS 12–14. The public Release and production were untouched.

The next candidate restores legacy configured HTTP URL spellings. The public
Rust binary accepted percent-encoded host labels, nonstandard HTTP authority
slashes, a trailing backslash, and embedded ASCII tabs; the prior Native AOT
candidate rejected eight of 40 actual status/config fixtures. The updated
candidate matches all 40, including rejection of encoded delimiters, and
stores and displays the same raw configured strings. Adapting the parsed
HTTP URI only after appending the request path is important: a legacy trailing
backslash plus `/v1/messages` is a double slash on the wire, not a normalized
single slash. Credential and profile identity keys keep the raw issuer and
configuration. The isolated HTTPS journey uses an escaped Mail host with the
legacy slash form and an alternate loopback callback spelling; all eleven
checks passed including actual login, archive export and Rust send recovery.
The canonical absent-daemon status benchmark's paired median changed by
`+0.17 ms` over 60 alternating Linux x64 pairs.

At the MIME boundary, the previous bundle produced phantom container
attachments when the first delimiter was already closed, and accepted
unpadded Base64 while rejecting valid legacy concatenated padded strings.
The corrected bundle matches the archived Rust Worker in 62 real Workerd
transfer/container comparisons and five actual R2 ZIP entry comparisons.
The permanent ingress fixture checks byte-exact attachment content across
independently padded Base64 segments and no archive asset for an empty
multipart container. The predecessor rejects that fixture. In 40 alternating
pairs of 20 local inbound-archive calls, a short memo cost `+0.002 ms` per
message and a 70 KB Base64 memo `+0.085 ms` per message (paired medians).

The first hosted attempt stopped before staging after the telemetry fixture's
external uploader hit `EPIPE` while Workerd rejected a still-streaming oversized
body. The replacement fixture constructs the same no-Content-Length stream
inside Workerd and asserts the exact rejection and exact-limit positive
control; it passed on archived Rust and bundled TypeScript before dispatch.
The [focused Mail rollout](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46515439009)
passed that gate and changed only `api.mjs` out of 35 artifact members. The
[deployment journal](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46515439009/artifacts/15425481081)
verifies API `438fafcc-ebbe-46e7-8192-f1125d73f607`; the other four Mail roles
were reused. The focused run's separate Windows device job failed during
approval-phase assertions after initial authentication and completed its logged
cleanup; the detailed diagnostic was not retained, so the exact assertion
is unknown. The [independent device replay](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46516559435)
passed with the same exact Windows executable and Worker readback before
and after. The checked Linux x64 split release pair also passed all eleven
isolated HTTPS checks with the exact deployed API module.
The [C# inbound](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46516711534),
[public Rust inbound](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46517585174)
and [outbound](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46519356152)
witnesses passed against those same staged versions. Outbound verified one
provider acceptance, idempotent retry, feedback, self-delivery and cleanup.
The refreshed offline plan binds all three receipts and every checked Worker
member; it is not a production serving receipt.

The [next dual-layout release rehearsal](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46513786676)
passed four target jobs but could not acquire the macOS arm64 runner on
either attempt; neither arm64 attempt executed any steps. A
[focused macOS 15 Apple Silicon run](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46519463553)
passed the missing standalone and split checks with unchanged application and
archive inputs. Locally assembling the ten checked archives from those runs
plus Agent Skill passed the eleven-name/hash check and exact split member check.
Both Apple Silicon executables still declare a macOS 12.0 load floor. The
normal native matrix now uses the verified macOS 15 Apple Silicon image. That
local assembly demonstrated five-platform build and compatibility, not real
device acceptance for its Windows binaries: those hashes differ from the
independently staged Windows executable.

The [reviewed archive rehearsal](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46521530587)
closed that gap without rebuilding. It reused the four successful
platform jobs from attempt 1 of the original run and the successful
Apple Silicon supplement. Both original Windows ZIPs passed real staging
Identity device login, denial, Billing handoff and cancel, and cleanup.
The [device receipts](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46521530587/artifacts/15426419875)
identify the standalone client (`2062ec4ecb89…`), split client
(`52467b554045…`) and split daemon (`858922a40aed…`) separately.
The workflow confirmed the pinned Mail Worker serving versions before and
after the two journeys.

The [unpublished preview](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46521530587/artifacts/15426872738)
contains eleven archives (five standalone, five split, and Agent Skill) and
`SHA256SUMS`. A separate download verified the complete inventory and
checksums, compared all ten native archives byte for byte with their originals,
and matched the two receipt hashes to
[the provenance record](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46521530587/artifacts/15427237508).
Compared with the standalone archives, the split archives are 25–29% larger
compressed (1.6–1.9 MiB more across these five targets); these figures measure
download size, not process latency or memory. This was an unpublished preview,
not the original run retroactively passing or tagged publication. The release,
production and site jobs were skipped. macOS 12–14 still lack live execution
evidence; the loader's 12.0 floor is not runtime acceptance.

Source `0b3edac` later fixed a state-root compatibility issue: a raw Unix
`AMAIL_HOME` or `HOME` previously opened the different U+FFFD directory.
The released Rust reference and the replacement now cross-probe and stop
each other's daemon in the original byte-named home. They still fail before
dispatch when the v1 JSON path is unrepresentable, and both keep the pending
marker when a legacy snapshot destination is not Unicode. Linux also migrates
a byte-named `XDG_DATA_HOME` source under the same refresh lock. The checked
filesystem refusal branch on macOS requires that neither executable touch
the replacement-character directory.

The [next Native AOT rehearsal](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46523653783)
built the changed CLI and daemon; the prior native preview cannot attest this
source. Both layouts passed their published-Rust comparisons on all five
targets, and the [new bundle](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46523653783/artifacts/15428617061)
contains eleven checksummed archives. Both macOS runner filesystems refused
the raw name without touching the Unicode directory. On Linux x64 the exact
split archive (client `ddab3764a2e5…`, daemon `d4613958746c…`) also passed
eleven isolated HTTPS checks against the already-staged API module
(`4a0264795586…`), including lost-acceptance recovery and Rust rollback.
The Worker source and deployed configuration inputs were unchanged.

The same rehearsal completed successfully. Its real staging Windows
[standalone receipt](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46523653783/artifacts/15429196191)
and [split receipt](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46523653783/artifacts/15427904800)
match all three executable hashes extracted from the newly assembled bundle.
Device login, denial, Billing cancel and cleanup passed for both layouts.
The production, GitHub Release and public site jobs were skipped. The
published release at that point was Rust v0.4.0.

Source `73007c0` corrected parent traversal after Unix symbolic links.
The prior C# preview split reads and writes between the
lexical and kernel-resolved directories: `pack` could report the configured
path while writing its ZIP to the lexical sibling. The reference comparison
now seeds distinct state and draft files in both directories and verifies
daemon/profile handoff, the exact printed path, ZIP bytes, unpacking, and an
untouched lexical sibling. On Linux it also checks a byte-named physical
directory behind a Unicode logical name. Independent review found that
opening a directory to check its type incorrectly required list access; the
follow-up `6a01a63` uses the runtime's native stat shim and adds a
searchable/writable, non-listable parent to the comparison.

Both Linux x64 Native AOT layouts passed the reference contract locally.
The isolated HTTPS journey additionally ran with its state and archive
inputs reached via `lexical/link/../home`: the link targets a directory
beside the real home, while the lexical home has a conflicting config.
The fixture passed all twelve checks (including untouched lexical state),
covering credentials, sync/read/export, send recovery, and Rust rollback
against the already-staged API module. No Worker build or deployment
was necessary for this native-only change.

The [final rehearsal](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46527331263)
built both layouts of all five targets and assembled the
[checksummed preview](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46527331263/artifacts/15428794614).
The exact hosted Linux x64 split archive (client `ef2e4cba996a…`,
daemon `e12e8d285f21…`) also passed the twelve-check symlink journey.
The [Windows standalone receipt](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46527331263/artifacts/15430038360)
and [split receipt](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46527331263/artifacts/15431850001)
record successful actual staging device login, denial, Billing cancel and
cleanup. The three executable hashes match the final checksummed preview.
Public Release, production and public site jobs were skipped. This does not
add runtime evidence for macOS 12–14.

The split installation guide now distinguishes this same-run
`release-bundle-v0.4.1` from the other preview formats: the rehearsal bundle
contains the archives and checksum list, with device receipts on the Actions
run rather than `PREVIEW-PROVENANCE.json` in the bundle. A fresh download of
the eleven checked archives was used to run the unchanged Bash instructions
on Linux x64 with an active published-Rust predecessor. The new daemon
started beside the installed CLI, the same Profile survived the switch and
rollback, and the old executable and `AMAIL_HOME` stayed unchanged. A missing
or incorrect digest preserved the old daemon PID and PATH. The same run's
Windows installer tests passed on the unchanged PowerShell snippets.

The same Linux x64 package also ran on glibc 2.34 (AlmaLinux 9.9) without
.NET or network access: both layouts shared their Profile data and the
split `amaild` packed and unpacked a UTF-8 draft. A bare Ubuntu 24.04 image
allowed the old Rust CLI and both new `--version` calls, but the new CLI
aborted without ICU, so the former Bash guide could select an unusable
replacement and stop a working daemon. The updated split and standalone
instructions preserve the old executable and daemon when ICU is missing.
On the same base with only `libicu74` added, the split install and rollback
and the standalone upgrade both retained the old Profile. These tests used
the original archives, not rebuilt binaries. Both site release states
rendered and passed the download contract locally; no site was deployed.

## v0.5.1 agent workflows and refresh recovery — published

- Identity [release 48781658130](https://github.com/kleedaisuki/moesegfault-indentity/actions/runs/48781658130)
  deployed the same checked bundle to staging and production. Both public
  discovery documents advertise the refresh recovery extension; the independent
  readback and original artifact are recorded in the
  [Identity receipt](https://github.com/kleedaisuki/moesegfault-indentity/pull/36#issuecomment-7620456333).
- Mail [producer 48782757091](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48782757091)
  passed the native and isolated HTTPS journeys. Its staging deployment stopped
  after acknowledging the API upload, before requesting a serving change.
  [Recovery run 48785176749](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48785176749)
  verified that exact version, completed the untouched maintenance upload,
  activated maintenance before API, and verified the original Windows package
  with real staging Identity bracketed by serving-version readbacks.
- The [production inspection](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48786141597)
  verified the v0.5.0 predecessor and schema 0021. The
  [protected production apply](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48786432415)
  reused the original checked modules, then verified the changed roles and all
  retained roles, schema, and public protocol. Only maintenance and API changed.
  The original [admission artifact 16522752717](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48786432415/artifacts/16522752717)
  is checked in as the
  [plan](../infra/release/typescript-production-product-patch-v0.5.1.json) and
  [receipt](../infra/release/typescript-production-receipt-v0.5.1.json).

[v0.5.1](https://github.com/kleedaisuki/moesegfault-amail/releases/tag/v0.5.1)
was published at 2026-12-11 21:17:37 Asia/Singapore from tag source
`c019374e6dd7a4a27988b38804030f2bc45010ce`. The
[tagged release run](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48787028780)
preserved successful platform jobs and reran only failed jobs after the
Sigstore Rekor incident. The final attempt passed all five platforms in both
layouts, real staging Windows device acceptance, the live production gate,
published asset byte comparison, and public site smoke. A separate public
download of the Linux x64 split archive matched `SHA256SUMS`; both binaries
reported 0.5.1, and offline discovery exposed the read, reply, and send cards.

## v0.5.0 mailbox leases — published

[PR #126](https://github.com/kleedaisuki/moesegfault-amail/pull/126) merged at
`49a559fb5ae6d00244f96a234357268f0daed7f4`. The production promotion reused
Worker artifact `16401459139` from the
[admitted staging run](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48539795949).
The [read-only production inspection](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48543743962)
matched all five v0.4.1 pins. The [protected apply](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48544081916)
matched that observation again, then applied the single 0021 tail in place.
It verified the exact schema and history before activating API version
`87f78138-d14e-496b-b225-2c01bbebfd8c` and maintenance version
`2f851afc-5844-421f-94ae-943d09c6f31a`. Ingress, events, and trace-sink kept
their existing versions and deployment pins. All five serving modules matched
the staged bundle after activation.

- [Production journal 16406005261](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48544081916/artifacts/16406005261),
  SHA-256 `3c99b53e3d1a2aaa1433058d8ba24373569cb62fd70a6d08950dd39cedcdc3ed`.
- [Production receipt 16405645915](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48544081916/artifacts/16405645915),
  SHA-256 `dc4f29d50755f5578c643eb8c6b2da874ff50bcff2a12279b28392eb78afe6b6`.
  Its bytes are checked in at
  [`infra/release/typescript-production-receipt-v0.5.0.json`](../infra/release/typescript-production-receipt-v0.5.0.json).
- The protected job and an independent public check both observed `200` health,
  `426` for obsolete protocol, and `401` for anonymous resource access. The
  [adopted outbound contact health refresh](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48543298916)
  recorded healthy readback under the existing production policy.

[v0.5.0](https://github.com/kleedaisuki/moesegfault-amail/releases/tag/v0.5.0)
was published at 2026-12-10 20:29:51 Asia/Singapore from tag source
`6cb7df705a5b872e7081d802c8ef58006f536005`. The [tagged release run](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48544892182)
built and exercised packages for five platforms in both layouts, passed the
live production Worker and outbound-release gates, and published the assets
and site. The exact [Linux x64 headless receipt 16405986324](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48544892182/artifacts/16405986324)
has seven scenarios per layout. The [Windows standalone 16403939449](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48544892182/artifacts/16403939449)
and [Windows split 16405218714](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48544892182/artifacts/16405218714)
receipts record real staging Identity and Billing navigation with session cleanup.
The public Linux executables and Windows executables (including split `amaild.exe`)
match those original witness hashes.

An independent download verified all eleven archives against the
[assembled bundle](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48544892182/artifacts/16405722093).
The published `SHA256SUMS` hash is
`272f93df3f168fe576b052648b6a05f58756c0f411ca3a8050f0c3f60988d411`.
Both public Linux x64 CLI layouts listed the same eleven offline Skill topics;
their overview and mailbox Markdown matched the separate Agent Skill ZIP
byte-for-byte. The public home, manual, and changelog returned the published
state at the exact tagged revision. The independent
[four-width production browser run](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48546476583)
also passed against that revision.

## v0.4.1 Native AOT — published

[v0.4.1](https://github.com/kleedaisuki/moesegfault-amail/releases/tag/v0.4.1)
went public at 04:03:24 UTC on 2026-12-01, from tag source
`811f62fa3122e782da89a97eaa6690707dba9287`. It ships five standalone
archives under the established names, five archives with separate `amail`
and `amaild`, the Agent Skill and `SHA256SUMS`.

[Tagged run 46571930360](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46571930360)
built Linux x64 and arm64 and Windows x64, and restored the four original
macOS archives from rehearsal `46527331263` byte for byte. It signed their
[promotion provenance](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46571930360/artifacts/15450642967).
No new macOS runner was used. A Mach-O load floor of macOS 12.0 is not live
execution evidence for macOS 12–14. The same-run Windows
[standalone](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46571930360/artifacts/15450808551)
and [split](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46571930360/artifacts/15450793543)
archives passed real staging device login, denial, Billing cancellation and
cleanup; the verified bundle is artifact `15451086806`.

The tag run's production Worker readback passed, but publication stopped on the
outbound gate. The last scheduled direct-contact health check had aged past its
six-hour TTL after an observation gap. The existing
[manual health refresh 46572805293](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46572805293)
rechecked the four adopted forwarding rules and refreshed only their health
record, without changing global send policy or human attestations.
[Recovery run 46572857033](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46572857033)
reused the original tagged bundle without rebuilding, passed the live Worker
and send release checks, published the Release, and re-downloaded all assets to
compare their bytes with the original manifest.
The [public site](https://amail.moesegfault.dev/) then passed source-revision
and content readback on the home, manual and changelog routes. An independent
public GET cycle verified those same routes and all current download links in
the manual.

## v0.4.0 device login — published

Formal [v0.4.0](https://github.com/kleedaisuki/moesegfault-amail/releases/tag/v0.4.0)
completed **SUCCESS** in [tagged run42077398389](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/42077398389),
source `9d5b4952ee557ebc4070198f189b98b719c48570`. The Release was published on
2026-11-06 at **01:55:23 Asia/Singapore** (2026-11-05 17:55:23 UTC).
Five newly built native platforms each passed only the six device/handoff tests;
unrelated native/mail/semantic suites were not repeated. Production send-state
and source-bound device backend readback passed before publication.

The same-run **Windows release executable**, not the earlier debug fixture,
passed actual deployed staging Identity manual-code sign-in, explicit approval,
denial without stored credentials, subscription manual-code navigation and cancel
with unchanged plan/budget, both profile-domain releases, native refresh
revocation, credential deletion and browser-session revocation204. Its acceptance
is artifact `13439093601`; executable SHA-256 is
`0f0f69da31fd7e6f5dcea3d4cab681793108a7eec59da3a3ece8dcc7b019b956`.
An independent download of the published Windows ZIP produced that exact hash.

Verified release bundle is artifact `13438339797`. All five archive assets and the
Skill ZIP were attested and public bytes matched the same-run trusted checksum
manifest. Windows ZIP SHA-256:
`a7cc9e388c8b9410abd5936fcb78893f74932bd3ca5e5f7f8aee390b4db7001f`;
Skill ZIP:
`0a11739ecb7284aa9f90c67d9ac1dc757c1ecebed1030faea088981dbd74cb9e`.
The website build, release-state checks, deployment and source/tag-bound public
home/manual/changelog smoke all passed. Independent public probes confirmed all
three pages advertise v0.4.0 and the production `amail-cli` device authorization
request returns200 with valid verification metadata; no account was authorized,
no token set was issued and the pending device secret was not persisted.

The production backend and original/acceptance/orchestration coordinates are
recorded below. PKCE remains the default; device login is opt-in. Billing short
codes only navigate to Subscribe's actual human consent. No customer mail,
spending choice, semantic preference, installed local CLI or global Skill was
modified by this cloud release. Existing local-installation evidence below is
historical: users must install/update to v0.4.0 to use the new flags.

## Device-code backend — production delivered

On 2026-11-06 (Asia/Singapore), [Identity PR33](https://github.com/kleedaisuki/moesegfault-indentity/pull/33)
enabled the existing native clients through registration-only migration0013:
[staging42069250867](https://github.com/kleedaisuki/moesegfault-indentity/actions/runs/42069250867)
and [production42069515222](https://github.com/kleedaisuki/moesegfault-indentity/actions/runs/42069515222).
Pairwise mapping, scopes and callbacks are unchanged; no Identity service was redeployed.

Mail producer [42070608438](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/42070608438),
source `43c14c9d7fe966957665e67a2e1b87cb256b37e3`, built/checked the API once and
retained original manifest/artifact `13435962042`. Its staging writer applied
migration0020 and deployed API `1dba790f-5564-4b3a-aafd-2b4f8d9b83c5`;
maintenance `0ee61a70-4040-40fe-a117-48d41c92f2de` was not replaced.
The run remains **FAILED** at a test-cleanup namespace mismatch, after device
approval/denial, subscription cancellation and cloud profile release passed.

[42073709631](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/42073709631)
restored the original bytes and verified staging read-only. Its actual Linux
CLI/daemon → deployed Identity → Subscribe journey passed completely, including
manual codes, explicit approval, denial, pending-only billing navigation, cancel
with unchanged plan/budget, cloud/local profile release, refresh revocation,
local credential deletion and browser-session revocation204. Acceptance artifact
`13436979065` binds source `2979c52a55306f9859ba30cec66248481ddac137`, original
API/artifact and native hash from the source acceptance below. That overall run
remains **FAILED**: production stopped before any write because the existing
forwarding readback lacked its routing credential. Phase/code/source diagnostics
and the missing credential binding were corrected; keys were not rotated.

[Production completion42075873075](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/42075873075)
completed **SUCCESS**, source `239a8579b9d46fe3293a2079e1b08b36f9594bff`.
It did not rebuild or replay staging migration/API or the passed journey. It
verified staging read-only, admitted the original producer and successful journey,
applied0020 to production and deployed API `282a8781-ecbb-4ed9-a62c-23cd4bbb87a0`.
Original maintenance `57c4d494-ef44-4ee4-ba1a-400e2a29a65b` and sink
`2bc63288-c987-49f9-bee6-8bc25b35a8be` remain. Exact serving graph, schema20,
empty API Cron, five-minute maintenance cadence, queue/adapters/contact policy,
stored mail/vectors and secret preservation passed readback. The public short-code
page and health passed. Production receipt artifact `13438731472` retains separate
original producer, successful acceptance and current orchestration identities;
`infra/release/device-backend.json` pins it for native publication.

At this backend checkpoint CLI v0.3.3 and the published site remain unchanged;
the v0.4.0 tagged release supplies its separate five-platform/new-binary acceptance.

## Device login and subscription short codes — original source acceptance

The `codex/device-code-login` feature adds opt-in `login --device-code` and
`billing subscribe/manage --device-code`, preserving default PKCE and the existing
Subscribe financial-consent boundary. Runtime implementation is `37337af`;
the accepted native producer below includes its unchanged runtime sources.
Integration, registration and rollout order are in
[Identity onboarding](identity-onboarding.md).

[Focused hosted run 42048951171](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/42048951171),
source `8e5b9a9`, passed the Linux native job: six focused device/handoff tests,
two public billing CLI tests, and an actual CLI/daemon plus Chromium journey with
YOLO off and synthetic HTTPS Identity/Mail endpoints. It exercised explicit
approval, denial, local/server expiry, terminal cancellation, first-poll delay,
persistent `slow_down`, nonce-free RS256 validation, wrong-audience rejection,
encrypted persistence, rotating refresh and revocation of the rotated token.
The two handoff unit tests were also redundantly selected by a second filter;
that duplicate invocation is removed from the workflow. Artifact
`13426021821` (`native-device-acceptance-42048951171`) retains the sanitized receipt,
confirmation screenshot and exact debug executable, SHA-256
`4d4d54088a4c942c201f1ae94837a5cfe58bce5f5c749dadb4a98497318399d3`.
The downloaded executable matches its receipt.

That run also passed five affected Billing Rust tests, the real Mail Wasm build,
and eight Workerd billing journeys, including code replay, owner isolation,
pending-only navigation, expiry/denial and authoritative-receipt-only entitlement
changes. Its **overall conclusion remains FAILED**: the final Chromium test used
Playwright routing, which did not intercept the redirected top-level request.
The browser reached the real staging Subscribe shell using only a synthetic
navigation handle, then blocked its assets. No account, credentials or financial
decision was involved. CDP Fetch interception now handles every redirect hop and
blocks unexpected requests instead of letting the fixture reach real services.

[Narrow browser acceptance 42050464517](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/42050464517)
passed on source `544e24b`. It rebuilt the unchanged Mail Worker and ran **only**
the remaining Chromium manual-code form journey: native POST, paired-origin CSP,
303 to the synthetic Subscribe review page, and unchanged Free/zero-budget
entitlements. Native, Rust and the eight already-green Worker journeys were not
repeated. Runtime source, dependency lock and toolchain inputs are byte-identical
between these two runs; only the harness/workflow changed. Both manual lanes are
acceptance tools, not new PR quality gates.

This original checkpoint was synthetic integration acceptance, not a deployed
Identity/account/payment journey or cross-platform release. At that time neither
Identity client opt-in SQL nor Mail migration `0020` had been applied remotely. No production Worker, published CLI/site,
installed binary, account credentials or mail state was changed. The deployed
and installed versions below remain authoritative.

## v0.3.3 native browser approval — published and installed

Formal [v0.3.3](https://github.com/kleedaisuki/moesegfault-amail/releases/tag/v0.3.3)
completed **SUCCESS** in tagged run
[40658507490](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40658507490),
source `cf70964a907cde48902a4c262a70e143fefe4519`, published on 2026-10-28 at
16:49:07 Asia/Singapore (08:49:07 UTC). Release source
[PR #119](https://github.com/kleedaisuki/moesegfault-amail/pull/119) passed
formatting, harness syntax, workflow validation and eleven focused infrastructure
tests. The response-header correction preserves exact loopback Origin on native
forms without allowing null/cross-origin requests or changing per-operation consent.

All five newly built native platforms passed exactly the **seven approval tests**;
the other 116 CLI tests were filtered out. No backend deployment, migration,
Identity login, mail fixture, semantic indexing or provider test ran. The existing
read-only production release gate passed against the unchanged v0.3.1 backend.
The same-run Windows binary passed actual Chromium native-form Approve and Deny,
GET-without-execution, null/cross-origin rejection without consuming the decision,
denied-deactivation state preservation and isolated-daemon cleanup. The synthetic
home used no credentials, YOLO off, telemetry off and `.example.test` service
origins. Acceptance receipt/screenshots are artifact `12803551120`; its executable
hash matches the published archive. Verified release bundle is `12802648325`.
Public asset verification and the versioned site build/check/smoke also passed.

Both local CLI entrypoints now report `amail 0.3.3`, SHA-256
`93a27544455628a7710a81ac8794ee34ef3e94cf3967a80514fb358a837abe55`.
Public Windows ZIP SHA-256 is
`19766180162b06a1c1991364945505f01ae77c21ea2f6b96b30d0d17ea8f5097`;
Skill ZIP is `4ab16f319af6ffc3a332cae5e229089ca9870d90028c2ce7484ed5bbbca79b5a`.
Both archives matched the public manifest and GitHub attestations restricted to
this tag, source and release workflow, with hosted-runner enforcement. All eleven
installed global Skill files already matched this release and were left unchanged.
The old daemon stopped gracefully; both old executables and installation metadata
were backed up under `~/.amail/backups` before replacement. Offline installed-version
checks passed, and credentials, profiles, telemetry database and configuration
were byte-for-byte unchanged. Installation metadata records the same tagged
build/acceptance/publication run. The next normal invocation starts the new daemon;
no real-account authorization or mail operation was automated for installation.

## v0.3.2 permanent mailbox acquire — previous delivery

Formal [v0.3.2](https://github.com/kleedaisuki/moesegfault-amail/releases/tag/v0.3.2)
completed **SUCCESS** in the single tagged run
[40274291110](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40274291110),
source `145d83340653d03a52b8ba0f588d798811583ce8`, published on 2026-10-26 at
13:34:11 Asia/Singapore (05:34:11 UTC). The client now saves the server's opaque
lease generation unchanged, including the established empty permanent-mailbox
value. Capability/address/mode validation and session-owned storage are retained;
server reader/writer arbitration and temporary lifetimes did not change.

All five newly built native platforms passed exactly the **two new lease tests**;
the previous 121 CLI tests were filtered out. No backend/semantic suite, provider
probe, SMTP fixture, new address, database migration or backend deployment ran.
The same-run Windows executable passed actual existing-baseline native
`read -> read -> write -> release -> read -> release`, checking empty generation,
capability redaction and persisted release. Acceptance artifact `12629134465`
was emitted only after successful cleanup; the baseline address/route remain.
The full verified release bundle is `12629637957`. All six public archive assets,
checksums, attestations and the versioned published-site build/check/smoke passed.
The compatible production backend remains the v0.3.1 epoch below.

At that delivery, both local CLI entrypoints reported `amail 0.3.2` and matched the exact executable
used by staging, SHA-256
`b6cc1b4279e0a319745af08b2ae50cc5a3b7021dc7fda78ba35da6329f9e1056`.
Public Windows ZIP SHA-256 is
`dd926d4de44730704cf411e71c0c8f2e6caa34d36c13b9db8124562655908768`;
Skill ZIP is `df8ac3288570e2f7f0ddb8aab39cce65dcadaa022fba48ccbbbf897c4e461de0`.
Both matched the public manifest and GitHub attestations restricted to this tag,
source and release workflow. All eleven global Skill files match both the verified
release ZIP and exact-tag helper-installed source. Old binaries, Skill and
installation metadata were backed up under `~/.amail/backups`; credentials,
configuration, YOLO and user mail were untouched. No daemon was running during
replacement; local validation used offline version calls only. Installation
metadata records the same tagged source for build, acceptance and publication.

## Missing-only semantic resumption — production delivered

Progress recorded on 2026-10-26 (Asia/Singapore). This is a backend-only
correction compatible with existing v0.3.1 clients, not a new version or Release.
Enable/re-enable reuses valid retained Voyage vectors and admits only missing
usable embeddings; legacy Qwen projections still undergo the approved one-time
migration. Consent generations continue to fence stale work and query results.

The original producer
[40203420616](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40203420616),
source `f3f13e4776871b7ab4232e113bc62a592b63d0f3`, passed its affected Mail Worker
build, five targeted Rust checks and nine semantic Workerd checks, but the overall
run **FAILED**. Its successful producer evidence is
reused for unchanged backend inputs; it is not relabelled as successful real-user
acceptance.

Migration `0019_incremental_embeddings.sql` is applied in staging. Current staging
API is `fb03a457-f771-41fe-a041-86b2491d1a6a` and maintenance is
`0ee61a70-4040-40fe-a117-48d41c92f2de`; the existing five-minute Cron was retained.
The narrow real-user semantic acceptance
[40271435401](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40271435401)
completed **SUCCESS**, source `78b5aba1cb7e0e63c7bf999e26179f6f5318b570`.
The same-run staging receipt is artifact `12628947050`; final acceptance is
`12629056663`, emitted only after the one-SMTP-fixture journey, successful reuse
and semantic query, final disable and cleanup. The managed synthetic baseline
address and route remain for reuse; only this run's known message was removed.

Production completion
[40272801666](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40272801666)
completed **SUCCESS** on 2026-10-26 at 13:12:10 Asia/Singapore (05:12:10 UTC),
source `06e88adde0731ffbf0e807a66bbdf2abef8bed91`. Receipt
[12629131055](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40272801666/artifacts/12629131055)
records schema 0019, API `28bc6307-2c85-4a23-8b2c-77563197729a`, maintenance
`57c4d494-ef44-4ee4-ba1a-400e2a29a65b`, and unchanged sink
`2bc63288-c987-49f9-bee6-8bc25b35a8be`. API Cron remains empty and maintenance
Cron remains `*/5 * * * *`; policy and retained external-graph fingerprints match
the admitted predecessor. Production public health passed. Runtime bytes retain
original producer artifact `12602781602`, not a new compilation identity.

Original production writer
[40272159207](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40272159207)
remains **FAILED**. It applied 0019 and deployed the API before its new capture
reader lacked an observed Queue catalog. Its exact four-entry journal and
predecessor are retained in artifact `12628788658`. The completion admitted that
fixed boundary and freshly verified API/schema/policy/retained graph read-only;
only remaining maintenance was deployed. Queue identity normalization now first
loads the existing bounded same-account catalog on the same provider, retaining
strict binding checks. Migration, API deployment and scheduled waits were not
replayed. No new CLI package, public Release, site deployment or local binary
upgrade was performed; established green suites were not repeated.

A live setup exposed an existing published-client defect: `mailbox acquire` rejects
permanent mailboxes because `Store::set_lease` requires a nonempty generation,
whereas permanent addresses intentionally use an empty generation. The semantic
fixture uses the supported existing-active `address add` path instead; it calls the
same non-preemptible server claim without registering another address or changing
its route. That backend correction did not change the CLI; the subsequent v0.3.2
release above fixes and verifies the explicit native acquire path.

The original v0.3.1 release and local installation below remain historical package
evidence; the backend epoch above supersedes their serving API/maintenance pins.

## v0.3.1 production release and local upgrade — delivered

Read-only production inspection
[40196506986](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40196506986)
accepted the exact v0.3.0 predecessor. Writer
[40196627612](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40196627612),
source `b4c34664bfc59bd2c6611c5507f5e7b73784a93b`, completed its ten recorded
mutation/verification phases but failed only its final health checker: existing
protocol field `api_version` is string `"2"`, not integer `2`. That workflow's
conclusion remains **FAILED**; neither its writes nor its scheduled wait were
replayed.

The named **read-only** completion
[40199972693](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40199972693)
completed **SUCCESS** on 2026-10-25 at 21:58:36 Asia/Singapore (13:58:36 UTC),
source `4bd01f1fc3234aed49117923bcb6080a332f03cf`. Safe receipt
[12601077928](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40199972693/artifacts/12601077928)
(`production-v031-completion/v1`) freshly verifies schema through 0018, default-off
with zero enabled preferences, the active private graph and public
`ok / 0.3.1 / api_version:"2"`. Current API is
`dd3e7d96-fde0-4ed9-adb8-ff5fcc76270f`, maintenance
`45662e34-b008-42d7-a76b-ba77c09693d0` with five-minute Cron, and sink
`2bc63288-c987-49f9-bee6-8bc25b35a8be`. Ingress and lifecycle consumer retain their
accepted v0.3.0 versions. Eleven live address records remain; allowed policy and
retained external-graph fingerprints exactly match the baseline inspection.

Ownership, embedding preservation and scheduled-cohort completion are proven by
the original controller's closed failure point and ten-phase journal/control flow,
not fabricated new pre-write counters or observed monotonic seconds. The receipt
labels these proofs `original_controller_control_flow`, and explicitly makes no
HTTP-drain claim. An earlier read-only completion failed log transport; the final
completion used the mature reader without changing deployment state. See
[production delivery](v0.3.1/production-delivery.md) for exact serving coordinates
and fingerprints. Historical promotion/completion controllers are not safe to
rerun against the now-advanced epoch.

Formal [v0.3.1](https://github.com/kleedaisuki/moesegfault-amail/releases/tag/v0.3.1)
publication completed **SUCCESS** in
[40200242942](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40200242942),
tag source `e8f47a046b6b297c6e0f1f339b8baf595f37441a`, published on 2026-10-25
at 22:06:29 Asia/Singapore (14:06:29 UTC). Three previously tested native
executables were reused with original producer provenance; only the two missing
platforms were compiled/version-smoked. Checksums, attestations, every published
asset and the [public site](https://amail.moesegfault.dev/) passed their release
gates. No green full runtime suite or deployment was repeated.

Both local CLI entrypoints, canonical `~/.amail/bin` and the existing compatibility
PATH location, now report `amail 0.3.1` and match executable SHA-256
`3d952429f437d53c4cf18bd62843af71d4a01ad5e35a8d58b532e1d90c4b471f`.
Both selected Windows/Skill ZIPs matched public checksums and passed GitHub
attestation verification. All eleven global amail Skill files matched both the
verified ZIP and helper-installed exact-tag source. Previous binaries and Skill
were backed up privately under `~/.amail/backups`; credentials, configuration and
explicit YOLO preference were untouched. Local verification used only offline
version calls at each executable path, not logged-in mail operations. Installation
metadata separates original binary source `f262e8e...` from release packaging
source `e8f47a...`; the global Skill becomes available in the next agent session.
Public archive/manifest hashes and the source chain are in
[production delivery](v0.3.1/production-delivery.md).

## v0.3.1 semantic consent — staging recovered and narrow acceptance delivered

Source `f262e8e433ffeabb7d67d0fc26c363be7e4133f8` in
[40188956353](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40188956353)
passed all three native CLI jobs, Worker/Wasm acceptance including **144 boundary
cases**, the approved synthetic Voyage provider contract and native-candidate
assembly. These successful producer jobs remain reusable evidence for unchanged
runtime inputs; they are **not** a successful staging deployment.

The overall writer failed during full-schema verification **before maintenance
activation**, after installing the new API and sink, applying migration 0018 and
completing the 31-minute scheduled-cohort witness. Its retained partial graph is:

| Role | Captured staging version |
| --- | --- |
| API | `d592cd2a-95a3-4c89-859a-18a191bd641a` |
| Paused maintenance | `e42df778-c8a8-4975-abdd-83cb73dad372` |
| Trace sink | `5e556087-9a75-40db-9eb5-869a4b56372e` |

Original witness artifact `12597862883` belongs to that producer and partial
transition; it is not a newly executed wait or proof of active maintenance.

The named exact-owned recovery
[40193614404](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40193614404)
completed **SUCCESS** at orchestration source
`802bc116dde3e2f6390a90b66346920c18dee72e`. Receipt artifact
[12599375984](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40193614404/artifacts/12599375984)
verifies all 163 source-derived schema objects plus complete column/index
metadata, with zero unknown or drifted objects. Only maintenance was activated,
at `c00d2f51-096d-4b83-8d49-e42e196b85ec`; the API and sink above stayed unchanged.
Migration 0018 and the original scheduled witness were admitted and reused,
not reapplied or waited again. This successful continuation does not change the
original producer run's failed overall conclusion.

The semantic-only real journey
[40195321997](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40195321997)
completed **SUCCESS** on 2026-10-25 at 21:05:15 Asia/Singapore (13:05:15 UTC),
checkout `205eb3dd3f7e723ff1be9ac08c9838e4635e17a5`. Acceptance artifact
[12600320617](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40195321997/artifacts/12600320617)
binds original producer `40188956353` / `f262e8e433ffeabb7d67d0fc26c363be7e4133f8`
to that checkout and the exact retained API/sink plus recovered maintenance above.
One owned SMTP fixture exercised default-off, enable/full-index readiness, one
semantic query, disable with literal search, re-enable/full-index readiness and
final disable. Owned mail/profile/credential cleanup completed before the success
receipt was published. Unrelated green native/Wasm/provider regressions were not
repeated.

Earlier narrow run `40193772432` exhausted its 420-second index wait entirely
inside the documented 15-minute schedule-activation window. Read-only diagnosis
found no durable provider-failure evidence; later warm-Cron acceptance on unchanged
runtime supports schedule propagation as the explanation, not direct proof of
which invocation ran. The earlier failed run remains failed.

Production admission now has distinct successful source-gate and real-journey
coordinates; it does not reinterpret the original failed writer as successful.
This distinction enables incremental tooling checks instead of repeating green
native/Wasm/provider suites. See [artifact promotion](deployment-artifact-foundation.md) and
[the v0.3.1 cutover](v0.3.1/production-delivery.md). Actual production backend
completion and the independently gated asset/site/local delivery are recorded above.

## v0.3.0 production release — delivered

The owner authorized production promotion on 2026-10-25. After the legacy
`preparing`-intent compatibility repair, source `1e9dd13` passed complete staging
[40114617183](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40114617183),
including **137/137 workerd cases**, real pre-v0.3 schema migration/rolling journal
recovery, three-platform native journeys and immutable runtime/site readback.
PR #112 was merged normally without an admin override; an unrelated cancelled
GitHub PR check was not represented as green or used as deployment admission.

Trusted main source `d3d913d4bf59f48790a2753bc066033b4d8cf7a6` then passed fresh
production inspection [40116394849](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40116394849)
and the complete normal writer
[40116604490](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40116604490).
Receipt [12570076705](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40116604490/artifacts/12570076705)
confirms preserved ownership for 11 original addresses, unchanged allowed policy
and retained infrastructure fingerprints, and verified temporary-domain lifecycle.
API, maintenance and lifecycle consumer advanced; ingress and trace sink stayed
at their exact accepted versions. Independent production health is
`ok / 0.3.0 / protocol 2`. See [the production record](v0.3.0/production-delivery.md)
for serving UUIDs, sequencing and rollback boundaries.

Formal CLI/Skill assets and public site are independently release-gated after
backend readiness. Consult the actual GitHub Release and its checksum/attestation
results rather than inferring asset publication from backend health. No optional
spending authority, delivery-canary grant, user mailbox read or production test
send was added by this rollout.

Formal [v0.3.0](https://github.com/kleedaisuki/moesegfault-amail/releases/tag/v0.3.0)
publication completed in
[40118186853](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40118186853),
source `df757dd422c1e1c0845a44ae5d1d8e378ca611d1` (runtime inputs unchanged from
the production deployment). Five native platforms, real daemon/profile journeys,
checksums, attestations, every public asset and the published site passed. The
requested local CLI entrypoints and global amail Skill were then synchronized to
the verified official package with private rollback copies; all eleven Skill
files and both active executable locations matched their trusted hashes. Version,
offline discovery and new command help passed, while credentials and explicit
YOLO choice remained untouched. Full public hashes and installation boundaries
are recorded in [production delivery](v0.3.0/production-delivery.md).

## v0.3.0 multi-tenant candidate — deployed to staging

Runtime source `fad3fff` completed the normal staging writer in
[40106710755](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40106710755).
Every source gate, three-platform candidate assembly, authoritative temporary-domain
DNS check, additive migrations 0016/0017, immutable bindings/privacy/held-policy
readback, dual-domain lifecycle subscription and candidate-site smoke passed.
Production, public Release/tag publication, spending approval and global sending
policy were not changed.

| Staging component | Verified serving version |
| --- | --- |
| Mail API | `703ef262-7cdb-45f9-813e-cce8136ff361` |
| Scheduled maintenance | `96edccbe-4821-4ae1-8c8b-4c70482ea3a6` |
| Email ingress | `2c247d26-5b05-4eea-900c-47b3f531f3e9` |
| Lifecycle consumer | `ab4c16db-b2ef-4fd9-9df8-95187f36d7b8` |
| Private trace sink, verified unchanged and reused | `84205687-8582-4fd0-a974-af1d517c16a7` |

The sink originated in successful job `120897847181` of `40102215366`, before
that run's domain-onboarding interruption. Later read-only inspections established
its exact live graph. Reuse compares the complete accepted `5a6da36` sink build
input closure; API and maintenance were not reused. Domain onboarding uses the
deployment credential, not an expanded runtime Rules token. All six generated
DNS requirements matched after standards-based TXT decoding; existing DKIM bytes
were equal, no key was replaced and no SPF policy was merged.

Client source `a737cd7` then passed the complete non-deploying producer
[40109050389](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40109050389),
including Windows/Linux/macOS native tests and real daemon/profile subprocess
journeys, and **132/132 workerd cases**. The physical-retention case invokes the
compiled maintenance worker and verifies R2 archive/raw deletion, projection
cleanup, zero-byte cooldown tombstones, repeated-Cron accounting idempotence and
preservation of unrelated storage. Candidate bundle `12565861856` contains the
matching CLI/Skill. This client-only protocol-code correction did not require a
Worker redeployment; its Worker runtime tree remains the deployed `fad3fff` tree.

Real browser/native/SMTP acceptance completed **SUCCESS** in
[40109776870](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40109776870)
against that exact successful producer. Safe evidence
[12566367497](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/40109776870/artifacts/12566367497)
confirms two ephemeral profiles across separate terminals, rejection of agent
permanent-address registration, real shared-reader/exclusive-writer ownership,
temporary lifetime bounded by six hours, one additional temporary SMTP fixture,
verified body and nested ZIP history export, and post-release address/search/get/
archive invisibility. The original two SMTP/body/ZIP/reply-search fixtures also
passed: three distinct known fixtures in total, not retries of unknown sends.
Ephemeral profiles were released, `user` was restored, and final teardown then
explicitly released this terminal's owned user session, stopped the daemon and
removed its private credential home. No optional Billing/spending or outbound
canary permission was enabled. The runtime remains `fad3fff`; the accepted CLI/
Skill producer remains `a737cd7`, with no unnecessary backend redeployment.
See [architecture](v0.3.0/architecture.md),
[acceptance scenarios](v0.3.0/acceptance-scenarios.md) and
[measurements](performance.md#v030-daemon-workload-measurement).
## Delivered v0.1.2 — current release

### Delivered v0.2.0 staging — fixed USD accepted

The owner subsequently approved fixed USD tariffs: Free0, Lite1.50, Plus4.50
per month; overage0.001/recipient,0.15/GB-month,0.50/address-month. Currency
cutover is tracked in `v0.2.0/usd-cutover.md`; earlier CNY evidence below is not
reinterpreted as USD acceptance. Current local full infra suite233tests PASS.

Actual USD deployments passed: Mail source `27c5818` in
[37642433233](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37642433233),
and Billing/Subscribe source `86bb06e` in
[37641220454](https://github.com/kleedaisuki/moesegfault-subscriptions/actions/runs/37641220454).
Applied additive migrations0015/0006 preserve original CNY history, included
resource counters, existing addresses and paid grants. CNY consent does not
authorize USD spending. Current versions are recorded in `v0.2.0/usd-cutover.md`.

The real USD financial/trace portion of
[37644087065](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37644087065)
passed: normal browser USD approval, existing Lite grant, 14 actual excess
address-seconds, 2 USD micros acknowledged in two events through normal Cron,
all four meter addresses retired and budget restored zero. Separate historical
reads still returned exactly 6 CNY events / 22 CNY micros. Safe artifact
`11494520444` proves ordinary14-span and charged-origin18-span ancestry plus
one separately retained scheduled root. This is liability, not automatic payment.
The later mail probe failed on its obsolete CNY status assertion. The helper-only
correction at `aae6029` requires USD and rejects CNY. The final ordinary
[37646418030](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37646418030)
completed **SUCCESS** without metering confirmation: actual browser/native USD
authorization, retained human ancestry, SMTP/archive/search/read/delete, exact
address/route cleanup, and self-send recovery/replay/feedback/inbound all passed.
Exact successful producer `37645057615` admitted CLI/Skill bundle `11493832761`;
safe authorization artifact `11495350924` records an existing grant, not code reuse.
The deployed runtime remains `27c5818` / `86bb06e` (helper/docs were not redeployed).

Final fixed readback
[37646496526](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37646496526)
confirmed USD2micros/2events and CNY22micros/6events separately, all outbox entries
delivered, all eight retained usage-server spans successful, zero registered
addresses and zero current cap. No repeated charged usage, currency conversion,
automatic debit, production/Identity deployment or public Release/tag occurred.
The subsequent metadata/docs-copy CI `37647146356` also completed SUCCESS.

#### Historical CNY baseline and preceding delivery

The owner requested Billing integration and staging delivery on 2026-10-07, not
production publication. Candidate branch `codex/v0.2.0-billing` starts at
`b07646e04f1337b482011d63e0aeb40a9202c738`; coordinated Billing/Subscribe source is
`c77b7ddf19d64e5c71c281fd378cfb774d19a559` on
`codex/amail-v0.2.0-integration` in the subscriptions repository.

Hosted initial checks: [Mail 37614032629](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37614032629)
and [Billing 37614622042](https://github.com/kleedaisuki/moesegfault-subscriptions/actions/runs/37614622042).
The initial Mail run compiled native/Wasm and passed all CLI platforms plus
119/124 workerd cases, including the new Billing/outbox scenarios. Five legacy
HTTP/Cron races failed because their test barrier assumed D1 `meta.changes == 1`;
new atomic accounting triggers legitimately increase aggregate changes. The
fixture now checks the exact committed owner/key/provider transition instead,
without weakening interleaving, lease, deletion or GC assertions. Actual SQL
regressions distinguish top-level changes from trigger-inclusive total changes.

The initial Billing run passed Rust/Wasm and domain/frontend contracts but failed
the existing audit gate on newly reported `sharp < 0.35.5`. The targeted patched
override retains Wrangler and the audit gate. The subsequent Billing staging
delivery [37615238720](https://github.com/kleedaisuki/moesegfault-subscriptions/actions/runs/37615238720)
stopped on D1 migration parsing. Remote readback proved that the new tables had
not committed. Removing an ambiguous trigger CASE boundary preserved the same
contract; [37616090490](https://github.com/kleedaisuki/moesegfault-subscriptions/actions/runs/37616090490)
then successfully deployed Billing and Subscribe to staging from `3e2c4e8`.
The explicit staging Issues-capture disable patch deployed both new runtime
versions in [37617117905](https://github.com/kleedaisuki/moesegfault-subscriptions/actions/runs/37617117905),
then the workflow failed at an overly strict settings checker. No writer was
replayed: independent pure-read [37618095870](https://github.com/kleedaisuki/moesegfault-subscriptions/actions/runs/37618095870)
accepted those same serving versions under documented opt-in Issues/default-off
and disabled-Logs semantics. See the integration contract for exact safe flags.

Mail [37615319193](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37615319193)
passed the complete compiled/native/workerd/site gates at `00acf56`, including
the repaired interleaving and actual Queue trace cases, but stopped before the
first provider mutator: reviewed staging Queue ownership variables were missing.
Bounded inspection matched the exact source-owned predecessor graph. Those two
independently reviewed Queue/DLQ IDs are now provisioned and read back in GitHub's
staging environment. A focused regression preserves refusal when pins are absent;
no observed-ID fallback was introduced.

The next exact-source staging delivery
[37617246563](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37617246563)
completed successfully at source `938de595d48bae302b23e86fed1b1a1f0435b26a`.
Its credential-free compiled/native/workerd/site gates, immutable artifact restore,
additive D1 migrations, private sink, API/maintenance and retained adapter
readbacks all passed. Actual serving versions are API
`1f4a056f-5342-46a5-8e32-7eebaea5f7a2`, maintenance
`5281d8ef-f3c0-42d4-8331-bafa01923b40`, trace sink
`56c17824-679f-4427-bcc9-4584d2510208`, and staging site
`2312f7e5-b54b-4def-8a52-a78aacaf9db4`.

Independent live migration reads before/after the writer proved the same complete
15-address tuple set (zero missing/changed/new records), one resource owner with
exact Free defaults and no variable-spend consent. All baseline addresses were
already retired; ten-active-address grandfathering is separately covered by the
real migration SQL fixture, not claimed as populated live staging evidence.
Direct unauthenticated staging HTTP probes returned 426/required_client_version
for missing and old headers, and 401 for the current header without credentials.
The helper-only acceptance source repairs
return-path normalization, existing paid-grant recovery without reusing one-use
codes, and safe actionable retained-trace diagnostics. These changes do not alter
the deployed runtime. Exact-source producer
[37620361945](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37620361945)
passed at `de427af16097eff247ec33b831c829de89b56890`; its unpublished CLI/Skill
bundle is artifact `11482156851`.

The intended contract is Free/Lite/Plus, free incoming mail, no retained-message
count or per-account semantic-query quota, byte/address/outbound metering, human
browser consent, and unchanged Identity sectors. Existing addresses are preserved
on Free. HTTP producers keep provider capture off; private Mail Queue records and
typed Billing/Subscribe D1 spans provide content-free retention. Billing's existing
activation grants plus usage accrual do not constitute monetary collection.

Staging runtime deployment, migration, browser acceptance and retained end-to-end
tracing are accepted. The delivered public release and production runtime remain
v0.1.2. A single legitimate staging Lite issuance
was retrieved from the explicitly authorized owned mailbox through ordinary
amail search/ZIP operations and passed privately into the protected test secret;
no raw capability appeared in logs/artifacts or an agent context. First Lite
browser acceptance in [37619968691](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37619968691)
redeemed it, completed human approval and authoritative CLI projection; that
workflow later failed at a legitimate stale search snapshot. A fixed read-only
issuance/redemption join independently confirmed exactly one redemption, and the
temporary GitHub test secret was deleted. The harness now explicitly restarts
only classified stale first-page searches, retaining all original positive and
negative oracles and never retrying sends or unknown failures.

The subsequent complete native/browser/mail/trace journey
[37621170985](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37621170985)
finished **successfully**, using exact admitted `de427af` candidate bytes:

| Accepted boundary | Actual evidence |
| --- | --- |
| Human subscription | Cancellation, fresh approval, actual return-link navigation, CLI completed receipt and Lite status; `grant_source=existing`, no second code redemption |
| Retained cross-service tracing | Artifact `11482721812`: 14 validated persisted spans, CLI retained, human authorization retained, actual CLI → Mail → Billing and Subscribe approval ancestry |
| Inbound/archive/search | Real two-SMTP fixtures, ZIP/body/asset/receipt equality, reply relations, composed positive and discriminating negative searches, explicit read-state/delete behavior |
| Controlled outgoing delivery | One self-only held-policy send, lost-stdout receipt recovery, exact same-key replay, real delivered feedback/event and inbound archive, no second provider submission |
| Cleanup | Exact task-owned address/route retirement and no primary/cleanup error; unrelated mail and journals retained |

The latest local helper-only suite passes 227 infrastructure tests. An additional
explicitly opted-in real address-overage/normal-Cron/Billing-ledger acceptance is
executed in [37625486364](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37625486364)
from `9e91fa1`, but failed with `billing_metering_event_not_delivered`. The helper
completed independent mandatory task-address retirement and zero-budget restoration
before entering that failed delivery poll. Source diagnosis found that the real
scheduled Worker config omitted `IDENTITY_ISSUER`, required by the Billing bridge;
the native outbox fixture supplied that variable manually and masked the mismatch.
A staging-only correction and config-derived positive/negative native regression
passed in [37628266417](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37628266417),
source `d1291b80923d7d463e596bcd702a6e251039797f`. Only maintenance was replaced,
now serving `eb38afe1-51fe-4d6b-8e82-661b5932dcbf`; API/sink deployment identities,
queue graph, held send policy and five-minute cadence were bracketed unchanged.
Artifact `11485846948` records the safe repair evidence. Read-only diagnosis
[37627785234](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37627785234)
proved zero remaining addresses/budget and exactly 15 micros of pending local
liability. Post-repair [37629415153](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37629415153)
read three preserved events at attempt three, due after 13:50:40 UTC; the existing
Cron/backoff, not a database edit or manual scheduler, subsequently delivered them.
The final complete acceptance
[37630962022](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37630962022)
finished **SUCCESS** from exact `d1291b8` candidate bytes admitted through
[37628260838](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37628260838).
The latest unpublished CLI/Skill bundle is artifact `11485896406`; safe hosted
evidence is artifact `11486684051`. All earlier native/browser/mail/send recovery
oracles passed again, including exact task address/route cleanup.

| Final extra boundary | Actual accepted result |
| --- | --- |
| Real address overage | Four task addresses created/retired, 7 excess address-seconds, 7 CNY micros newly accrued |
| Historical backlog | Six period events delivered, including all three preserved first-run events; final Mail/Billing totals both 22 CNY micros |
| Consent restoration | Normal Manage UI returned budget to zero before delivery polling; authoritative Billing summary also reported zero |
| Human and CLI ancestry | 14 retained spans in the ordinary subscription witness; existing Lite grant, no code reuse |
| Actual asynchronous ancestry | 20 retained spans on the charged origin, real successful maintenance client → Billing usage server, linked to one exact separately retained scheduled root |
| Settlement meaning | `pending_settlement`, `payment_collection_verified=false`; no payment processor or automatic debit |

Final fixed readback
[37634410400](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37634410400)
confirmed Mail accrued 22 CNY micros and Billing exactly 22 micros across six
events, all outbox delivered markers present, all six actual Billing usage
request spans HTTP 200/success, budget zero and registered-address count zero.
The first 15 micros survived later consent reductions and settled into the
liability ledger through ordinary Cron/backoff, not an accounting edit.

Positive liabilities remain `pending_settlement`, never payment collection. No production
deployment, public Release/tag or Identity-sector change was performed.

### v0.1.2 publication evidence

The owner authorized formal publication on 2026-10-03. The
[v0.1.2 Release](https://github.com/kleedaisuki/moesegfault-amail/releases/tag/v0.1.2)
is public, nondraft and nonprerelease, published at `2026-10-03T07:04:34Z`.
The annotated tag, native assets, Skill and deployed site are tied to source
`805ac273fc00e85f773b9249587581a0dc274ce2`; the site serving version is
`bdf042b9-a535-4e4e-9a18-7fe25fcd267f`.

| Outcome | Actual evidence | Scope |
| --- | --- | --- |
| Accepted source | [PR #110](https://github.com/kleedaisuki/moesegfault-amail/pull/110), [37103712818](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37103712818), [main 37104349476](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37104349476) | Three CLI platforms, native Worker modules, Wasm/workerd, 157 infrastructure tests and both site states; production run independently gates its same-run modules |
| Owned production predecessor | [37104353086](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37104353086) | Read-only current active graph, allowed policy and retained external graph verified against the original successful production writer |
| Normal production upgrade | [37104468990](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37104468990), artifact `11267970678` | Additive index migration, exact API then scheduled-maintenance replacement, independent retained-adapter readbacks; overall SUCCESS |
| Formal Release and public bytes | [37104773263](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37104773263), overall SUCCESS | All five native builds/tests and attestations; Skill; seven public files; archives and public checksum manifest match immutable same-run bundle |
| Published website | Same successful tagged run | Exact home/manual/changelog HTTP 200, current published claims, all seven downloads, no noindex/candidate state, no-transform and exact release-source header |
| Actual hosted browser | [37105257856](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37105257856), artifact `11267707672` | All 12 cases at 320/390/768/1440 px pass; real Release metadata, source header, zero scripts, route-local CSS, navigation/focus/geometry |

Production API version is `50bd330d-2f9b-4102-8c8e-9bbaada927fe`
(deployment `4eee1ec6-8f70-47ee-98d8-e7ba4feb3f19`); maintenance version is
`293d4049-c56a-40ee-8bc3-ef345a7a4eb7`
(deployment `411db6fb-3028-44bd-98db-cb354bfbe922`). API Cron remains empty,
maintenance stays `*/5 * * * *`, and the private trace sink, Queue/DLQ,
ingress/lifecycle adapters, D1/R2, direct forwards and subscription were retained.
The complete private policy and external-graph fingerprints match the admitted
predecessor; allowed sending was preserved, never rewritten or re-granted.

An independent public download check verified all six archive checksums and GitHub
attestations against the exact tagged source and release workflow. The published
Skill's nine files match source bytes; the downloaded Windows executable reports
`amail 0.1.2` and exposes the eight-topic offline discovery index. Skill entry is
590 English words, with task-specific progressive references and byte-identical
public/local mirrors. No ordinary production mail was sent for this publication;
reuse the bounded staging and earlier production journeys below rather than
claiming a new production delivery test or autonomous-agent success rate.

The downloaded browser report independently confirms twelve cases, zero script
counts and zero failed checks. Representative 1440/320 home and 1440/390 manual
viewport screenshots were visually reviewed for release copy, readable CJK,
privacy notice, downloads and clipping; no new defect was observed. This bounded
review is not an exhaustive accessibility audit.

## Delivered v0.1.0 — historical release

| Outcome | Actual evidence | Scope |
| --- | --- | --- |
| Production online graph | [36938451911](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/36938451911) | API, maintenance, ingress, lifecycle consumer and private trace graph |
| Two-owned-account journey | [36942533661](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/36942533661) | Receive/send/reply, TEXT/HTML/assets, filters/automatic semantic indexing, read state, ZIP export, deletion/isolation and delivered feedback for the same two sends |
| Operational contacts | [36954714726](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/36954714726) | Verified destination, four real role receipts, normal health and opt-in schedule |
| Public sending allowed | [36954757295](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/36954757295) | Explicit operator action; no invented human response commitment |
| Tagged builds | [36954856681](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/36954856681) | Five platforms and skill bundle |
| Public bytes | [36957203738](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/36957203738), job 110682831501 | Six archives against original manifest; seven published files including checksums |
| Published website | Later ordinary access to home/manual/changelog | HTTP 200, published Release links, no candidate copy/noindex; manual seven downloads/14 fragments, changelog two fragments |

[Release v0.1.0](https://github.com/kleedaisuki/moesegfault-amail/releases/tag/v0.1.0)
uses tag/artifact source `9ffb3284ddaec485a61b1efb93e4d26141b670cb`.
Recovery source was separately `6414b2038e45a56ac7a5cd710c2fef21266eb678`;
tag/assets/provenance were not replaced. Site version:
`1d89ad97-3046-456e-b008-97078a8db677`.

The continuation remains **FAILURE**: first site smoke ran 0.420 s after deploy
and did not confirm published-copy readiness. Later public access closes that
bounded site outcome, not a rewritten all-green run or another deployment.
Historical held/unreleased snapshots are not current production state.

## Useful bounded evidence and limits

### v0.1.2 staging acceptance before publication

At this earlier stage the owner authorized staging testing/deployment only. Public production, stable
v0.1.0 Release/downloads and production sending policy were not changed. The final
site source is `25f22cd79a68452c73ff63e3ed695bcb1cbfde19`; the final user CLI
candidate/acceptance producer is helper-only source
`2ea0d09febcaa51c276de0e82e1bdf5074d16f17`. Mail runtime inputs are unchanged.

| Outcome | Actual evidence | Scope / limitation |
| --- | --- | --- |
| Final staging deployment | [37072106319](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37072106319), overall SUCCESS | Linux/Windows/macOS CLI, native Worker, Wasm/workerd (112 boundary tests), both site states, infrastructure and performance gates; installed runtime reused after exact owned graph admission; candidate site deployed and semantically verified |
| Staging-run candidate | [Artifact 11255765702](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37072106319/artifacts/11255765702) | Immutable same-run three-platform native archives, skill and checksums; manifest/source/checksums verified locally; `unpublished-candidate`, not the formal five-platform release gate |
| Final live browser | [37072847760](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37072847760), overall SUCCESS | Exact source and deployed revision; all 12 home/manual/changelog cases at 320/390/768/1440 px pass, zero client scripts and zero failed checks |
| First native candidate-byte journey | [37069775670](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37069775670), overall FAILURE | Same-source successful producer 37068720900 admitted the Windows release executable; normal login/discovery/policy/events/missing-intent and two-SMTP reply/ZIP/search/delete/owned-route cleanup passed; extra outbound probe stopped before send; guarded grant SQL may already have committed |
| Second native candidate-byte journey | [37072844102](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37072844102) | Overall FAILURE at `owned_send_grant_staging_canary_live_slot_or_hold_changed`; normal inbound journey passed again; guarded grant UPDATE executed, send not called; no outbound acceptance/feedback claim |
| Recovery checks producer | [37074671896](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37074671896), overall SUCCESS | Helper-only source `2ea0d09febcaa51c276de0e82e1bdf5074d16f17`; full source gates and [candidate artifact 11256560216](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37074671896/artifacts/11256560216); no provider/site deployment |
| Controlled native recovery journey | [37075181256](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37075181256), overall SUCCESS | Exact candidate bytes from successful same-source producer 37074671896; normal inbound journey plus one held-policy owned self-send, lost-stdout receipt recovery, exact same-key replay, delivered feedback/owner event, inbound archive and exact cleanup |

The final browser report is preserved locally under
`.temp/site-browser-37072847760/site-browser-evidence/report.json`; all twelve
`loading.scripts` counts are zero. The owner also visually reviewed representative
1440/320 home and 1440/390 manual screenshots from the earlier successful actual
staging browser run [37071618309](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37071618309),
finding no clipping, missing CJK glyphs or privacy-notice rendering problems.
Automated geometry/focus checks and bounded representative visual review are not
an exhaustive accessibility audit.

The final native log records candidate admission/extraction,
`progressive_discovery_policy_events_missing_intent_verified`, the two-SMTP
ZIP/reply/search/delete journey, `staging_owned_send_mapping_observed_for_fixture`,
`staging_owned_send_provider_to_rfc_mapping_not_asserted`, and
`staging_owned_send_receipt_replay_feedback_and_inbound_verified`. The optional
self-send used one fresh persisted UUID/ZIP only after a positive scoped grant and
held-policy readback. First stdout was deliberately discarded; server/local
receipt recovery then permitted only identical byte/key replay, preserving the
local/provider identifiers. Actual delivered outcome and owner-visible event,
self-received native ZIP/header/body, and exact task-created message/alias cleanup
passed. There were no no-resend or cleanup-failure markers. The existing grant
slot's atomic guard was retained; the prior unused slot expired normally, not by
an overwrite. Global public sending remained held. This is one owned synthetic
fixture, not a general deliverability SLA, a new send campaign, or production
mail acceptance. Its private provider-to-wire equality observation is not exposed
as raw identifiers or asserted as a global RFC identity contract.

The first browser run exposed provider-injected Web Analytics in browser-UA HTML,
although built assets contained no scripts, plus a keyboard Enter/hash observation
race. Staging-only generated headers now use
`Cache-Control: public, max-age=0, must-revalidate, no-transform`, the documented
[Cloudflare Web Analytics exclusion](https://developers.cloudflare.com/web-analytics/get-started/),
without changing public site headers or zone-wide analytics. The harness waits
for the exact `#main` URL before preserving its original main-focus assertion.
Run [37070636987](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37070636987)
submitted the corrected site but failed its immediate stale-revision smoke; that
failed run is not relabeled green. The final lane polls public GETs for at most
120 seconds, requiring all three exact revision/header/content/TOC contracts in
the same cycle. It never repeats a deploy to wait for CDN readiness.

The bounded graph now online is:

| Component | Serving version / Queue identity | Accepted boundary |
| --- | --- | --- |
| API | `01f14a8e-d5b1-41f9-9f8c-325c2e288ba7` | Fetch only, empty Cron, capture off |
| Maintenance | `3d23d537-6379-4fcb-84c2-2c1b8a9f4857` | Scheduled only, five-minute Cron, capture off |
| Ingress | `09c34d0f-1147-467c-85f0-e7711d96d8fd` | Email only, private same-realm API binding, capture off |
| Lifecycle | `63733c7c-6238-4522-be0f-befb5e8c4799` | Queue only, same-realm D1, capture off; exact domain/event subscription |
| Trace sink | `be786239-402d-4e72-89c9-0acbe88b0b86` | Queue only, empty Cron, separate `privacy_safe=true`; sanitized logs intentionally retained, `capture_off=false` |
| Trace Queue | `fcee510036af42c189e28c0b6ff9508e` | Bounded retention, exact API + maintenance producer pair |
| Trace DLQ | `f023f804b7bd4d8691fbfcb60416a001` | Bounded retention, no producers |

Staging D1/R2/Identity remain separate from production; general sending remains
held and no fake send/provider-feedback rows were seeded in live D1. Each native
journey verified PKCE login, progressive discovery, held policy/quota, owner events
and typed 404/stop for an unsubmitted intent. Its second SMTP fixture references
only the first fixture's proven DATA receipt; ZIP/metadata/search preserve the
RFC reply relation and exact fixture/route cleanup.

The two prior native failures were before send, not proof of absent grant writes.
The second failed at `owned_send_grant_staging_canary_live_slot_or_hold_changed`
after its guarded UPDATE. A routing read found ten list-matcher rules, excluding
the suspected null-shape cause from the observed inventory. No such speculative
normalization was made and no unknown provider submission was replayed.
The [D1 API metadata contract](https://developers.cloudflare.com/api/resources/d1/)
defines `meta.changes` through SQLite total changes, which include trigger writes.
A native SQLite 3.50.4 probe using the actual migration's gate/policy audit triggers
observed one direct gate UPDATE but total-change delta two, and no changes for a
second still-live conditional UPDATE. This exposed the helper's incorrect `meta.changes == 1`
acknowledgment check. The staging-owned UPDATE now returns its top-level gate ID
and requires exactly one integer ID 1, then the existing exact-scope readback;
aggregate counts do not identify the gate row. Actual-migration regression tests
also require a still-live second grant to return zero rows with zero mutations.
The original operator SQL is unchanged. These local results do not by themselves
prove either remote grant state: inspect the existing live grant/audit and allow
normal expiry, never overwrite it, before another authorized send attempt.
Actual inspection [37074323728](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37074323728)
then confirmed gate present, global held, live and unused grant, owned-case prefix,
exact latest matching audit, and the failed request's 22:37 UTC update window, with
323 seconds remaining. The failed acknowledgment had installed the grant and its
audit; no send followed. This closes the concrete aggregate-count diagnosis, not
outbound delivery acceptance. That unused slot was retained until normal expiry.

#### Migration and interruption evidence

The following history explains the retained ownership/witness, not repeated runtime
writes or competing current-state snapshots:

| Run | Actual result and retained evidence |
| --- | --- |
| [37046570528](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37046570528) | Initial legacy API `c3f6401a-1e84-4f51-91df-ae77d90683e9` fetch + scheduled/five-minute Cron, no maintenance/sink/trace Queues; existing private adapters |
| [37053907751](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37053907751) | Full source gates passed, trace Queues and sink submitted; failed because verifier demanded final producer pair in legitimate zero-producer preparation phase; remaining writes skipped |
| [37055035305](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37055035305), [37057224593](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37057224593) | Fresh exact private sink/Queue pins, zero producers, separate retained-log privacy predicate; no application activation |
| [37056569732](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37056569732), [37057818125](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37057818125) | Source/provenance checks passed but hosted job-log download failed before every provider write; actual CLI/token root cause not established |
| [37058454601](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37058454601) | Read admission passed after authenticated GitHub 302 and allowlisted unauthenticated signed-log download were separated; exact typed ownership proof retained |
| [37058617870](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37058617870) | API fetch-only and paused/active maintenance submitted; 1,864.625790695 monotonic seconds, 30 pinned Standard-model samples and both execution-lease counts zero/preserved; failed final graph's unrelated role-absence predicate |
| [37063591034](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37063591034) | Confirmed retained historical contact Worker has no Mail D1/R2/API-or-maintenance-or-sink service/trace Queue capability edge |
| [37065145834](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37065145834) | Full source and active graph gates passed; ingress/lifecycle submits and subscription succeeded; exact source-object equality rejected additive display metadata; site skipped |
| [37067988366](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37067988366) | Bounded schema diagnostic isolated the sole extra source key `name`; exact type/zone_id/domain selectors unchanged |
| [37068720900](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37068720900) | First complete successful staging continuation; all installed graph resources reused, candidate site deployed; followed by native/browser findings above |
| [37071404266](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37071404266) | Full read/provenance admission and routing diagnostic passed before final source producer; no provider mutation |

The initial drain witness combines documented Cron propagation up to 15 minutes,
Standard scheduled invocation wall time up to 15 minutes and a one-minute margin.
Immutable `resources.script_runtime.usage_model`, continuous version/Cron/hold
brackets and retained execution fences are required; elapsed time alone is not a
proof. Pending mailbox work was not cleared. Already-split reuse did not repeat
that initial wait or submit already accepted runtime versions.

The historical staging contact Worker was deliberately retained unchanged after
before/after serving/Cron/capability verification excluded all listed Mail edges.
Production still requires its original role absence. This is bounded capability
graph separation, not population/network isolation or contact-monitor correctness.
The lifecycle source matcher follows
[pinned Wrangler EmailSendingEventSource](https://github.com/cloudflare/workers-sdk/blob/wrangler%404.142.0/packages/wrangler/src/queues/subscription-types.ts):
exact type/zone_id/domain selectors plus only an optional bounded string display
`name`; unknown extras/wrong scope/type still fail. Queue defaults/configuration
were not changed to conceal a failed predicate.

Hosted synthetic Wasm/D1 tests cover broader outbound receipt/replay/outcome
contracts; actual native run `37075181256` additionally proves the bounded real
self-send receipt/replay/delivered-feedback journey described above. Its observed
provider-to-RFC comparison applies only to that synthetic fixture, never a global
provider identifier contract. No heavy local Rust/Wasm/browser build or local
provider/mail write was performed during this staging work.

Staging [36719116852](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/36719116852),
source `17abe25`, passed one-principal native PKCE/two-message receive/search/ZIP/
cleanup and two `limit=1` exact-cosine pages:
`max_abs_error=0.00000000,count=2,order=true,origin_vector=true`; primary/cleanup
`none`. This is not a large-mailbox benchmark or proof of every tie/third-page/
tampered-cursor/ten-address case. Production isolation is real bounded evidence,
not exhaustive formal verification.

The owner's original account belongs to production Identity. Its historical
staging rejection was a realm mismatch, not a production password defect. The
synthetic production journey does not claim the owner's account was exercised.
Correlation is not a complete native Cloudflare trace waterfall. No measurement
establishes large-mailbox throughput or an indexing latency SLA.

### Normal production upgrade preparation and initial read-only failure

The newly authorized v0.1.2 publication requires a normal production upgrade,
not reuse of a bootstrap/API-only lane. Implementation now binds the original
successful online receipt from run `36938451911` / artifact `11199880674` and its
exact deployment/version/store/trace Queue pins. Its retained ingress/events/sink
and trace-schema component trees were compared against source
`45f8dc41c82866ce47877601340113e28e8fb99d`; only package version metadata differs.
This source check is not a fresh production inventory or permission to deploy.

156 focused infrastructure tests passed locally, including seven normal-upgrade
contracts: allowed/held exact policy reads, read/write authority separation,
preflight failure before mutation, migration/API/maintenance ordering, ambiguous
second-submit no retry, retained runtime change rejection and policy drift stop.
Actionlint and diff whitespace checks passed. No local heavy build, production
provider mutation, mail action or workflow dispatch was performed. Hosted full CI,
actual `production-inspect` and normal replacement results remain pending; release
publication/site evidence must likewise be recorded only after the owner's runs.
Those subsequent actual outcomes are now recorded in the current-release section.

Actual production inspection
[37104009114](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37104009114)
passed current policy/owned active graph reads but failed subscription admission
before any writes. The controller had invented a top-level `type=queues` field
and compared destination type to `queues` instead of documented `queues.queue`.
The narrow repair follows the
[Cloudflare subscription response contract](https://developers.cloudflare.com/api/resources/queues/subresources/subscriptions/methods/list/),
retains exact selectors/destination/events, and rejects duplicate identities or
extra paths related to the production domain/main or DLQ. Eight focused tests and
157 infrastructure tests pass; corrected actual read admission then succeeded in
`37104353086` before any normal production upgrade was dispatched.

## Verification proportional to value

The owner's preserved local audit records source-level repair candidates outside
this cleanup: orphan-object cleanup versus accepted-send projection race, allocation
atomicity, ZIP actual-byte cap, re-login marker ordering and no-op read-state
generation changes. They are not fixed by deleting infrastructure/tests/docs. The
untracked owner audit remains local and intact; triage these against product impact
before adding machinery or claiming resolution.

Use focused Rust business-contract tests, Worker/Wasm boundary checks, CLI
cross-platform checks and the site build in hosted CI. Local static syntax/link/
diff checks are fine; artifacts stay under root .temp/.cache. No per-patch audit
report, incident workflow or test of a test merely to inspect its spelling.
Repeat real mail only for a changed delivery boundary or new failure, using
authorized owned synthetic accounts and exact cleanup. Reuse successful evidence.

### Validation ownership and reduced scope

The 2026-11-05 simplification removes the obsolete pre-v0.1.0 production candidate
writer, its dedicated site CI and `check_candidate_site_gate.py`. The gate already
refused published v0.1.0 tags/releases, so it cannot serve the current released
product. `ci.yml` owns automatic candidate/published source checks;
`site-browser-acceptance.yml` retains real browser journeys. Existing staging
candidate preparation and release-backed publication remain supported.

Native-patch acceptance narrows only CLI checks, not independent site or Worker
boundary-test changes. Worker source checks select the affected projects and their
shared dependencies. Mail journeys build Mail; the existing queue journey builds
its sink/ingress/lifecycle group; role-monitor and Identity inbox changes no longer
build Mail or run its boundary suite. Workspace/compiler/lockfile changes and
manual source/deployment lanes retain the complete six-tree build. Only those
manual lanes publish the complete artifact expected by existing deployment readers;
automatic partial checks never masquerade as deployment artifacts. The separate
Wasm `cargo check` pass is removed because the release bundler compiles that target.
Workflow lint runs only for workflow changes.
Manual source/deployment dispatch no longer rediscovers every infrastructure unit
test or reruns the observability gate's unit suite. Changed Python contracts remain
incremental; manual lanes retain their actual configuration/isolation checks.

Unit coverage is not retained merely because it exists. Removed tests include
help-text phrase snapshots, framework argument parsing, default-value snapshots,
UUID-generation checks, duplicated API code mappings/resource projections and
telemetry enum/literal/diagnostic-count checks. Real HTTP/workerd/browser/native
journeys, ownership and consent fencing, persisted-state recovery, billing and
mail-delivery invariants remain. Nine workflow-string tests and the source-spelling
wrapper test are also removed rather than replaced with a testing framework.

The empty permanent-lease generation and string-valued health `api_version`
incidents above illustrate why validators must follow the actual protocol rather
than invent restrictions. Preserve their focused behavioral coverage. The same
principle applies to test maintenance:
[Google's change-detector guidance](https://testing.googleblog.com/2015/01/testing-on-toilet-change-detector-tests.html)
explains implementation-coupled tests;
[Predictive Test Selection (ICSE 2019)](https://arxiv.org/abs/1810.05286)
studies selecting regression tests by change. This repository uses a small
explicit dependency map, not a predictive model. Local selection/syntax checks do
not constitute new hosted runtime acceptance or deployment evidence.

For the earlier simplification, local static validation found no imports of deleted Python
modules; actionlint v1.7.11 accepted retained workflows (local shellcheck/pyflakes
disabled; normal hosted checks remain). The 52 focused infrastructure safety tests
and 22 Mail API privacy tests passed. A separate synthetic ZIP probe accepted
current six-tree and historical seven-tree bootstrap artifacts. Native JavaScript
syntax and local imports passed. This initial local verification did not execute
the hosted Rust/Wasm/runtime pipeline; premerge CI is a separate check. No provider
access/deployment or heavy local Rust/Wasm build occurred.

Premerge source `00d74df` passed [hosted checks 37035990692](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37035990692):
all three CLI platforms, Rust unit tests, Wasm builds, retained workerd boundaries,
infrastructure safety and both site states. Deployment/provider/mail jobs were
skipped. The retired Cargo target and test-only observer entry were corrected
before this pass; this is source acceptance, not production rollout evidence.

On 2026-10-03 the owner selected maintenance-only publication, preserving unchanged
live services. Source `c66dbba` passed [main CI 37038760121](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37038760121)
and [workflow guard 37038759966](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/37038759966).
Application sources, production configs, migrations and site inputs are unchanged
from recorded production source `6414b203`; the lockfile only loses the retired
tracing experiment. No Worker/site deployment, policy change or provider write
was performed. Fresh exact-route GETs returned Mail health 200, anonymous address
list 401, and home/manual/changelog 200 with published v0.1.0 copy and Release links.
These public checks do not re-establish SMTP delivery or private graph inventory.
