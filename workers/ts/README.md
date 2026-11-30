# TypeScript mail Workers

This package builds the seven runtime modules in
[the deployment plan](../deployment/README.md). The bundles contain no Rust
or Wasm runtime and do not load the legacy migration or source tree. The
API's HTTP protocol version is `2`; its health service version remains
`0.3.1` for compatibility with the current Worker. This is distinct from the
CLI's release version.

```sh
pnpm install --frozen-lockfile
pnpm run typecheck
pnpm run build
pnpm test
```

The [candidate workflow](../../.github/workflows/rewrite-candidate.yml) applies
the existing workerd journeys to the same seven bundled ESM modules that it
packages for deployment. The standalone scripts above do not use provider
credentials, enable Cron, or write to deployed stores.

- **Event boundary.** API exposes only fetch; maintenance exposes only
  scheduled; ingress and the test inbox are email-only; mail events and trace
  sink are Queue-only. The role monitor handles its reserved Email/Cron role.
  Keep role ownership in the entrypoint and realm configuration, not in a
  request switch or public stub.
- **Write authority.** The SQL migrations in `workers/deployment` own the
  persistent format. Foreground authorization carries a principal and profile
  lease; scheduled SQL carries a phase grant. States such as an unknown
  submission or an accepted but unpublished archive survive retries and
  rollbacks. Do not dual-submit effects for differential tests.
- **Native bindings.** Use strict Workers TypeScript and browser-target bundles.
  Do not assume Node compatibility or add a second network hop to read an R2
  object. The technical baseline is the deployment compatibility date. Older
  inherited workerd fixtures use the newest date supported by their pinned
  binary; that does not prove deployed-date behavior.
- **JSON readers.** The legacy Workers struct decoder projected ordinary
  request objects onto declared fields. Preserve that behavior for existing
  routes, including native JSON parsing's last-wins duplicate fields and ignored
  unknown fields. Explicit byte readers such as attempt telemetry and Billing
  session creation have their own closed schemas.
- **OIDC audience.** The port interprets the documented audience contract
  literally: issuer-signed claims whose audience is neither a string nor a
  string array are rejected. An older JWT library could ignore an unparseable
  audience claim. Valid client audiences and normal shipped tokens are
  unchanged.
