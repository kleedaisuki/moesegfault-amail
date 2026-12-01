# Checked build artifacts

## TypeScript staging candidate

The rewrite candidate workflow builds and tests all seven bundles, then admits
only its own immutable Worker artifact to the staging writer. The writer
verifies the deployment config and bundle hashes again. Its default `mail`
scope switches the five live Mail Workers; the independently deployed role
monitor and Identity test inbox require distinct scopes and closed synthetic
routes. No scope provisions a missing Worker or changes a paused schedule.

The staging writer first records existing 100-percent deployment and version
IDs. It uploads each verified module without activation through the
[Worker Versions API](https://developers.cloudflare.com/api/resources/workers/subresources/beta/subresources/workers/subresources/versions/methods/create/),
inheriting bindings directly from the observed predecessor version, not the
latest upload. Before switching traffic it reads back the exact JavaScript,
handler surface, bindings and runtime metadata. Only an explicit staging
workflow dispatch under the shared writer lock can switch versions, via the
[Worker Deployment API](https://developers.cloudflare.com/api/resources/workers/subresources/scripts/subresources/deployments/methods/create/).
The writer never reconciles custom domains, Queue consumers, routing rules,
Cron, or database migrations. Public health and control-plane readback are
not acceptance of real mail delivery or Identity journeys.

The JSONL receipt records predecessor IDs and each upload/deployment intent
before the request. When a write result is unknown, stop; read the selected
script's current version and deployment under the writer lock before deciding
whether the next action should continue or pin the predecessor. Neither
upload, switch, nor rollback is replayed automatically.

## Legacy Rust builds

Build Worker trees once in the credential-free hosted producer. The default deploy
path requires full Worker acceptance and the same run's build. Restore its
immutable artifact before secrets, migration, resource or code mutation; never
rebuild supposedly identical Rust/Wasm during deployment. The explicitly reviewed
promotion path below reuses original checked bytes across runs without weakening
their identity or treating a failed writer as successful staging acceptance.

The workflow selects the immutable artifact ID. Its manifest binds source SHA,
run/attempt, Rust compiler, worker-build version, generated trees and every file
hash. Use infra/ci/worker_artifact.py and
actual workflow outputs. A caller manifest, cache hit or partial native pass is not
admission. Mail/sink recheck before submit; changed/missing/extra bytes are refused.

## Reviewed cross-run promotion

Successful source checks and successful deployed acceptance are different facts.
A deployment run that fails after its source jobs succeed can remain the valid
**producer** of its tested artifacts; the writer's failed conclusion remains
failed. Production promotion additionally requires a separate successful,
source-bound real-user **acceptance** run. Keep these coordinates separate:

| Identity | What it proves | What it does not prove |
| --- | --- | --- |
| Original source SHA, run/attempt and immutable artifact IDs | Required native, Worker/Wasm, provider and packaging jobs actually succeeded; original tested bytes exist | A successful deployment or real-user journey |
| Successful acceptance SHA/run and receipt artifact | The deployed exact runtime passed the bounded real semantic journey | A new build or permission to relabel the original artifact |
| Current orchestration SHA/run | Reviewed rollout/recovery tools and applicable authority | Runtime changes are covered by old evidence |

`infra/ci/accepted_staging_artifact.py` admits only its fixed repository, branch,
workflow, first-attempt provenance and named successful source jobs. Artifact
inventories must be complete, unique, unexpired and bound to the original SHA.
The original source must be an ancestor of the orchestration checkout and the
complete runtime/build/configuration closure must match: historical root Cargo,
toolchain and application paths, and the relocated `legacy/` workspace on later
checkouts. Moving the source is not a previous run's acceptance of the new
checkout. Rust Worker archives still store the original logical `crates/…` and
`workers/…` keys and restore generated modules beneath `legacy/`.
The checked-out closure must also be clean. A commit message, version equality,
cache hit, matching binary
name or an arbitrary caller receipt is not equivalent admission.

The adapter records `accepted-staging-artifact/v1` with separate producer,
acceptance and orchestration identities. It restores the original artifact under
the original source/run/compiler identity, **never edits its manifest**, then
rechecks every file hash and exact file set against both the downloaded tree and
installed generated files. `tested_worker_artifact.require_artifact` repeats this
check before each mutation. Missing or changed runtime inputs require new relevant
checks/builds, not a promotion exception. Do not turn this into a general flag for
trusting any older run.

Production requires the successful named semantic-journey job plus its downloaded
`staging-semantic-acceptance/v1` receipt. That receipt binds the original producer,
acceptance checkout/run and exact API/maintenance/sink versions. Source-gate success
alone, or a receipt from another runtime closure, cannot satisfy it. Historical
same-run manifests and controllers retain their original fail-closed contract.

### Narrow recovery and incremental verification

For the one reviewed v0.3.1 partial transition, `staging_semantic_recovery.py`
admits original run `40188956353` and its exact owned API, paused maintenance,
sink, queues and original scheduled-cohort witness. Read-only schema diagnosis
comes first. A named continuation may activate only the remaining admitted work;
it must not redeploy the API/sink, reapply an already recorded migration, repeat
the completed 31-minute wait or call the failed overall run successful. Unknown
read/write outcomes still require exact owned reconciliation, never blind replay.

Choose incremental CI by changed inputs and accepted closure, not by a desire to
make every run green. A tooling-only correction should run its affected contracts;
an unchanged runtime reuses prior native/Wasm/provider evidence. Merge or promotion
must still verify the exact accepted runtime closure, while changed site/browser
inputs receive their relevant checks. This avoids repeating green runtime suites
without silently assuming unrelated orchestration changes are safe.

`infra/ci/changes.py` classifies the event delta, using push `before` or the prior
PR head on synchronization rather than rechecking every earlier PR commit. CLI,
Worker and site jobs run only for affected inputs; tooling deltas select changed
or directly inferred Python test modules instead of rediscovering the entire
historical suite. Unaffected jobs retain their established names but are actually
skipped, never represented as fresh passes. A recorded accepted candidate is used
on merge only after live producer-job verification and exact runtime-closure
admission. Named promotion/recovery/semantic journeys do not trigger broad source
regressions merely because they are new workflow runs.

Wrangler can bundle JavaScript after restoration; generated hashes do not alone
prove uploaded-byte identity. Preserve checked entry adapters/module resolution/
pinned packaging. Do not casually add --no-bundle or a packaging experiment.

## Submission and release

worker_deploy_result.submit makes one bounded Mail/sink submission. Timeout is
submit_timeout_ambiguous, not absence. UUID from failed submit is recovery metadata,
not success. Duplicate/missing UUID or oversized output supplies no target.
Serving/binding/privacy readback remains mandatory; version_captured cannot start
a dependent deploy. Lost logs/watch handles never authorize provider-write replay.

The published Rust release `v0.4.0` and its assets remain immutable. Starting
with `v0.4.1`, tags select the C# CLI and daemon when the site,
Native AOT project, executable version and release notes agree. The five public
platform names and archive layout stay unchanged. A release dispatch with
`preview_native_aot` assembles `preview-native-aot-<tag>` without a version bump,
public Release, production check, or site write. On `main` this exercises the
normal native build path. On the named rewrite branch, it exercises the same
assembler with the exact five archived, accepted platform inputs, bound to the
producer and real staging receipts by `infra/release/native-aot-preview.json`:

```sh
gh workflow run release.yml --ref codex/runtime-rewrite -f preview_native_aot=true
```

That retained-input dispatch is valid only while the pinned archives are
available and the reviewed build-input closure still matches the producer.
The original producer and staging attestations keep their recorded test
closure; newer test-only changes do not replace those attestations or require
rebuilding the archived preview.
The tagged Native AOT build keeps all five original standalone filenames and
adds five separately named `-split-` archives, each containing the matching
`amail` and `amaild`. The same release contains the agent skill and one checksum
manifest covering all eleven archives. Rust tags through `v0.4.0` keep their
original manifest and asset set. Public asset, recovery and site gates require
the exact inventory for the tag; a standalone preview cannot satisfy them.

The tagged build checks both exact layouts against the published Rust baseline;
its same-run Windows standalone and split archives must both pass real staging
device login. The split Windows receipt identifies both executable hashes.
The rewrite branch admits a separate non-publishing rehearsal of those same
build, assembly and staging steps:

```sh
gh workflow run release.yml --ref codex/runtime-rewrite -f rehearse_native_release=true
```

The rehearsal never creates a tag, publishes a GitHub Release, activates a
Worker or launches the site. Production signing and serving checks remain
separate from its evidence.
When only Apple Silicon proof is missing, adding
`-f rehearse_macos_arm64_only=true` runs both layouts on the same `macos-15`
runner without rebuilding the other targets. The focused run emits only the
two arm64 archives; it does not assemble a release or execute a staging device
login.

If existing platform jobs already checked all ten archives, the rewrite branch
can rehearse the reviewed originals without rebuilding:

```sh
gh workflow run release.yml --ref codex/runtime-rewrite \
  -f rehearse_reviewed_native=REHEARSE_REVIEWED_NATIVE_ARCHIVES
```

The [reviewed source record](../infra/release/reviewed-native-rehearsal.json)
pins the original run attempts, archive artifact IDs and SHA-256 digests.
It is tied to those runtime inputs: use the normal rehearsal after a native
source or contract change, rather than replaying obsolete binaries as current.
The rehearsal verifies the original producer job and checkout inputs for each
archive, then runs the real Windows staging device flow against the extracted
standalone executable and the original split pair. It requires the same
staging Worker versions before and after the device flow. On success, the
same run emits the checksummed `reviewed-native-preview-v*` bundle and a
separate `reviewed-native-provenance-v*` artifact with
`REVIEWED-PROVENANCE.json`. Use both artifacts from that run when trying the
unpublished split package. Rehearsal receipts never substitute for the tagged
run's assembly, real Windows staging check, or production gate.

The `v0.4.1` tag alone accepts the four original macOS standalone and split
archives from [rehearsal run 46527331263](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/46527331263).
The [promotion record](../infra/release/macos-release-reuse.json) binds the
producer attempt, artifact IDs, archive hashes and executable hashes, while the
restore job checks that the original build inputs still match the tag. A
custom promotion attestation identifies the original producer without implying
a rebuild or a new macOS execution test. An independently triggered site
release check verifies that predicate and the four pinned archive digests;
the other archives retain standard build provenance. Mach-O declares a macOS
12.0 load floor; the original hosted runs do not establish execution on macOS
12–14.
Linux and Windows are built from the tag as usual.

Recovery can reuse only the original tagged run's assembled and accepted
assets, with a fresh production check.

Native AOT publication requires a separately admitted
[production TypeScript receipt](../infra/release/typescript-production.json).
The checked
[`typescript-production-plan.json`](../infra/release/typescript-production-plan.json)
pins the distinct offline candidate: all 35 artifact members match the
staging bundle, the six production role configurations match the archived
Rust configuration after normalizing the entrypoint and migration-directory
names, and all 21 migration files match byte for byte. The plan lists the
independent production role monitor separately and excludes the staging-only
Identity inbox. It contains no production deployment IDs and cannot act as
the release receipt.

To reproduce it, restore the same-run checked and staged Worker bundle (run
`46515439009`, artifact `15424222670`), the Mail rollout journal (artifact
`15425481081`), the independent monitor bundle and journal (artifacts
`15393415259`, `15394587452`), and the inbound/outbound witness JSONs
(artifacts `15425598982`, `15427480537`) to the repository's `.temp` directory.
The inbound receipt attests the archived Rust header and regex cases; the
two live Mail runs reference the same checked v0.4.1 Windows executable.
Restore the distinct public Rust v0.4.0 inbound receipt (run `46517585174`,
artifact `15425834383`) as well. It proves old-client compatibility, not
Native AOT acceptance; the executable digests must not match.
The independent monitor proof is retained only if its module, configuration
and migrations are byte-identical to the new artifact.

```sh
python -m infra.rewrite.production_plan \
  --candidate "$mail_bundle" --staged "$mail_bundle" \
  --deployment "$mail_staging_journal" --monitor "$role_monitor_staging_journal" \
  --monitor-bundle "$role_monitor_bundle" \
  --inbound "$inbound_witness" --outbound "$outbound_witness" \
  --rust-inbound "$rust_inbound_witness"
```

The trusted live predecessor is still needed: verify serving versions,
binding targets, schema, Queue producers/consumers, Cron, routes, visibility,
capture settings and current outbound policy before any upload. Keep exact
predecessor versions for rollback. The manual [cutover lane](operations.md#runtime-rewrite--c-native-aot-and-typescript)
compares a fresh production observation with the reviewed predecessor
checksum. Cloudflare [separates version upload from
deployment](https://developers.cloudflare.com/workers/versions-and-deployments/);
only a complete independent serving readback can create the release receipt.
Retain shared storage and journals; independent Worker rollout can temporarily
mix runtimes, so unchanged state contracts matter more than rollout percentages.

The reviewed `amail-typescript-production/v1` record has
`realm: production`, the exact TypeScript producer `source_sha`, and a
`workers` map keyed by the five roles in the production Mail graph. Each
entry binds the configured `script`, `deployment_id`, `version_id`, and tested
`module_sha256`; the independent role monitor and staging-only Identity test
inbox are outside this gate. The release requires the plan's exact source and
module digests, checks the unchanged
TypeScript source/configuration closure and reads back the single serving
version and byte digest of each role before the existing production health,
API protocol and D1 outbound readiness checks. The release workflow has no
authority to upload, deploy or admit the Workers, and staging evidence cannot
stand in for production.

An offline handoff rehearsal used the exact checked Worker artifact from
run `46515439009`. The cutover generated a receipt using the existing
stateful mock provider; the release verifier consumed that receipt directly.
It accepted the release-rehearsal source `6a01a63` and independently read back
the deployment and module for all five roles in the fixture. Changed module
bytes and partial traffic both failed admission. This exercises the
receipt boundary between the two workflows without contacting production
or creating the repository's production receipt.

Historical Rust release gates cover all five native platforms and use
rust-toolchain.toml. The default path builds/tests all five; reviewed candidate
promotion can reuse the
three already-tested native executables and compile/version-smoke only the two
missing targets, without repeating the green regression
suite. `infra/release/promote_candidate.py` requires the checked-in
`infra/release/accepted-candidate.json` producer/acceptance chain and unchanged
runtime closure. It verifies the original complete candidate manifest, file set
and checksums before extracting executables. Newly packaged release archives keep
the executable bytes unchanged and include `BUILD-PROVENANCE.json`, separating
original native source/run/artifact identity from current packaging source/run.
They are not represented as newly compiled binaries. This separation follows
[GitHub's immutable artifact/digest model](https://docs.github.com/en/actions/tutorials/store-and-share-data)
and [SLSA provenance's source/build identity](https://slsa.dev/spec/v1.2/provenance):
the original builder and later packager remain distinct. This is not a claim of
SLSA-level certification. The release workflow attests
the actual new archive bytes, publishes the matching Skill and `SHA256SUMS`, then
checks every public asset against that trusted manifest. Never replace tag/assets
to hide recovery or smoke failure.
[Validation](validation.md) records delivered sources/outcomes.
Recovery uses immutable owned receipts plus current readback; elapsed time is not
drain proof. See [operations](operations.md) and [bootstrap](fresh-mail-bootstrap-workstream.md).

## Unpublished CLI candidates

`infra/ci/cli_candidate.py binary` packages the existing three native CI hosts
after release-mode tests/build. Each archive contains only the executable, README
and license; its producer metadata binds version, source SHA, run/attempt, target
and checksum. `assemble` requires all three same-run producer artifacts with exact
file sets and unchanged bytes before adding the agent skill ZIP, `candidate.json`
and `SHA256SUMS`. Review artifacts stay under `.temp/ci/cli-candidate` and use
explicit `candidate` filenames. They do not create a Git tag, GitHub Release or
public download, and are not a substitute for the five-platform release gate.
The reviewed promotion path above may consume this exact bundle as provenance;
it does not retroactively make the candidate a public release or skip the two
previously unbuilt platforms.

Hosted integration should upload each matrix producer separately, download those
same-run artifacts with merge enabled, assemble once, and retain the resulting
bundle for user acceptance. Never assemble by fetching historical public assets.

## Staging email and lifecycle adapters

`infra/deploy/deploy_staging_adapter.py --component ingress|events` selects only
the v0.1.2 candidate branch, explicit staging environment and `RUN_STAGING_V012`
confirmation. It rechecks the same-run artifact immediately before its single
Wrangler submission. Ingress secrets use a restricted temporary file under
`.temp`, removed on all exits; no provider output is printed. An observed UUID
on a failed submit is only recovery metadata, never automatic replay authority.

After both exact versions are captured, `check_staging_adapters.py` accepts
`--ingress-version` and `--events-version` (or their `AMAIL_EXPECTED_*_VERSION`
environment equivalents). It brackets exact single-version serving deployments
around immutable TOML-derived bindings, sole email/Queue handlers, capture-off,
empty schedules and private public surfaces. Lifecycle Queue inventory resolves
exact staging names; main Queue has exactly the staging events consumer, its
reviewed retry/batch settings and staging DLQ; neither queue accepts unexpected
worker producers/readers. A complete account subscription inventory must contain
exactly the reviewed domain-scoped lifecycle path to that Queue. A second graph
read must match the first. No message body, dequeue, sending or acknowledgment is
performed. This is adapter acceptance, not API readiness or drain evidence.

Queue provisioning in `ensure_email_events.py` creates only after the existing
bounded Cloudflare Queue catalog positively establishes exact-name absence.
Auth/network failures, malformed/truncated inventories and duplicate identities
stop without creating a resource. This also preserves normal production behavior
while replacing the unsafe assumption that every failed Wrangler info means absent.

The mapping uses Cloudflare's [Queue consumer schema](https://developers.cloudflare.com/api/resources/queues/subresources/consumers/)
(batch timeout milliseconds and DLQ name) and its [paginated subscription list](https://developers.cloudflare.com/api/resources/queues/subresources/subscriptions/methods/list/).
Focused source/mocked-provider contracts run with
`python -m unittest discover -s infra/tests -p test_staging_adapters.py`;
`python infra/deploy/check_staging_adapters.py --source-only` needs no credentials.

## Device-code backend rollout

`infra/deploy/device_backend.py` is the API-only successor to the completed schema
0019 epoch. Its workflow builds the Mail Worker once, checks the actual workerd
billing-code paths, packages with `artifact-create`, and restores those exact
same-run bytes with `artifact-restore` before each realm writer. The manifest
includes the generated Mail tree, both event wrappers, both reviewed Worker
configurations, and migration 0020; tracked inputs are checked, never overwritten
by restoration. The workflow chooses the immutable producer artifact ID.

`deploy staging|production` admits only the current source/run's first trusted
main invocation and its explicit `RUN_DEVICE_BACKEND_STAGING|PRODUCTION`
confirmation. It reads the exact completed predecessor graph and full schema 0019,
applies the sole pending additive 0020 migration, and submits the API once.
Maintenance, its Cron, sink, queues, adapters, mail data and sending policy remain
unchanged. Public health and the code-entry page are bracketed by exact serving
and retained-graph readbacks. Application secrets are inherited rather than
re-uploaded: [Wrangler deploy preserves existing secrets](https://developers.cloudflare.com/workers/wrangler/commands/workers/#deploy),
while plain variables continue to come from the reviewed configuration.

Production additionally consumes this same run's staging deployment receipt and
successful real native/browser acceptance, bound to the same source, producer
artifact and staging API version. Staging credentials are not borrowed by the
production job. The workflow owns the existing per-realm graph writer lock and
orders build → staging → native/browser acceptance → optional production.

Successful receipts are `.temp/device-backend-{realm}.json`. Intent, migration,
submit/version and capture readback coordinates remain in the corresponding
`-partial.jsonl` journal even if a later phase fails. An unknown result never
triggers automatic migration or deployment replay; inspect the owned boundary
and implement a named continuation if needed. A second ordinary invocation cannot
adopt an already advanced schema/API as its old predecessor.

The named device completion admits only producer run `42070608438`, source
`43c14c9d7fe966957665e67a2e1b87cb256b37e3`, build artifact `13435962042`, and
successful staging receipt `13437177224`. Its build and staging jobs succeeded;
the overall run remains failed because the native journey's logout cleanup did
not complete. `AMAIL_DEVICE_SOURCE_RUN=42070608438` enables `source-admit`, which
checks those immutable identities, successful jobs, and the unchanged complete
runtime closure. It never rewrites the original build manifest or rebuilds bytes.
`verify-staging` reads the already installed API/schema 0020 and writes a separate
current-orchestration verification receipt; `deploy staging` is forbidden in this
mode. Production requires that read-only witness and a newly successful native
journey, preserving the old staging deployment identity and new acceptance
identity separately. Its production receipt names the current orchestrator and
original producer independently; this is not a general older-artifact bypass.

`AMAIL_DEVICE_ACCEPTANCE_RUN=42073709631` separately admits only the successful
reuse and native/browser journey jobs at source
`2979c52a55306f9859ba30cec66248481ddac137`, staging artifact `13437945110`, and
acceptance artifact `13436979065`. That run's production preflight failed; it is
not relabeled successful. A production-only continuation reuses its completed
journey while still requiring a fresh current-run staging graph witness and
unchanged runtime closure. Production receipts retain this acceptance identity
alongside the original build and current orchestration identities.

`inspect-production` reads only the pinned production predecessor and schema 0019,
without requiring build or staging receipts. Production graph readback needs
`CF_EMAIL_ROUTING_TOKEN` for the existing direct-forward audit, even though API
replacement does not re-upload any application secret. Failure diagnostics retain
snake-case machine codes, the controller phase and repository function/line; they
never include exception prose, provider bodies or local variables. Preflight
failures therefore remain diagnosable before any writer checkpoint exists.
