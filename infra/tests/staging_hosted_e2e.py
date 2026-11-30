"""Run native Identity login and scoped real mail acceptance on a hosted Windows runner.

The already verified synthetic account is supplied through staging Environment
Secrets. This module never registers an account, accepts a person's credential,
or prints an authorization URL, token, address, or message. Invoke only through
the explicitly confirmed staging workflow.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[2]
TEMP = (ROOT / ".temp").resolve()
BUILT_BINARY = ROOT / "target" / "debug" / "amail.exe"
CONFIRMATION = "RUN_STAGING_E2E"
REWRITE_SEND_CONFIRMATION = "RUN_STAGING_REWRITE_OWNED_SEND"


class HostedProbeError(Exception):
    """A fixed, nonsensitive failure label safe for the hosted job log."""


def selected_binary() -> Path:
    """Use only the admitted release copy or the unchanged legacy debug location."""
    override = os.environ.get("AMAIL_STAGING_TEST_BINARY", "")
    if not override:
        return BUILT_BINARY
    expected = ROOT / ".temp/staging-cli/amail.exe"
    selected = Path(override)
    if selected.is_symlink() or selected.resolve() != expected.resolve() or expected.parent.is_symlink():
        raise HostedProbeError("hosted_cli_candidate_path_unverified")
    return expected


def safe_stage_code(error: Exception) -> str:
    """Keep only bounded harness-owned snake-case diagnostic labels.

    The native and mail probes construct typed errors from fixed source-code
    labels, not provider response text. Reject any future exception payload
    that violates that contract rather than copying it into Actions logs.
    """

    label = str(error)
    return label if re.fullmatch(r"[a-z][a-z0-9_]{2,160}", label) else "unexpected_failure"


def validate_environment() -> tuple[str, str]:
    """Require the narrow staging capability set before any browser activity."""

    if os.name != "nt":
        raise HostedProbeError("windows_runner_required")
    if os.environ.get("AMAIL_STAGING_E2E_CONFIRM") != CONFIRMATION:
        raise HostedProbeError("explicit_staging_confirmation_required")
    username = os.environ.pop("STAGING_E2E_USERNAME", "")
    password = os.environ.pop("STAGING_E2E_PASSWORD", "")
    if not re.fullmatch(r"[a-z0-9_]{3,32}", username):
        raise HostedProbeError("staging_credential_invalid")
    if not 15 <= len(password) <= 128:
        raise HostedProbeError("staging_credential_invalid")
    if not re.fullmatch(r"[a-f0-9]{32}", os.environ.get("CLOUDFLARE_ZONE_ID", "")):
        raise HostedProbeError("staging_zone_missing")
    if not re.fullmatch(r"[a-f0-9]{32}", os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")):
        raise HostedProbeError("staging_account_missing")
    if not os.environ.get("CF_EMAIL_ROUTING_TOKEN"):
        raise HostedProbeError("staging_routing_token_missing")
    if not os.environ.get("CLOUDFLARE_API_TOKEN"):
        raise HostedProbeError("staging_smtp_token_missing")
    if not selected_binary().is_file():
        raise HostedProbeError("hosted_cli_binary_missing")
    return username, password


def unique_auth_home(run_dir: Path) -> Path:
    """Select only the fresh home created by this run's successful native login."""

    homes = [path for path in run_dir.glob("amail-home-*") if path.is_dir()]
    if len(homes) != 1:
        raise HostedProbeError("authenticated_home_ambiguous")
    return homes[0]


