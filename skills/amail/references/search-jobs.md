# Search filters, pagination and resumable exact work

Read when finding mail, continuing pages or handling a search job. Use
`amail discover search` and installed help for the targeted contract. In v0.5
lease mode, acquire the authorized mailboxes first. Search and sync see held
mailboxes that permit `read` and apply their configured `read_from` scopes to
received mail. Use `--mailbox` to narrow a search to one address. An empty
scoped result describes that query, not all mail in the account.

## Narrow before retrieving content

```sh
amail mailbox acquire alice@mail.moesegfault.dev --mode read
amail sync --limit 20
amail search --mailbox alice@mail.moesegfault.dev --from sender@example.org --unread
amail search --title release --after 2026-01-01T00:00:00Z --before 2026-10-01T00:00:00Z
amail search --meta attachment_name=chart.png
```

Predicates combine with AND. `--after` is inclusive, `--before` exclusive, in UTC.
Other filters include mailbox, to, body, read state, regex and case sensitivity;
use `--semantic` only when meaning-based search helps and its query transfer is
appropriate, including the approved non-ZDR provider's possible retention of
mail/query inputs and outputs for an unspecified period. Disabling does not
guarantee upstream erasure. Semantic indexing is off by default; leave
account-wide consent to the human as described in [privacy](privacy.md).
Enabling fills eligible missing embeddings, not only the current query. Re-enable
reuses valid Voyage vectors; old Qwen projections migrate only once. Ordinary search works with it
disabled; while enabled it does not stop [background indexing](privacy.md).
Search results are compact metadata, not bodies, and do not mark mail read.
Semantic searches have no per-plan fee or request-count quota in v0.3.1; normal
concurrency, request-size and service-protection limits still apply.

Allowlisted metadata keys are `message_id`, `rfc_message_id`, `provider_id`,
`in_reply_to`, `reply_to`, `references`, `content_type`, `attachment_name`.
Distinct `--meta KEY=VALUE` flags combine; a repeated same key is rejected rather
than silently overwritten. `references` matches individual IDs, not concatenated
chains. Metadata patterns are bounded at 512 UTF-8 bytes; ordinary text at 256.
For identity distinctions read [replies](replies.md) only if relationships matter.

## Continue complete pages, not stale result sets

A JSONL `{"next_cursor":"..."}` record is pagination metadata, not a message.
Pass it unchanged with the same filters and `--cursor`; do not decode/edit it.
Current v5 semantic pages reuse the exact first-page server-held query vector,
whose origin expires after at most 24 hours. Do not concatenate restarted pages
with a previous result set.

Collect the bounded intended ID set before `mark` or `delete`; acquire the
required write lease and check the matching action policy before mutation. A
paginate -> mutate -> next-page loop can invalidate its own cursor. If enumeration
becomes stale, restart it without mixing pages, retain completed per-ID work and
never repeat an irreversible action just because listing restarted.

## Resume unfinished work

```sh
amail --machine search --title release --wait-seconds 1
amail --machine search --resume SEARCH_JOB_UUID --wait-seconds 30
```

Replace `SEARCH_JOB_UUID` with the returned job ID. The service may accept durable
work for a large exact search; stdout contains only a **complete** result page.
In `--machine` mode read the versioned stderr job/next-action record rather than
English prose. Default mode prints a prose resume hint. `--resume` accepts no
filters; do not resubmit private filters while that accepted job exists.

`--wait-seconds` bounds only this invocation (default 900, valid 1..86400).
Jobs are owner-scoped and normally retained for 24 hours. Keep the original
mailbox lease context stable while paging or resuming; losing an applicable
lease or changing the visible set may invalidate the continuation. Completion
can return a normal `next_cursor`; use it for the next filtered page, not with
`--resume`.

| Typed state | Action |
| --- | --- |
| Running / `resume_search` | Resume that job; unfinished is not empty. |
| `search_job_stale`, `search_job_expired` | Start a fresh search if still needed. |
| `search_cursor_stale`, `search_cursor_expired` | Restart page 1; never mix old/new pages. |
| Legacy `search_cursor_vector_changed` | Discard the compatibility cursor and restart. |
| `search_job_quota`, `search_work_quota` | Respect concurrent-work/service protection; finish work or wait rather than retry aggressively. These are not subscription search quotas. |
| `semantic_index_incomplete` | Eligible mail awaits indexing, not an empty or partial answer; use bounded waiting/retries of the same query, or resume its accepted job. |
| `semantic_disabled` | Use literal search, or ask the human whether to enable account-wide indexing. |
| `semantic_state_changed` | Read `amail semantic status` and take a fresh owner decision before retrying an uncertain mutation. |

Only an initial cursorless `sync` automatically retries `search_job_stale` once;
other stale pages/jobs require fresh enumeration. None of these failures means
there were no matching messages.
