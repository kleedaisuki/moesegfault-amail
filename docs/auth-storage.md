# Native CLI OAuth credential storage

## v0.3.0 daemon ownership

The client now dispatches operations to the authenticated local daemon. The daemon
uses the existing encrypted token store and refresh journal; IPC never returns
OAuth credentials to a profile or serializes them into configuration. The default
state location is `~/.amail` (`%USERPROFILE%\\.amail` on Windows), with the existing
`AMAIL_HOME` override retained. The legacy default-home migration uses a consistent
SQLite snapshot and refuses conflicting destination state rather than replacing
credentials or unresolved send history. Close older CLI processes before migrating.

Profiles are passwordless workflow isolation within a trusted OS account, not an
OS security sandbox. The daemon requires one explicit browser decision per `user`
operation unless `config.toml` explicitly sets `yolo = true`, except device login
and Billing navigation/status: those use their hosted human confirmation rather
than requiring an inaccessible loopback page. Device login also permits initial
local `user` profile activation; it cannot execute another operation. Billing
navigation never authorizes spending. Cloud profile sessions and mailbox
lease tokens are separate capabilities, stored in the private profile database,
not in telemetry. See [the multi-tenant contract](v0.3.0/architecture.md) for
terminal exclusivity, expiry, enrollment and compatibility boundaries.