def recoverable_run_nonce(password: str) -> str:
    """Derive a private alias suffix from the protected synthetic password.

    An operator can reconstruct the exact orphaned alias after a runner crash
    with the staging secret and run coordinates, without making a live route
    guessable from the public Actions run URL alone.
    """

    run_id = os.environ.get("GITHUB_RUN_ID", "")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    if not re.fullmatch(r"[0-9]{1,20}", run_id) or not re.fullmatch(r"[0-9]{1,3}", attempt):
        raise HostedProbeError("github_run_coordinates_missing")
    message = f"amail-staging-e2e/v1:{run_id}:{attempt}".encode("ascii")
    digest = hmac.new(password.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return digest[:16]


def retained_billing_trace(evidence: dict) -> dict:
    """Read only bounded safe spans after the browser loop, never CLI child secrets."""
    from staging_trace_witness import read_records, read_service_records, witness, async_usage_witness, hex_id, TraceWitnessError
    traces = evidence.get("trace_ids")
    started = evidence.get("started_at_ms")
    if (not isinstance(traces, list) or not 1 <= len(traces) <= 16
            or any(not isinstance(trace, str) or not re.fullmatch(r"[0-9a-f]{32}", trace) for trace in traces)
            or type(started) is not int):
        raise HostedProbeError("billing_trace_scope_invalid")
    metering = evidence.get("metering")
    meter_traces = metering.get("trace_ids") if isinstance(metering, dict) else None
    if "metering" in evidence and (not isinstance(meter_traces, list) or not meter_traces
            or any(not hex_id(trace, 32) or trace not in traces for trace in meter_traces)
            or len(set(meter_traces)) != len(meter_traces)):
        raise HostedProbeError("billing_trace_scope_invalid")
    normal = None
    async_proofs = {}
    account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "")
    service_key = os.environ.get("BILLING_SERVICE_KEY", "")
    if not account or not token or not service_key:
        raise HostedProbeError("billing_trace_credentials_missing")
    deadline = time.monotonic() + 90
    last_stage = "no_read_attempt"
    while time.monotonic() < deadline:
        end = int(time.time() * 1000)
        if not 0 < end - started <= 900_000:
            raise HostedProbeError("billing_trace_window_invalid")
        for trace in traces:
            if time.monotonic() >= deadline:
                break
            stage = "mail_sink_read"
            try:
                records = read_records(account, token, "amail-trace-sink-staging", trace, started, end)
                stage = "billing_read"
                records += read_service_records("billing", service_key, trace)
                stage = "subscribe_read"
                records += read_service_records("subscribe", service_key, trace)
                stage = "chain_validation"
                proof = witness(records, trace, require_cli=True, require_authorization=True)
                if normal is None:
                    normal = proof
                if meter_traces and trace in meter_traces and trace not in async_proofs:
                    stage = "async_chain_validation"

                    def read_scheduled(linked_trace: str, linked_span: str) -> list[dict]:
                        """Follow one validated link without extending the overall read deadline."""
                        if time.monotonic() >= deadline:
                            raise TraceWitnessError("retained_trace_chain_incomplete")
                        return read_records(account, token, "amail-trace-sink-staging", linked_trace,
                                            started, end, exact_span_id=linked_span)

                    async_proofs[trace] = async_usage_witness(records, trace, read_scheduled)
                if not meter_traces:
                    return proof
                if normal is not None and len(async_proofs) == len(meter_traces):
                    return dict(normal, metering_async_traces=[async_proofs[key] for key in meter_traces])
            except TraceWitnessError as error:
                # Persisted read visibility can lag; bounded reads never replay an action.
                # Only fixed stage/allowlisted failure labels survive the retry boundary.
                last_stage = f"{stage}_{error.safe_label}"
                continue
        if time.monotonic() < deadline:
            time.sleep(3)
    raise HostedProbeError(f"billing_retained_trace_unverified_{last_stage}")


