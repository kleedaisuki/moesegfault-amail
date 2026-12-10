# v0.5.0: mailbox policy and lease-only operation

This is the contract for the new native CLI and Mail API. Release and deployment
evidence belongs in [validation](../validation.md). Existing native binaries and
their legacy profile protocol are compatibility clients.

## User-facing configuration

```toml
[policy]
default = "forbid"

[policy.mailboxes."builds@mail.moesegfault.dev"]
allow = ["read", "send", "mark"]
forbid = ["delete", "export", "retire"]

[credentials]
backend = "file"
# Optional absolute path; without it on Linux use
# $CREDENTIALS_DIRECTORY/amail-vault-key.
# key_file = "/run/secrets/amail-vault-key"
```

Policy keys are exact, canonical mailbox addresses. A rule for an action takes
precedence over the fallback; an explicit forbid on the same mailbox and action
wins over allow. Default allow preserves installation behavior when no policy
is configured. Allowlist deployments choose default forbid and grant individual
actions. This is whole-mailbox authorization; locking a mailbox in read mode
does not bypass policy and a write lease does not grant every write action.

Read covers message metadata, search, and mail feedback; retrieving a ZIP
requires read plus export. The mark command returns message metadata and
requires both mark and read. Delete, send, and retirement each use their
respective action. Account-level address discovery and provisioning, send
receipts, billing, and semantic-indexing consent are separate control surfaces.
TOML selects behavior for the trusted daemon; Mail still checks the account,
actual leases, ownership, and service policy. For local policy to have force,
the service controller owns its config, process, and credentials. An agent
provisioned with the owner's bearer credential can exercise that credential
through other clients. Changing TOML takes effect on daemon restart.

The platform credential store remains the default. File mode consumes a
persistent 32-byte deployment-supplied key, delivered through a mounted secret
or [systemd credentials](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#Credentials).
The same key must be supplied on each daemon restart. The credential vault
encrypts the session in the existing SQLite format. Existing keyring-backed
environments can continue using their original credentials; use a separate
state directory for a fresh headless deployment. An encrypted vault already
bound to another key requires the original key or an explicit credential
migration, rather than overwriting unreadable state.

## Mail access and compatibility

The normal workflow is login, `amail mailbox acquire ADDRESS --mode read|write`,
mail commands, and optional `amail mailbox release ADDRESS`. An active command
renews only the live leases it uses; idle holds expire. The daemon keeps a
private execution-holder identity for each launcher session, not a
user-selected profile. Independent agents that share a launcher supply
different stable `AMAIL_TERMINAL_ID` values. They use the same cloud arbiter
and each owns a separate hold. On restart or expiry the caller explicitly
acquires a hold before new work. Existing profile-mode scripts may use
`[compat] profiles = true` explicitly. A restricted mailbox policy requires the
lease-only path.

`POST /v1/lease-sessions` opens an authenticated execution session for an opaque
holder ID. Subsequent requests carry the new lease-session header. The
existing acquire, renew and release endpoints use the same mailbox generation
and exact lease token contracts. The shared D1 tables admit readers together
or an exclusive writer across both old and new clients. Each new hold has
its own deadline. A new request identifies the precise subset of lease tokens
that survived the daemon's action policy; the API rechecks those tokens at
resource boundaries. This permits policy-filtered searches and UUID-targeted
operations without relying on clients to filter returned mail.

Lease release, expiry, or a new mailbox generation seals predecessor
operations out of subsequent writes. Send intents and their recovery keys are
account-operation state, rather than properties of a transient hold.
External provider outcomes remain subject to the existing durable
[send-recovery contract](../agent-first-product.md#recovery-and-event-invariants).

Mailbox coordination and authorization are independent. If recurring work
is defined as once per inbound message, record completion by workflow and
message ID: a later legitimate holder of the same write lease still needs to
check that work record. Production coordination uses the same principle as
[Chubby's reader/writer leases and resource-side checks](https://www.usenix.org/legacy/event/osdi06/tech/full_papers/burrows/burrows_html/),
using [D1 transactions](https://developers.cloudflare.com/d1/worker-api/d1-database/#batch)
where several statements have to commit together.
