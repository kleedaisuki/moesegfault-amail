# Session, bootstrap and address lifecycle

Read only for first use, authentication or an address operation. Check the
installed version and help for supported commands. For daemon configuration,
occupancy and test addresses, first read [mailbox leases and temporary
mail](profiles.md).

## First authorized task

If installation is needed, select a complete actually published release for the
current OS. Verify CLI and matching Agent Skill using that release's SHA256SUMS;
never substitute a candidate merely because stable assets are missing. Once
installed, check `amail --version` and read the [privacy disclosure](privacy.md)
before first mailbox use if the user has not already understood it.

```sh
amail login
amail auth status
amail address list
```

The agent starts login; the human completes Identity browser sign-in/consent.
Never request a password, token, browser session or copied authorization code.
Reuse an appropriate active owned address rather than automatically creating one.
The production Identity issuer and staging issuer are different realms; a rejected
mail request does not justify switching realms or bypassing validation.

Access-token expiry normally renews in the background on the next command. On
clients that report structured `identity_refresh_*` failures, follow the
recovery action: `retry_later` means retry the read or resume an interrupted write
using its existing operation identity after Identity recovers; `login` means
recovery needs fresh authorization. Keep the Identity correlation ID, HTTP
status, and machine error for diagnosis. Logout is a separate user action.

`amail auth logout` removes the local credential when the platform permits it and
attempts refresh-token revocation. It does not promise logout from the browser's
Identity single sign-on session. Default login uses an ephemeral `127.0.0.1` callback and
checks the configured issuer; do not weaken that check to resolve an error.

### Login from a remote terminal

When the installed CLI's help includes device login, run:

```sh
amail login --device-code --no-browser
```

`amail auth login --device-code` is equivalent; omit `--no-browser` to also launch
the available system browser. The initiating CLI displays a verification address
and human code and waits. The human uses their browser, checks the application
name and code against this exact terminal, and explicitly approves or denies.
The agent may hand off this requested login's address/code but never operate the
consent page or approve someone else's code. Keep codes and complete verification
links out of telemetry and public logs. Do not request the private device secret.

The code expires on the issuer's deadline. Denial or expiry ends this attempt;
start a fresh attempt only when the human wants to continue. Browser approval is
not yet successful local login: wait for the CLI to confirm validated, protected
credential persistence, then check `amail auth status`. Refresh and logout remain
the same as callback login. A provider/client that has not enabled device grants
needs its normal registration update, not relaxed validation or a different realm.
`--no-browser` alone still uses the callback flow.

On headless Linux with v0.5, the owner can provision a persistent 32-byte vault
key using `[credentials]` with `backend = "file"`. An absolute `key_file`
points to the deployment-managed secret; when omitted, the daemon reads
`$CREDENTIALS_DIRECTORY/amail-vault-key`. Keep the same key across restarts.
The installed client stores encrypted session data as before. If the device
flow completes but local persistence fails, resolve the daemon credential
backend before retrying login. Keep credentials, key bytes and vault recovery
under the service owner's control.

## Own address operations

Lease mode allows an authenticated owner to register permanent or temporary
addresses without profile activation. Registration is account-level; acquire a
lease before processing the resulting mailbox. Retirement requires a write
lease and the `retire` policy action:

```sh
amail address add alice
amail mailbox acquire alice@mail.moesegfault.dev --mode write
amail address delete alice@mail.moesegfault.dev
```

Use the retirement example only when the user explicitly authorizes retiring
that address. For `--tmp`, see [temporary lifecycle](profiles.md). Existing
profile installations follow the [legacy flow](profiles.md#legacy-profile-clients).

Choose a user-authorized available local part. Permanent user addresses belong under
`mail.moesegfault.dev`, not the apex `moesegfault.dev`; `mail@moesegfault.dev` is a
site sender, not a user mailbox. Service names are reserved. An account has at
most ten pending/active/non-retired address slots, subject to its plan, approved
overage budget and retained pre-upgrade address allowance. All existing users move
to Free while retaining every registered address; do not retire an address merely
to fit Free. Existing excess addresses are grandfathered, not newly billable slots.
Read [billing](billing.md) for effective allowance. The service reserves two of
the provider's 200 literal routes for operational intake, leaving a bounded
198-user-alias design. Capacity estimates do not prove provider availability.

After timeout, `503` or `routing_unavailable`, creation is ambiguous: inspect
the **same owned alias** with `address list`, not a new local part. `active` needs
no retry; `pending` may be retried with the same name only after reconciliation
establishes no active provider route and service health. If state remains unclear,
escalate safe error code/status/request ID for authorized exact-alias inspection.
The ordinary agent should not operate provider control planes directly.

`deleting` can persist during routing reconciliation. Do not race another add
against retirement or assume CLI absence proves provider-route removal. A retired
name remains reserved to prevent old mail reaching a future owner.
`capacity_exhausted` means stop, not try another alias to evade the cap.

The permanent retirement rule does not describe temporary mail: expired or released
temporary addresses disappear from queries and can be reassigned after cleanup,
route retirement and cooldown, without exposing the predecessor's data.
