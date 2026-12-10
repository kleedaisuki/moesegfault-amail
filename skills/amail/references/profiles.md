# Daemon, mailbox leases and temporary mail

Read this for v0.5 lease-mode operation. Check the installed version and help
before using it; see [legacy profile clients](#legacy-profile-clients) for the
compatibility path.

## Local ownership

The CLI automatically connects to the local daemon and starts it when absent.
The daemon owns authenticated network work, expensive mail processing and shared
concurrency. Configuration and SQLite state live under `~/.amail`, or
`%USERPROFILE%\.amail` on Windows; installed binaries belong in its `bin`
subdirectory. `AMAIL_HOME` explicitly selects another application home. Do not
place task mail in an unprotected shared directory.

### Mailbox policy

The owner configures exact mailbox addresses and actions in the trusted
daemon's TOML. Each `[[mailbox]]` block inherits the global action default or
sets its own:

```toml
[policy]
default = "forbid"
max_daily_deliveries = 50

[[mailbox]]
address = "builds@mail.moesegfault.dev"
actions = ["mark"]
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
```

The unconfigured default is `allow`. Under `forbid`, listed actions are enabled
and a nonempty `read_from` or `send_to` opens only its listed participants.
Under `allow`, listed actions are disabled and listed participants are
excluded. A disabled whole action in the latter mode takes precedence over
its participant list. Omitting a participant list leaves the action's
participant dimension unrestricted; an explicit empty list matches zero
exceptions. For an allowlist, this permits zero participants even if the
whole action is enabled.

`read` covers metadata, search and feedback. ZIP retrieval needs both `read`
and `export`; marking needs both `mark` and `read` because it returns metadata.
`send`, `delete` and `retire` are separate actions. The inbound `read_from`
selector applies to received-mail access, including relevant mutations; a
claimed From is an address selector, not proof of the sender's identity.
`send_to` checks the whole To/Cc/Bcc envelope. Account controls are separate.

Nonnegative caps at the policy and mailbox levels both apply.
`max_recipients` counts distinct normalized envelope addresses per draft;
`max_draft_bytes` counts bytes of the submitted ZIP. A global
`max_daily_deliveries` counts those addresses across mailboxes for the account
within this daemon's state, and a mailbox cap counts its own sends. The local
day is UTC. Reservations survive a daemon restart; retrying the same logical
send reuses its reservation. See [send recovery](send-recovery.md).

Use the read-only configuration commands before diagnosing a policy issue:

```sh
amail config path
amail config check
amail config show
```

They work without starting a daemon or loading OAuth credentials. `config show`
resolves the settings on disk; an already running daemon uses its startup
configuration. Leave edits to the owner and restart the daemon to adopt changed
settings. Older `policy.mailboxes` tables remain readable. Policy governs the
trusted daemon; other clients holding owner credentials exercise their own
authority.

`amail --yolo …` bypasses local policy and legacy local approval for one
invocation, leaving TOML unchanged. The owner's top-level `yolo` setting can
also select bypass; `config show` distinguishes configured and effective
state. Use the flag only at the human's express choice. Sign-in, ownership,
lease conflicts, remote restrictions, quotas and Billing consent still apply.
Bypassed sends still count in the local daily ledger.

## Mailbox ownership

An account mailbox allows several readers or one exclusive writer across
daemons and machines. After login, explicitly acquire the task mailbox. Use a
read lease for summaries and authorized retrieval; use a write lease for
marking, deletion, sending or retirement. A lease coordinates occupancy; it
does not grant authority to use an operation.

```sh
amail mailbox acquire test@tmpaddr.moesegfault.dev --mode read
amail mailbox release test@tmpaddr.moesegfault.dev
amail mailbox acquire test@tmpaddr.moesegfault.dev --mode write
```

Use the actual task-owned address, and the staging domain in a staging task.
Default acquisition mode is `read`. Release before switching modes or once
the task finishes. The daemon automatically renews the leases used by active
commands; idle leases expire. After a daemon restart or expiry, explicitly
acquire again before new work. Preserve an unresolved send's intent and query
its status before retrying it.

Independent agents sharing a launcher or POSIX session use distinct stable
`AMAIL_TERMINAL_ID` values. Keep each value across that workflow's invocations.
Use the launcher's workflow/session ID when available; these IDs are neither
passwords nor cloud lease tokens. A conflict means wait, choose another
authorized mailbox or ask its holder to release. Changing identities or
stopping the daemon does not give a task authority to take someone else's hold.

## Temporary test addresses

Provision an authorized test mailbox with `--tmp`. Production uses
`tmpaddr.moesegfault.dev` and staging uses `tmpaddr-staging.moesegfault.dev`.
A temporary mailbox has an absolute maximum lifetime of six hours, independent
of lease activity and subscription.

```sh
amail address add build-test --tmp
amail address list
```

Releasing a lease relinquishes occupancy. Retiring a temporary mailbox with
`address delete ADDRESS` or reaching its absolute expiry removes query access
to that mailbox generation. Retirement sends no notification and is final.
Download retained mail history **while the mailbox is live** if the task needs
a durable record:

```sh
amail mailbox export build-test@tmpaddr.moesegfault.dev --output history.zip
```

Keep the bundle private. Export requires a live mailbox and read occupancy
plus the `read` and `export` policy actions; it follows all result pages and
includes message ZIPs and a mailbox manifest. The original mailbox deadline
still applies. Expiry during export is a failure, not a partial successful
backup. A later holder of the same address sees only the new mailbox
generation. Physical object cleanup proceeds through
scheduled maintenance; the name is not reusable until cleanup, route retirement
and cooldown complete. The default cooldown is one hour. Delayed delivery to a
reused address is the task owner's risk; do not use temporary addresses for
password recovery or durable identity.

| Included concurrent addresses | Free | Lite | Plus |
| --- | ---: | ---: | ---: |
| Permanent mail domain | 1 | 3 | 5 |
| Temporary domain | 3 | 6 | 10 |

These are independent address allowances, not new resource pools. Temporary
and permanent mailboxes share the account's existing send and storage resources.
Provider capacity, spending approval and sending policy remain independent.
Temporary and permanent mail share the account's default-off semantic setting.
If the human enables it, eligible temporary mail is also indexed through
OpenRouter/Voyage 4; read [privacy](privacy.md) before requesting enablement.

## Legacy profile clients

For installed v0.4.x clients follow their version-matched help and Skill. An
owner retaining profile-mode scripts with v0.5 can configure:

```toml
[compat]
profiles = true
```

Restrictive mailbox policy requires lease mode. Legacy activation,
deactivation and release remain distinct. Deactivation leaves the
reservation available for recovery, while release returns its locks; the legacy
`user` profile requires its normal protected-operation browser approvals unless
the owner already configured YOLO. Permanent registration in legacy profile
mode requires `user`; permitted test workflows use `address add LOCAL --tmp`.
Follow the installed flow; use only the authorized terminal identity and
leave owner settings and browser approval under the owner's control. Legacy
and new holders obey the same mailbox conflict rules.
