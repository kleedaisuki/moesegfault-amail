# TypeScript Worker deployment inputs

Each configuration names an existing Worker role and its unchanged staging and
production bindings. Versioned SQL in this directory is the TypeScript
backend's migration history, initialized byte-for-byte from the legacy
workspace. The shipping runtime does not load the legacy implementation.

The [candidate workflow](../../.github/workflows/rewrite-candidate.yml) renders
portable configs beside the bundled modules and records the bundle, config and
migration bytes in one manifest. Workerd tests use those packaged bytes.
Wrangler's dry run then verifies that it will use the already-tested module
instead of rebuilding it. The resulting workflow artifact is a candidate, not
authority to install it. A staging deployment must account for actual serving
versions and preserve routing, scheduling and single Queue ownership.
