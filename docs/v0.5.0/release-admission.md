# v0.5.0 release admission

This is a release dependency record, not a deployment authorization or receipt.
The [product contract](architecture.md) and [release notes](../releases/v0.5.0.md)
define the version. The last published CLI and admitted production Mail graph
are recorded in [validation](../validation.md).

## Checked inputs and staging

- A trusted source commit must build the five original platforms in standalone
  and split layouts, with v0.5.0 source and site version metadata. Use the real
  candidate archives for checks: original-profile client and local-state
  compatibility, a Linux device-code login backed by the provisioned vault key
  in an environment without a user D-Bus or display, daemon restart, lease
  acquisition and automatic renewal, and policy decisions. Retain the package
  and executable hashes, not just the build result.
- Build the TypeScript artifact once. Verify the exact module, deployment
  configuration, and migration hashes. The 0001–0020 migration prefix and role
  topology stay unchanged; the additive tail is
  `0021_lease_sessions.sql`. The rehearsal must exercise existing profile
  sessions and mailbox locks across the forward migration, and old and new
  holders must contend through the same arbiter.
- Stage the checked artifact under `amail-staging-graph-writer` after applying
  the reviewed additive migration to the existing staging D1. Read back the
  migration prefix/tail and serving Worker bytes independently. Bind successful
  staging tests to this serving configuration and the checked native executables.
  The Windows standalone and split release witnesses use the same release
  artifacts and the existing paired staging Identity realm. No change to
  entitlement or spending is part of the witness.

The explicit staging-only lease migration is available via:

```sh
gh workflow run rewrite-candidate.yml --ref codex/mailbox-leases-v0.5.0 \
  -f staging=replace -f scope=mail -f confirm=RUN_AMAIL_TYPESCRIPT_STAGING_LEASES_0021
```

This uses the exact same-run tested bundle and the existing staging writer
lock; it accepts either structurally exact 0020 or 0021 on the configured
staging D1 and applies only the 0021 tail. The read-only `staging=inspect`
variant observes the same schema and serving roles without writing. Review an
unverified migration request against the live migration history and original
journal before retrying. These commands do not update production.

The older-source [staging run 48533837205](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48533837205)
verified schema 0021 and serving deployments. Its subsequent Windows witness
stopped at the checked artifact's migration-prefix comparison before browser
login. A checkout with `core.autocrlf=true` reproduced the mismatch: the
archived Rust SQL was CRLF while the packaged and checked-in TypeScript SQL was
LF. Attribute rules now pin both paths to LF, preserving the existing byte
comparison. This is checkout evidence; the fix requires a successful hosted
witness bound to the final artifact.

### Admitted staging Worker and native evidence (2026-12-10)

[Staging run 48539795949](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48539795949)
verified schema 0021 and serving versions from source
`2496ff865c9d8cd6ba9101ae83a8156af363a719`. The stage activated the checked
API at version `3ee56469-82d0-4abe-82db-1a3f68c1c63a` and independently
verified the other four Mail roles retained their checked bytes.

| Original artifact | Evidence |
| --- | --- |
| [16401459139](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48539795949/artifacts/16401459139) | Worker manifest SHA-256 `7b8be0e36db2264a3c1e641b29a611595f2c6b40e7cdd1637557075aebea9b30`. API module `46f1b115fc80699ed1321de25b208663e099929ce75c335468264468cb3652c2`. |
| [16403590353](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48539795949/artifacts/16403590353) | Staging journal SHA-256 `dcd0ffa281a2778cf1463d3b618822d8367b2180d1af54dd302e13c91232ed2d`. Its final `deployment_verified` record names the same Worker manifest. |
| [16402693171](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48539795949/artifacts/16402693171) | Combined HTTPS receipt attests the same API module with 18 Linux Native AOT, Mail, and compatibility checks. |
| [16404250603](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48539795949/artifacts/16404250603) | Real staging Identity and Billing acceptance SHA-256 `b64643f624dc5a9c1c0ebd4a52979ded52d50bb08a3a9d92650a60571444ef2a`. Its Windows executable hash `6cfd2ea386ff60f0ea537eba46304fcb3af4f380b5925354cfa15ee647555ee4` matches [original archive 16402917738](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48539795949/artifacts/16402917738). |

The Windows job read back the serving versions before and after the real
journey; approved device login persisted across daemon restart, address list
worked without a terminal Profile or local approval, browser denial left
no local session, hosted Billing navigation was cancelled with unchanged
entitlement, and native/browser sessions were removed.