def cleanup_run(run_dir: Path, binary: Path, *, release_user: bool) -> HostedProbeError | None:
    """Release this terminal's user reservation before discarding its private home.

    The CLI rechecks local ownership and sends only its stored cloud capability;
    cleanup never activates, preempts or releases another terminal's profile.
    """
    import staging_mail_e2e

    if (run_dir.is_symlink() or run_dir.resolve() != run_dir or TEMP not in run_dir.parents
            or not run_dir.name.startswith("staging-hosted-e2e-")):
        return HostedProbeError("run_cleanup_path_invalid")
    failure: HostedProbeError | None = None
    for home in run_dir.glob("amail-home-*"):
        if not home.is_dir() or home.is_symlink() or not binary.is_file():
            continue
        environment = staging_mail_e2e.cli_env(home)
        if release_user and (home / "auth.sqlite3").is_file() and (home / "profiles.sqlite3").is_file():
            try:
                released = subprocess.run([str(binary), "profile", "release", "user"],
                                          env=environment, capture_output=True,
                                          timeout=90, check=False)
                if released.returncode:
                    failure = HostedProbeError("user_profile_cleanup_failed")
            except (OSError, subprocess.TimeoutExpired):
                failure = HostedProbeError("user_profile_cleanup_failed")
        try:
            stopped = subprocess.run([str(binary), "daemon", "stop"], env=environment,
                                     capture_output=True, timeout=20, check=False)
            if stopped.returncode and failure is None:
                failure = HostedProbeError("daemon_cleanup_failed")
        except (OSError, subprocess.TimeoutExpired):
            if failure is None:
                failure = HostedProbeError("daemon_cleanup_failed")
    try:
        shutil.rmtree(run_dir)
    except OSError:
        if failure is None:
            failure = HostedProbeError("run_cleanup_failed")
    return failure


def acceptance_failure(primary: Exception | None, cleanup: HostedProbeError | None) -> Exception | None:
    """Keep the primary failure visible even when private teardown also fails."""
    if primary is not None and cleanup is not None:
        label = safe_stage_code(primary) if isinstance(primary, HostedProbeError) else "unexpected_failure"
        return HostedProbeError(f"{label}_cleanup_{safe_stage_code(cleanup)}")
    return primary if primary is not None else cleanup


