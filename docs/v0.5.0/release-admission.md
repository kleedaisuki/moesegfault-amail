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

## Production dependency

The initial TypeScript cutover workflow is a predecessor, not a general
release publisher. `infra/rewrite/production_plan.py` pins the older producer
and witnesses and requires the complete migration set to equal the archived
Rust set; `infra/rewrite/production_cutover.py` verifies schema 0020 and does
not apply schema migrations. The current checked-in v0.4.1 production plan and
receipt remain historical evidence. The 0021 release needs a post-cutover
admission path that accepts the immutable staged artifact and an additive schema
transition; changing only the checked-in digest would neither deploy nor verify it.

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
   lease-mode admissions and drain in-flight work. Wait for the new runtime to
   expire and clean up `kind='lease'` sessions and their mailbox holds, then
   verify their absence: the older API interprets those rows using its legacy
   enrollment rules and session-based TTL, ignoring the new per-mailbox
   deadline. Keep the new API serving while the drain remains unverified.
   Application rollback uses the known previous Worker pins and retains the
   additive D1 schema, existing profiles, journals and messages. Validate
   installed old clients against the compatible API. Publish v0.5.0 only after
   the new API is serving.
4. Admit the real production receipt to `check_ts_production.py`. The tagged
   release checks the source closure, production health/outbound gate, same-run
   native acceptance and public asset bytes. The release tag must name a commit
   on `origin/main` after release metadata and evidence are integrated. The
   site can switch its published state when the complete nondraft release and
   checksums are public.

The protected production environment and its confirmation inputs remain in
force. A local fixture, a candidate site, and a staged module are distinct
from a completed production rollout and public release.