[Pull request producer 48540981377](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48540981377)
built the `4ee3007` feature head's synthetic merge source
`87e86b13d5d4df7727e72add5adbd933f7d94a5e`. Its
[Worker artifact 16404365016](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48540981377/artifacts/16404365016)
matches the original staged artifact byte-for-byte on all 36 module, config
and migration members; the manifests correctly preserve different producer
identities. The Git Worker closure is unchanged between `2496ff8` and
`4ee3007`. Retain the original staging artifact, journal and acceptance
coordinates for backend promotion. The later producer completed successfully
on all five standalone native platforms, including the native Skill changes.
Its [combined receipt 16404166218](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48540981377/artifacts/16404166218)
matches the checked API and Linux x64 executable SHA-256
`ef55820017a9671f13382c960063fa6c1e8c6ae08d5e810791a84ef6707530b9` from
[archive 16403466249](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/48540981377/artifacts/16403466249).
The 18 scenarios include a transient policy bypass that preserves both the
configuration and the server lease requirement. This producer does not replace
the earlier real Windows witness or supply final tagged split archives.

The public tag must point to a commit on trusted `origin/main`. The tag
workflow builds fresh standalone/split packages for all five platforms,
runs the exact Linux x64 package inputs against the headless scenario, and
requires both original same-tag Windows layouts to pass real staging device
acceptance. The production gate independently requires the admitted serving
Worker bytes and matching runtime source closure. Publish and site jobs
consume only the assembled, checksum-verified tagged bundle and live gate
results.

## Production upgrade

The initial TypeScript cutover workflow is a predecessor, not a general
release publisher. `infra/rewrite/production_plan.py` pins the older producer
and witnesses and requires the complete migration set to equal the archived
Rust set; `infra/rewrite/production_cutover.py` verifies schema 0020 and does
not apply schema migrations. The checked-in v0.4.1 production plan and receipt
remain historical evidence. The separate
[`rewrite-production-upgrade.yml`](../../.github/workflows/rewrite-production-upgrade.yml)
workflow admits the original staged artifact and can advance the existing production
Mail database by exactly the checked 0021 tail.

Run the read-only inspection from `main`, and review the exact predecessor
checksum and the five existing production pins in the resulting journal:

```sh
gh workflow run rewrite-production-upgrade.yml --ref main \
  -f mode=inspect -f confirm=INSPECT_TYPESCRIPT_PRODUCTION_LEASES_0021
```

Once other production graph writers are frozen, apply from the same commit using
the first-attempt inspection run and its checksum:

```sh
gh workflow run rewrite-production-upgrade.yml --ref main \
  -f mode=apply -f confirm=APPLY_TYPESCRIPT_PRODUCTION_LEASES_0021 \
  -f freeze=FREEZE_PRODUCTION_GRAPH_WRITERS \
  -f reviewed_inspection="$INSPECTION_RUN" -f reviewed_predecessor="$PREDECESSOR_SHA256"
```

1. With the new run bound to a trusted source, admit its exact artifact ID,
   manifest hash, staging rollout and acceptance receipts. Compare all
   historical migration hashes and the exact 0021 tail. Reuse an independent
   unchanged peripheral witness only if its module, configuration and
   migrations remain byte-identical.
2. Independently inspect the live production role/binding/schema graph and
   capture the predecessor fingerprint. Apply only under the existing
   production writer lock and approved freeze, to the existing D1. Verify the
   0021 schema and history before activating any Worker that selects the new
   columns. Reuse the checked staged bundle; verify its uploaded and then
   serving module hashes. Capture independent before/after evidence for every
   configured role; binding targets and provider policy remain unchanged.
3. For an ambiguous response, inspect the exact D1 history or Worker operation
   before another mutation. Before reverting to older API bytes, stop new
   lease-mode admissions and renewals and drain in-flight work. Wait for the new runtime to
   expire and clean up `kind='lease'` sessions and their mailbox holds, then
   verify their absence: the older API interprets those rows using its legacy
   enrollment rules and session-based TTL, ignoring the new per-mailbox
   deadline. Keep the new API serving while the drain remains unverified.
   Application rollback uses the known previous Worker pins and retains the
   additive D1 schema, existing profiles, journals and messages. Validate
   installed old clients against the compatible API. Publish v0.5.0 only after
   the new API is serving.
4. Admit the successful apply job's production receipt to
   `infra/release/typescript-production-receipt-v0.5.0.json`. The tagged
   release checks the source closure, production health/outbound gate, same-run
   native acceptance and public asset bytes. The release tag must name a commit
   on `origin/main` after release metadata and evidence are integrated. The
   site can switch its published state when the complete nondraft release and
   checksums are public.

The protected production environment and its confirmation inputs remain in
force. A local fixture, a candidate site, and a staged module are distinct
from a completed production rollout and public release.
