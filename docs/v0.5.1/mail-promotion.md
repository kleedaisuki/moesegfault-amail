# v0.5.1 Mail runtime promotion

The v0.5.1 CLI sends archives with an optional sender display name. Deploy the
new parser in the production maintenance Worker before the compatible Mail API
and publish the CLI only after both runtime modules are verified. Schema 0021,
Worker bindings, queue consumers, schedules, and sending policy remain as-is.
The existing v0.5.0 upgrade workflow remains a historical migration lane.

## Admit the checked staging run

Build and stage the release source on trusted `main` using the existing lease
candidate lane. Staging already has 0021; the workflow rechecks it and does not
repeat the migration when present.

```sh
gh workflow run rewrite-candidate.yml --ref main \
  -f staging=replace -f scope=mail -f confirm=RUN_AMAIL_TYPESCRIPT_STAGING_LEASES_0021
```

The normal production patch path admits the original successful first-attempt
staging run, rather than a local rebuild. Its manifest, activation journal, combined Linux
HTTPS journey, and real Windows staging acceptance must agree on source and
artifacts. Maintenance and API are the only eligible changed modules; the other
three live roles and independent role-monitor bytes must match prior evidence.
Tools and release docs can follow the staging SHA on `main`; the production
jobs and tag gate require an unchanged Worker/deployment closure.

### Recover the original acknowledged staging upload

Run 48782757091 completed its producer checks but stopped immediately after
receiving the API upload ID. Its durable journal records neither a deployment
request nor a maintenance upload. Inspect that exact API version and unchanged
serving predecessor before running the one-use recovery:

```sh
gh workflow run rewrite-staging-v051-recovery.yml --ref main \
  -f mode=inspect -f confirm=INSPECT_AMAIL_STAGING_V051_48782757091
gh workflow run rewrite-staging-v051-recovery.yml --ref main \
  -f mode=resume -f confirm=RESUME_AMAIL_STAGING_V051_48782757091
```

The recovery holds the staging writer lock across activation and the original
Windows candidate's real-user witness. Only maintenance is uploaded. The API
is re-used by its exact acknowledged version ID, and the recovered graph is
bracketed by readback before and after the Windows journey. Keep original
producer provenance distinct from the recovery run's serving and user
acceptance evidence.

For this exact producer, retain `STAGE=48782757091` and set `RECOVERY` to the
successful first-attempt `resume` run. Production intake pins the original
artifact IDs and partial journal and checks the recovery's predecessor,
acknowledged API upload, schema review, ordered activation, and final serving
pins. The new Windows receipt must match the executable in the original
archive, with both serving readbacks around the actual Identity journey. A
read-only recovery inspection supplies predecessor evidence only.

## Inspect, apply, and record

Use the same original staging run ID in both production dispatches. For recovered
staging also pass `-f recovery_run="$RECOVERY"` to both. Once other graph
writers are frozen, apply from the same trusted `main` commit as inspection.
The first inspection journal record contains the review checksum.

```sh
gh workflow run rewrite-production-product-patch.yml --ref main \
  -f mode=inspect -f staging_run="$STAGE" \
  -f confirm=INSPECT_TYPESCRIPT_PRODUCTION_PRODUCT_PATCH_V051

gh workflow run rewrite-production-product-patch.yml --ref main \
  -f mode=apply -f staging_run="$STAGE" \
  -f confirm=APPLY_TYPESCRIPT_PRODUCTION_PRODUCT_PATCH_V051 \
  -f freeze=FREEZE_PRODUCTION_GRAPH_WRITERS \
  -f reviewed_inspection="$INSPECT" -f reviewed_predecessor="$CHECKSUM"
```

The protected production workflow uses the existing graph writer lock. It
requires the v0.5.0 deployment coordinates and independently rechecks schema,
contract and module bytes before and after the write. A prior operation journal
containing a provider call fences replay; establish its actual state from that
journal and provider readback before choosing any recovery. A possibly lost
acknowledgement never justifies a repeated deployment request.

Download `typescript-production-product-patch-receipt-$APPLY` from the exact
successful production run. Preserve `plan.json` and `receipt.json` byte-for-byte
at `infra/release/typescript-production-product-patch-v0.5.1.json` and
`infra/release/typescript-production-receipt-v0.5.1.json`. The tag job checks
these files against production-serving identifiers and bytes and the tagged
source closure before it publishes release assets.

The separately named `typescript-production-product-patch-unadmitted-$APPLY`
artifact retains the original plan and any generated receipt for diagnosis even
when the public smoke or release-admission upload fails. Use that copy with the
original journal to correlate readback after an interrupted release. Only the
success-only admission artifact authorizes the release record; a failed witness
requires fresh public and serving-byte verification before admission.
