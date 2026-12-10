# Privacy and protected task files

Read when explaining mail processing, choosing suitable content, or changing
diagnostics. These processing contracts describe the CLI and service behavior;
verify current availability and sending policy separately.

## Content indexing is separate from diagnostics

Semantic indexing is **off by default**, including for upgraded accounts.
`amail semantic status` is read-only. Enabling or disabling is a separate
account-wide human decision. In lease mode, `semantic enable` and
`semantic disable` execute without a local browser dialog. Legacy profile
mode requires `user` and its normal browser approval unless the owner chose
local bypass. Obtain the human's explicit decision after disclosing the
processing below.

After enablement, background indexing sends eligible retained received/sent
mail only when a usable Voyage embedding is missing. Its subject plus extracted
body text, bounded to the combined first **12,000 UTF-8 bytes**, passes through
OpenRouter to Voyage 4. Newly received mail is filled in while enabled, or after
reenablement if received while disabled. Raw ZIPs and attachments are not inputs.

The approved policy is `voyage4_no_training_retention_v1`: fixed Voyage provider,
no fallbacks, no training (`data_collection: deny`) and response cache off. It is
**not zero data retention**: the upstream provider may retain transmitted mail,
queries and outputs for an unspecified period under its terms. Disabling semantic
processing, deleting mail or clearing amail data does not guarantee upstream
erasure. Describe retention and training separately before any consent change;
`amail semantic status` identifies the active policy. A stricter
OpenRouter account privacy restriction may make the route unavailable; do not
change it or select a fallback merely to finish a mail task. OpenRouter's own
content logging/product-use options are independent opt-ins, not controlled by
amail's cache or provider fields.
See [provider retention](https://openrouter.ai/docs/guides/privacy/provider-logging)
and [OpenRouter logging](https://openrouter.ai/docs/guides/privacy/data-collection).

Disabling stops admission of new document/query provider requests and makes
semantic search unavailable, but does not delete already stored document
embeddings. Already admitted requests cannot recall transmitted bytes; stale
results cannot publish into a newer consent generation. Re-enabling reuses
valid retained Voyage vectors even if published under earlier consent, without
resending that mail. Only missing usable vectors are processed. Old Qwen vectors
still require the approved one-time Voyage migration; after successful replacement
the Voyage vector is reusable. Retry backoff and quarantine are not reset by
switching, and enabling an already-enabled setting does not restart indexing.

A semantic search also sends its query text. When page 1 has further pages, the
service retains the query text and exact query vector in owner-scoped state for
up to **24 hours**; later pages reuse that vector without another provider call.
Ordinary searches do not send a query to the model and work while indexing is
disabled. Avoiding `--semantic` alone does not stop document transfer if the user
has enabled account indexing. An embedding migration never mixes old Qwen and
new Voyage vector spaces or silently grants consent.

`AMAIL_TELEMETRY=off` stops subsequent diagnostic collection/upload, not semantic
indexing or server query retention, and does not delete previous local diagnostics.
`amail config show` exposes non-secret resolved settings; use `config path`
and `config check` to locate and validate the TOML. Environment overrides are
setting-specific; mailbox policy and the credentials backend come from the
trusted daemon's TOML. Keep OAuth tokens and vault key bytes outside that file.
Leave privacy and credential settings under the owner's control.

## Retention and visibility are not the same

Deleted deliveries are not accessible through message/feedback queries. Limited
sender/envelope information and provider feedback may remain for approximately
**90 days** to attribute late events; maintenance delays may extend cleanup.
Complaint blocks/audits can persist until operational review. Ordinary event
queries show only retained feedback for the owner's visible outbound messages,
not private operator notes. Deleting mail does not immediately erase every
operational record.

Accepted local send receipts retain at most **100 intents** in the device's
configured home. They contain intent/local ID and past acceptance, not addresses
or body, and are device-home history rather than current account/server state.
Their absence is not proof of non-submission.

Treat task ZIPs, drafts and Bcc/envelope feedback as private. Keep them in a
protected task-appropriate workspace and clean only files created for the task.
Never include credentials, raw mail, subjects, complete addresses, ZIP paths or
query text in public diagnostics. Operational contact mail can be forwarded to an
external mailbox provider and is not covered by ordinary mail-event cleanup; do
not attach passwords or tokens to a report.