The local operation-approval form uses `Referrer-Policy: same-origin`, not
`no-referrer`: browsers send `Origin: null` on native form POSTs under
`no-referrer`, conflicting with the exact loopback-origin check ([Fetch
Standard](https://fetch.spec.whatwg.org/#append-a-request-origin-header)). This
caused normal Approve/Deny clicks to receive `Invalid authorization request.`
in v0.3.2. Cross-origin referrers remain suppressed; null/cross-origin requests,
wrong Host/path and wrong action nonces remain rejected. The correction ships in
the v0.3.3 CLI/daemon binary; changing Identity or the website cannot fix an old
installed binary. HTTP tests with a hand-written Origin do not establish
real-browser form compatibility. The same-run Windows executable passed actual
Chromium form Approve/Deny and origin-rejection acceptance before publication;
see [validation](validation.md) for its source, artifact and installation identity.

Diagnosis on 2026-10-28 used the installed Windows v0.3.2 binary with an isolated
repository `.temp` home, telemetry off and synthetic `.example.test` service
origins. Its live approval listener returned GET 200 with `no-referrer`, POST
400 for `Origin: null`, then POST 200/Denied for the exact loopback Origin; the
CLI reported `the amail operation was denied`. No operation was approved or
cloud account accessed. The seven approval Rust tests subsequently passed on all
five release platforms, without repeating unrelated native or mail suites.

`amail` is a native public OIDC client. A full access/refresh/ID-token set may exceed the Windows Credential Manager 2,560 UTF-16-character password attribute limit. The OS keyring therefore stores only `amail:v2:<base64url 32-byte random key>` (52 ASCII characters). It never stores a serialized token set in new sessions.

The complete token set is encrypted with ChaCha20-Poly1305 and stored in `AMAIL_HOME/auth.sqlite3`. A fresh 96-bit nonce is generated for every write. AEAD associated data binds the ciphertext to the exact configured issuer and OAuth client ID. The SQLite table stores nonce, ciphertext, and a session key; it stores no plaintext token or mail content. The operating system protects the small random key. On Unix, the database mode is set to `0600`, and the application directory is `0700`. The database is deliberately separate from `telemetry.sqlite3` so diagnostics cannot accidentally include credentials.

An OS file lock serializes login, refresh and logout. The encrypted token tuple
holds the pending refresh attempt and its original token endpoint. The daemon
saves that tuple before sending the refresh request and atomically replaces it
with the successor tuple on success. A restarted daemon can repeat the recorded
attempt when the same endpoint advertises recovery. A transport, server, or
response error preserves the tuple; an authoritative `invalid_grant` ends the
local session. When an older issuer cannot recover an ambiguous attempt, amail
keeps the existing credentials and asks for a fresh login rather than sending
the potentially consumed predecessor again.

A failed owner-token refresh leaves a compatibility profile selected. Cloud
profile responses that explicitly invalidate that selection still deactivate
it. `amail auth status` reads the saved owner session without cloud preflight.

The legacy marker in `telemetry.sqlite3` contains only the session key and a
state value. An older client sees a nonzero marker and fences refresh. The
current client distinguishes a legacy ambiguous marker from its own marker:
with a modern marker, the encrypted tuple determines whether a refresh is
pending or already committed. A crash between saving the successor and clearing
the marker therefore preserves the new session.

When upgrading legacy JSON in the OS keyring, amail writes the encrypted tuple
before replacing the keyring payload with the bounded v2 key. A crash before
the replacement leaves the legacy entry readable. A refresh request starts
only after this transition completes. Logout still attempts to remove both
the platform key and ciphertext in keyring mode.

The browser loopback callback is acknowledged **only after** token exchange, ID-token validation, encrypted persistence, and refresh-marker reset. A failure receives a generic static page with no token, code, state, or detailed exception. The CLI remains the diagnostic channel. Response headers prohibit caching, framing, and outgoing referrers, and a restrictive CSP blocks all network resources. This corrects the earlier false-success page that could appear before Windows rejected an oversized keyring value.

Device login uses the same persistence boundary without a callback. Pending codes
remain in request-local memory; polling stops when the initiating CLI disconnects,
and the daemon checks that connection again before saving the validated tokens.
Cancelling a pending login does not silently complete a session in the background.
The Identity/Mail HTTP clients accept an explicitly configured `SSL_CERT_FILE` PEM
CA bundle in addition to built-in roots, retaining ordinary certificate/hostname
verification. This supports enterprise trust stores and isolated HTTPS integration
fixtures without an insecure-TLS bypass. Restart the daemon after changing its
process-level CA configuration.

Focused tests exercise a token set larger than the Windows limit, bounded keyring payload, encryption/decryption, wrong-key, wrong-issuer, tampered-ciphertext rejection, and fragmented/oversized loopback request lines. Cross-platform compilation and tests run in GitHub Actions; live login must be re-exercised with a CI-built Windows binary after deployment.

The [native HTTPS journey](../scripts/device_journey.mjs) exercises owner refresh
through the actual CLI and daemon: an ordinary command using a still-valid access
token, transport and response failures, committed rotation with a lost response,
restart and recovery of the original attempt, and explicit grant rejection. It
also exercises compatibility profiles and an issuer without refresh recovery.

## Completion-page audit (2026-10-01)

The previously plain `Login complete. You may close this tab.` result is already replaced by the bundled `legacy/crates/amail/src/oauth_success.html` and `oauth_failure.html`. Revision `9cb410a` aligned both pages with MoeSegfault Style's gold/coral background, Identity co-branding, status-specific color, responsive layout, light/dark preference, and forced-colors support. They are static and self-contained: no JavaScript, external fonts/resources, account names, provider error text, or reflected callback parameters. Existing desktop/mobile visual evidence is retained under `.temp/oauth-{success,failure}-{desktop,mobile}.png`; the success desktop image was reinspected during this audit. No duplicate redesign or login attempt was needed.

The rendering boundary is intentional. Identity owns human authentication, the registered-client authorization mechanism, and the Login interface. The native relying party owns the final browser result because only it can establish whether code exchange, token validation, and protected local persistence succeeded. Identity must not claim that an application's local session was saved. A visually unified result does not require moving the loopback page to a provider-hosted endpoint, transmitting tokens to a frontend, or changing registered redirects. This follows the external-browser/native-callback division in [RFC 8252](https://www.rfc-editor.org/rfc/rfc8252.html); the persistence-before-success rule is an application invariant rather than an additional OAuth protocol requirement.

Evidence must distinguish the stages: [source CI 36753287152](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/36753287152), source `b74130f`, passed the Ubuntu/macOS/Windows CLI matrix with these bundled pages. The [staging deployed end-to-end run 36719116852](https://github.com/kleedaisuki/moesegfault-amail/actions/runs/36719116852) separately established a native login plus authenticated Mail workflow; it is not a screenshot assertion. Identity's password-resume origin defect and successful staging correction are recorded in its [incident report](https://github.com/kleedaisuki/moesegfault-indentity/blob/codex/performance-latency-20261001/docs/incidents/2026-09-29-password-oauth-resume-origin.md). Its [subsequent staging-only release 36752376608](https://github.com/kleedaisuki/moesegfault-indentity/actions/runs/36752376608) passed; that is not evidence that the origin correction was promoted to production. There is no published amail `v0.1.0` binary yet, and no new production browser login or current-device binary update was performed by this audit. A user running an old binary can still see its old embedded page; changing Identity alone cannot update it.
