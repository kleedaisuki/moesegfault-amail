# Legacy Rust implementation

This workspace contains the Rust CLI/daemon and Cloudflare Workers delivered as
amail v0.4.0. It is an executable behavior reference and rollback source, not a
dependency of the C# or TypeScript runtime.

Run Rust commands from this directory so rustup selects the workspace's pinned
toolchain, for example `cargo build -p amail --locked --release`. The existing
hosted artifact formats retain their original paths inside the archives even
though the source and generated trees now live here. Current-runtime candidates
are built by the independent
[Native AOT and TypeScript workflow](../.github/workflows/rewrite-candidate.yml).

Provider operations remain subject to the existing [Mail runbook](../docs/operations.md).
