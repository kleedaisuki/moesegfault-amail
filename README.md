# amail

**amail** is an agent-first mail CLI backed by Cloudflare Workers at
`mail.moesegfault.dev`. A moeSegFault account can manage up to ten
`@mail.moesegfault.dev` addresses. Authentication is delegated to
moeSegFault Identity; agents handle mailbox operations through the CLI.
Public sending is scoped to agent-workflow transactional notifications and
related replies, not campaigns or unrestricted person-to-person mail. New storage
starts held; production sending was explicitly enabled for v0.1.0.
Emergency holds and abuse operations remain in
[`docs/outbound-abuse-operations.md`](docs/outbound-abuse-operations.md).

Mail bodies and attachments cross the agent boundary as ZIP packages, not
unstructured CLI output. Search supports structured filters and server-side
semantic matching. The default CLI output is compact, pipe-friendly text;
`--human` opts into presentation for a person.

| Component | Development source | Runtime |
| --- | --- | --- |
| CLI and local daemon | [`native/amail`](native/amail/README.md) | C# Native AOT for Windows/macOS/Linux; standalone and split layouts |
| Cloudflare service | [`workers/ts`](workers/ts/README.md) | TypeScript API, ingress, maintenance, lifecycle, trace, role monitor and staging Identity test inbox |
| Worker topology and migration history | [`workers/deployment`](workers/deployment/README.md) | Cloudflare bindings, schedules and D1 migrations |
| Public release site | `site` | Astro/TypeScript on Cloudflare Workers |

The immutable public v0.4.0 download uses the Rust implementation in
[`legacy`](legacy/README.md). The
[candidate workflow](.github/workflows/rewrite-candidate.yml) checks the five
Native AOT packages and all seven TypeScript Worker roles independently of that
release. The [validation ledger](docs/validation.md) records what is serving in
staging and which binaries were actually exercised.

For new Native AOT installations, prefer the [split bundle](docs/split-install.md):
`amail` is the interactive client and `amaild` owns local state and background
work. Install and upgrade both from one versioned archive. The existing
standalone archive remains available for one-file installations and scripts.

## Install

