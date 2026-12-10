# v0.5.0: mailbox policy and lease-only operation

This is the contract for the new native CLI and Mail API. Release and deployment
evidence belongs in [validation](../validation.md). Existing native binaries and
their legacy profile protocol are compatibility clients.

## Configuration and bypass

```toml
[policy]
default = "forbid"
max_daily_deliveries = 50

[[mailbox]]
address = "builds@mail.moesegfault.dev"
read_from = ["ci@example.org"]
send_to = ["team@example.org", "oncall@example.org"]
max_recipients = 5
max_draft_bytes = 1048576
max_daily_deliveries = 20

[[mailbox]]
address = "inbox@mail.moesegfault.dev"
default = "allow"
actions = ["delete", "retire"]
read_from = ["noise@example.org"]
send_to = ["external@example.org"]

[credentials]
backend = "file"
# Optional absolute path; without it on Linux use
# $CREDENTIALS_DIRECTORY/amail-vault-key.
# key_file = "/run/secrets/amail-vault-key"
```

A mailbox inherits the global action default or overrides it. Each list gives
exceptions to the mailbox default: under `forbid` it permits the entries; under
`allow` it excludes them. The first mailbox can read the specified sender and
send to the selected addresses. The second can ordinarily read and send, with
those specific sender and recipient exclusions and without delete or retirement.
An omitted participant list leaves that dimension unchanged; a present empty
list matches zero exceptions. Under `forbid`, a nonempty participant list
grants the corresponding scoped read or send. A scoped read grant does not
grant export, deletion, or marking by itself. Under `allow`, a whole-action
exception vetoes that action even when its participant list is present.
The original nested `policy.mailboxes` syntax remains readable.

For outgoing mail the sender is already the sending mailbox. Test every
actual To, Cc, and Bcc destination before sending. The inbound From filter
applies at Worker read and mutation boundaries, including searches resumed with
their original scope, direct ID access and archives. From is the claimed
message address, not proof of sender identity. Outgoing mail is separate
from the received-sender selector. Search and ZIP export retain their distinct
authorization actions; mark checks read permission because it returns metadata.

Numeric limits are ceilings: the account and per-mailbox size and recipient
caps both apply. The limit on draft size is measured on the submitted ZIP.
Local daily limits count unique envelope recipients per admitted logical send
on UTC days, across daemon restarts. An exact-key retry reuses its admission.
The local budget conservatively reserves before dispatch, including attempts
with an uncertain outcome. Account spending, service quotas, and cross-host
lease arbitration are independent of this local journal.

`amail --yolo …` skips local policy and approval for one invocation. It leaves
`config.toml` unchanged. The configured top-level `yolo` setting also selects
bypass. Login, ownership, cloud leases, service quotas and Billing consent
keep their contracts. Configured daily meters still record bypassed attempts so
later non-bypass invocations see the same usage. Normal lease-only commands have no
local approval dialog; explicit legacy profile mode keeps its legacy
interactive behavior unless bypass is selected. Account address discovery,
provisioning, send receipts and consent controls are not mailbox operations.

`amail config path`, `amail config check`, and `amail config show` locate,
validate and report the policy without starting a daemon or loading OAuth
credentials. The show output separates the configured YOLO value from effective
bypass. Restart the daemon to adopt changes to its trusted config file.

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