def execute() -> None:
    """Exercise native staging login and the two-message mail journey."""

    username, password = validate_environment()
    source = selected_binary()
    inbound_digest = os.environ.get("AMAIL_REWRITE_INBOUND_SHA256", "")
    daemon_digest = os.environ.get("AMAIL_REWRITE_DAEMON_SHA256", "")
    outbound_digest = os.environ.get("AMAIL_REWRITE_OUTBOUND_SHA256", "")
    legacy_mime = os.environ.get("AMAIL_REWRITE_LEGACY_MIME_CASE") == "1"
    legacy_regex = os.environ.get("AMAIL_REWRITE_LEGACY_REGEX_CASE") == "1"
    send_confirmation = os.environ.get("AMAIL_STAGING_CANARY_CONFIRM", "")
    rewrite_digest = inbound_digest or outbound_digest
    daemon = source.with_name("amaild.exe") if daemon_digest else None
    if daemon is not None:
        if (not inbound_digest or outbound_digest or not re.fullmatch(r"[a-f0-9]{64}", daemon_digest)
                or not daemon.is_file() or daemon.is_symlink()):
            raise HostedProbeError("rewrite_companion_scope_invalid")
        with daemon.open("rb") as stream:
            if not hmac.compare_digest(hashlib.file_digest(stream, "sha256").hexdigest(), daemon_digest):
                raise HostedProbeError("rewrite_companion_digest_mismatch")
    if legacy_mime and not inbound_digest:
        raise HostedProbeError("rewrite_legacy_mime_requires_inbound")
    if legacy_regex and not legacy_mime:
        raise HostedProbeError("rewrite_legacy_regex_requires_mime")
    if outbound_digest and (
        inbound_digest or send_confirmation != REWRITE_SEND_CONFIRMATION
        or os.environ.get("GITHUB_REF") != "refs/heads/codex/runtime-rewrite"
        or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"
    ):
        raise HostedProbeError("rewrite_outbound_scope_invalid")
    if rewrite_digest:
        if (not re.fullmatch(r"[a-f0-9]{64}", rewrite_digest)
                or not re.fullmatch(r"[0-9]+", os.environ.get("GITHUB_RUN_ID", ""))
                or os.environ.get("GITHUB_REF") not in {"refs/heads/codex/runtime-rewrite", "refs/heads/main"}
                or bool(inbound_digest and send_confirmation)
                or any(os.environ.get(name) for name in (
                    "AMAIL_STAGING_BILLING_CONFIRM", "AMAIL_STAGING_SEMANTIC_CONFIRM",
                ))):
            raise HostedProbeError("rewrite_candidate_scope_invalid")
        with source.open("rb") as stream:
            if not hmac.compare_digest(hashlib.file_digest(stream, "sha256").hexdigest(), rewrite_digest):
                raise HostedProbeError("rewrite_binary_digest_mismatch")
    managed_local = None
    if outbound_digest:
        from staging_semantic_e2e import managed_baseline_local
        managed_local = managed_baseline_local(username, password)
    nonce = recoverable_run_nonce(password)
    if TEMP != ROOT / ".temp":
        raise HostedProbeError("repo_temp_redirected")
    TEMP.mkdir(exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="staging-hosted-e2e-", dir=TEMP)).resolve()
    if TEMP not in run_dir.parents:
        raise HostedProbeError("run_path_outside_repo_temp")
    binary = run_dir / "amail.exe"
    primary: Exception | None = None
    cleanup: HostedProbeError | None = None
    try:
        from staging_identity_cdp import ProbeError, native_login, store_credential
        import staging_mail_e2e

        shutil.copy2(source, binary)
        if daemon is not None:
            shutil.copy2(daemon, binary.with_name(daemon.name))
        try:
            store_credential(run_dir, username, password)
            native_login(run_dir, binary)
        except ProbeError as error:
            raise HostedProbeError(f"identity_{safe_stage_code(error)}") from None
        home = unique_auth_home(run_dir)
        del username, password

        if os.environ.get("AMAIL_STAGING_BILLING_CONFIRM"):
            import staging_billing_e2e
            try:
                billing_evidence = staging_billing_e2e.execute(binary, home, run_dir)
            except (staging_billing_e2e.BillingProbeError, ProbeError) as error:
                raise HostedProbeError(f"billing_{safe_stage_code(error)}") from None
            # Preserve completed browser evidence even if a later retained read is unavailable.
            evidence_path = TEMP / "staging-billing-evidence.json"
            evidence_path.write_text(json.dumps(billing_evidence, sort_keys=True), encoding="utf-8")
            if os.environ.get("AMAIL_STAGING_BILLING_TRACE") == "true":
                billing_evidence["retained_trace"] = retained_billing_trace(billing_evidence)
                evidence_path.write_text(json.dumps(billing_evidence, sort_keys=True), encoding="utf-8")
            # Only safe phase/trace metadata persists; the private profile is removed below.

        # The SMTP harness receives this bearer capability, but its CLI child
        # processes use a strict environment allowlist and never inherit it.
        os.environ["AMAIL_TEST_SMTP_TOKEN"] = os.environ["CLOUDFLARE_API_TOKEN"]
        os.environ["AMAIL_TEST_RUN_NONCE"] = nonce
        argv = sys.argv
        try:
            if not outbound_digest:
                sys.argv = [
                    "staging_mail_e2e.py", "--confirm-staging",
                    "--home", str(home), "--amail", str(binary),
                ]
                try:
                    outcome = staging_mail_e2e.main(temporary=bool(inbound_digest), legacy_mime=legacy_mime,
                                                    legacy_regex=legacy_regex)
                except staging_mail_e2e.ProbeFailure as error:
                    raise HostedProbeError(f"mail_{safe_stage_code(error)}") from None
                if outcome != 0:
                    raise HostedProbeError("inbound_acceptance_failed")
            if os.environ.get("GITHUB_REF") in {"refs/heads/codex/v0.3.0-multitenant",
                    "refs/heads/codex/v0.3.1-semantic-consent"}:
                import staging_v030_profiles
                try:
                    profile_evidence = staging_v030_profiles.execute(binary, home, run_dir, nonce)
                except staging_mail_e2e.ProbeFailure as error:
                    raise HostedProbeError(f"profiles_{safe_stage_code(error)}") from None
                if (not isinstance(profile_evidence, dict)
                        or profile_evidence.get("schema") != "amail-staging-profiles/v1"
                        or len(profile_evidence) > 32
                        or any(not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", key)
                               or (key != "schema" and type(value) not in (bool, int))
                               for key, value in profile_evidence.items())):
                    raise HostedProbeError("profiles_evidence_shape_invalid")
                (TEMP / "staging-v030-evidence.json").write_text(
                    json.dumps(profile_evidence, sort_keys=True), encoding="utf-8")
            if send_confirmation:
                expected = REWRITE_SEND_CONFIRMATION if outbound_digest else "RUN_STAGING_OWNED_SEND_V020"
                if send_confirmation != expected:
                    raise HostedProbeError("owned_send_confirmation_invalid")
                import staging_owned_send
                try:
                    staging_owned_send.execute(binary, home, run_dir, nonce, managed_local=managed_local)
                except staging_mail_e2e.ProbeFailure as error:
                    raise HostedProbeError(f"mail_{safe_stage_code(error)}") from None
        finally:
            sys.argv = argv
            os.environ.pop("AMAIL_TEST_SMTP_TOKEN", None)
            os.environ.pop("AMAIL_TEST_RUN_NONCE", None)
    except Exception as error:
        primary = error
    finally:
        try:
            cleanup = cleanup_run(run_dir, binary, release_user=bool(rewrite_digest) or (
                os.environ.get("GITHUB_REF") in {"refs/heads/codex/v0.3.0-multitenant",
                    "refs/heads/codex/v0.3.1-semantic-consent"}))
        except Exception:
            cleanup = HostedProbeError("run_cleanup_failed")
    failure = acceptance_failure(primary, cleanup)
    if failure is not None:
        raise failure
    if rewrite_digest:
        evidence = TEMP / "ci/rewrite/staging-journey/acceptance.json"
        evidence.parent.mkdir(parents=True, exist_ok=True)
        receipt = {
            "schema": "amail-rewrite-staging-outbound/v1" if outbound_digest else "amail-rewrite-staging-inbound/v1",
            "run_id": os.environ["GITHUB_RUN_ID"],
            "binary_sha256": rewrite_digest,
            "mailbox_kind": "managed_permanent" if outbound_digest else "tmpaddr",
            "outcome": ("native_pkce_one_provider_acceptance_idempotent_replay_feedback_self_delivery_and_cleanup_verified"
                        if outbound_digest else "native_pkce_smtp_zip_search_delete_and_cleanup_verified"),
        }
        if legacy_mime:
            receipt["mime_fixture"] = "archived_rust_header_values"
        if legacy_regex:
            receipt["regex_fixture"] = "archived_rust_counted_and_scalar_search"
        if daemon is not None:
            with daemon.open("rb") as stream:
                if not hmac.compare_digest(hashlib.file_digest(stream, "sha256").hexdigest(), daemon_digest):
                    raise HostedProbeError("rewrite_companion_changed")
            receipt["daemon_sha256"] = daemon_digest
        evidence.write_text(json.dumps(receipt, sort_keys=True) + "\n", encoding="utf-8")


def main() -> int:
    """Report only static phase markers; never render a third-party exception."""

    try:
        execute()
    except HostedProbeError as error:
        print(f"staging_hosted_e2e_failed:{error}", file=sys.stderr)
        return 1
    except Exception:
        print("staging_hosted_e2e_failed:unexpected_failure", file=sys.stderr)
        return 1
    print("staging_hosted_native_login_and_outbound_mail_verified" if os.environ.get("AMAIL_REWRITE_OUTBOUND_SHA256")
          else "staging_hosted_native_login_and_inbound_mail_verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