Download the archive for your platform and chosen published version from
[GitHub Releases](https://github.com/kleedaisuki/moesegfault-amail/releases).
Check its digest against `SHA256SUMS` in the same release. Each CLI archive
contains the `amail` binary and license. Build the published Rust implementation
with `cargo build -p amail --locked --release` from the `legacy` workspace.

Install binaries in `~/.amail/bin` (`%USERPROFILE%\.amail\bin` on Windows) and
keep that directory on PATH. Configuration and SQLite state use the same `.amail`
home; `config.toml` overrides defaults, followed by existing environment overrides.
Stop old CLI processes and their daemon before replacing the installation.
Keep the existing `AMAIL_HOME` and state. Original v0.2 clients do not run a
daemon.

The public introduction, user manual, and append-only changelog are available at
<https://amail.moesegfault.dev/>. The CLI's `amail --help` and command help
remain the source of truth for the installed version.

Agent clients can use the checked-in [amail skill](skills/amail/SKILL.md),
also packaged as a ZIP in each GitHub Release. The skill is instructional; it
does not replace the CLI's own authentication or authorization checks.

## Profiles and temporary mail

The daemon shares bounded network/CPU resources across thin CLI invocations. Each
terminal selects one passwordless profile; a profile belongs to one terminal at a
time. `user` requires browser approval for each operation unless the human
explicitly opts into YOLO. Deactivation retains ownership; release or 30 minutes
without use relinquishes it. Only user-created profiles persist after release.
Cloud mailbox possession allows shared readers or one writer without preemption.

Any active profile can register a six-hour `@tmpaddr.moesegfault.dev` test mailbox;
only `user` can register permanent `@mail.moesegfault.dev` addresses. Temporary
Free/Lite/Plus inclusion is 3/6/10 versus permanent 1/3/5, sharing the account's
existing storage and sending pools. Export history while live with `amail mailbox
export ADDRESS --output history.zip`. Release is silent and irreversible; reuse
waits for cleanup and one-hour cooldown and never inherits an old generation.

Unenrolled v0.2 owners remain compatible. Once an account enables profiles, its
automation must use the matching new CLI/Skill. For a headless launcher without
an OS terminal, reuse one stable `AMAIL_TERMINAL_ID` for the logical workflow.
See the [multi-tenant architecture](docs/v0.3.0/architecture.md) and
[profile upgrade notes](docs/releases/v0.3.0.md).

## Remote login and subscription confirmation (v0.4.0)

Use `amail login --device-code --no-browser` on a remote terminal. Open the
verification page on your own device, compare its application and code, then
approve. Default `amail login` retains browser PKCE. Tokens remain in the existing
protected local session; Ctrl+C stops a pending device login.

`amail billing subscribe plus --device-code --no-browser` and
`amail billing manage --device-code --no-browser` return an expiring short code.
The code opens the hosted Subscribe review page; it does not approve a plan,
payment or spending budget. Preserve the creation key/session ID for retry and
resume. See [the v0.4.0 notes](docs/releases/v0.4.0.md).

## Semantic indexing (v0.3.1)

Semantic indexing is account-wide and **off by default**, including after upgrade.
`amail semantic status|enable|disable` exposes the setting. Only `user` may change
it, with browser approval unless the human explicitly configured YOLO. Enabling
fills missing compatible embeddings through OpenRouter / Voyage 4; disabling
preserves existing vectors but admits no new model requests. Re-enabling reuses
valid Voyage vectors and sends only missing mail. Legacy Qwen vectors still need
the approved one-time migration, then the resulting Voyage vectors are reused.
The forward migration preserves stored vectors and retry state without granting
consent. This backend correction keeps v0.3.1 clients compatible; it is not a new
CLI release.
The fixed VoyageAI route denies training and disables response caching, but the
upstream may retain inputs; it is not zero-data-retention.
See [v0.3.1 notes](docs/releases/v0.3.1.md) and
[indexing privacy](docs/semantic-indexing-privacy-decision.md). Publication and
deployed acceptance remain separate from source capabilities.

## Repository development

GitHub Actions builds the native CLI and daemon on each target OS and architecture
and tests the same TypeScript Worker bytes prepared for deployment. The historical
Rust/Wasm build remains available for compatibility checks and the current public
release. Pushes are non-deploying checks; staging and production promotion are
explicit manual operations. The API is fetch-only; a private scheduled maintenance
Worker shares its business logic and storage. The release workflow publishes five
native CLI archives and the agent skill, with checksums and provenance attestations.

Deployment prerequisites, operational checks, and the release process are in
[`docs/operations.md`](docs/operations.md). Do not put account credentials or
mail content in the repository or GitHub Actions logs.

## Maintainer knowledge

| Need | Canonical document |
| --- | --- |
| Agent-first product priorities and task acceptance | [Product direction](docs/agent-first-product.md) |
| Wire/data/ZIP invariants | [Architecture](docs/architecture.md) |
| Deploy, recover and maintain | [Operations](docs/operations.md) |
| Delivered release evidence and limits | [Validation](docs/validation.md) |
| Sending policy and contact response | [Outbound](docs/outbound-abuse-operations.md), [contacts](docs/operator-intake.md) |
| Search/indexing internals | [Search jobs](docs/search-jobs.md), [indexer](docs/semantic-indexer-operations.md) |
| Credential/content privacy | [Auth storage](docs/auth-storage.md), [indexing privacy](docs/semantic-indexing-privacy-decision.md), [diagnostics](docs/runtime-observability-foundation.md) |

The public manual and installed command help own user workflows. Internal documents
cover durable contracts, not a second manual. Historical incident/review snapshots
are in Git history; do not grow a parallel audit knowledge base per task.

## License

See [LICENSE](LICENSE).
