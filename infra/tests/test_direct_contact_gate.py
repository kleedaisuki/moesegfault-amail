"""Hosted synthetic tests of direct-only contact SQL and provider admission.

No test contacts Cloudflare, reads secrets, accesses a mailbox, or sends email.
Run this suite on the existing hosted infra test lane, not a local deployment.
"""

from __future__ import annotations

import copy
import io
import json
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "infra/operator"))
import direct_contact_health as health
import direct_contact_policy as adoption
import attest_gate
import send_control
import check_send_hold
import direct_contact_invalidate as invalidation

CONTRACT = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
DESTINATION = "synthetic@example.invalid"
NOW = 1_800_000_000


def policy() -> dict:
    """Build public synthetic identifiers, never the confidential destination."""
    row = {"id": 1, "version": 1, "contract_id": CONTRACT, "destination_id": "destination", "observed_at": NOW}
    row.update({column: f"rule_{index}" for index, column in enumerate(health.PIN_COLUMNS)})
    return row


def database() -> sqlite3.Connection:
    """Apply real migration SQL with a deterministic database clock."""
    db = sqlite3.connect(":memory:")
    db.create_function("unixepoch", 0, lambda: NOW)
    for migration in ("0001_initial.sql", "0002_reservation_lease.sql", "0006_outbound_abuse.sql", "0009_direct_role_contact.sql"):
        db.executescript((ROOT / "legacy/crates/mail-worker/migrations" / migration).read_text(encoding="utf-8"))
    return db


def adopt(db: sqlite3.Connection, contract: str = CONTRACT, expected: str | None = None) -> int:
    """Use the actual operator adoption SQL to install synthetic pins."""
    row = policy()
    current = db.execute("SELECT contract_id FROM role_contact_policy WHERE id=1").fetchone()
    expected = expected if expected is not None else current[0] if current else "NONE"
    return db.execute(adoption.ADOPT_SQL, [contract, row["destination_id"], *(row[key] for key in health.PIN_COLUMNS), "operator", "CASE_1", expected]).rowcount


def ready(db: sqlite3.Connection) -> None:
    """Explicitly simulate accepted coverage and a current machine check."""
    adopt(db)
    db.execute(health.WRITE_SQL, [CONTRACT, "healthy", NOW, "1:1:direct-v1"])
    db.execute("UPDATE send_release_gates SET feedback_verified=1,abuse_contact_verified=1,abuse_contact_contract_id=?,delivery_canary_verified=1,preview_reviewed=1 WHERE id=1", [CONTRACT])
    sql, params = send_control.statement("global", "allowed", "", "", "launch_verified", "operator", "CASE_1")
    assert db.execute(sql, params).rowcount == 1


def admit(db: sqlite3.Connection, key: str) -> None:
    """Exercise actual send-request trigger admission, not just the SQL view."""
    db.execute("INSERT INTO send_requests(owner_iss,owner_sub,idem_key,payload_hash,state,created_at) VALUES('issuer','owner',?,'hash','preparing',1)", [key])


class DirectContactSqlTest(unittest.TestCase):
    """Keep human adoption, freshness and held canaries separate."""

    def test_migration_is_held_and_has_no_inferred_contract(self):
        """The old boolean/lease cannot manufacture a direct contact contract."""
        db = database()
        self.assertEqual(db.execute("SELECT state FROM send_policy WHERE scope='global'").fetchone()[0], "held")
        self.assertEqual(db.execute("SELECT count(*) FROM role_contact_policy").fetchone()[0], 0)
        self.assertEqual(db.execute("SELECT abuse_contact_verified,abuse_contact_contract_id FROM send_release_gates").fetchone(), (0, None))
        with self.assertRaises(sqlite3.IntegrityError):
            admit(db, "held")

    def test_raw_global_unhold_is_guarded_for_insert_update_and_reassertion(self):
        """Neither privileged raw SQL nor allowed-to-allowed edits skip readiness."""
        db = database()
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("UPDATE send_policy SET state='allowed' WHERE scope='global'")
        db.execute("DELETE FROM send_policy WHERE scope='global'")
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("INSERT INTO send_policy(scope,owner_iss,owner_sub,state,reason_code,actor,updated_at) VALUES('global','*','*','allowed','review','operator',unixepoch())")
        db.execute("INSERT INTO send_policy(scope,owner_iss,owner_sub,state,reason_code,actor,updated_at) VALUES('global','*','*','held','review','operator',unixepoch())")
        ready(db)
        self.assertEqual(db.execute("UPDATE send_policy SET state='allowed',actor='other' WHERE scope='global'").rowcount, 1)
        db.execute("UPDATE send_release_gates SET preview_reviewed=0 WHERE id=1")
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("UPDATE send_policy SET state='allowed' WHERE scope='global'")
        db.execute("UPDATE send_release_gates SET preview_reviewed=1 WHERE id=1")
        db.execute("UPDATE send_policy SET state='allowed' WHERE scope='global'")
        db.create_function("unixepoch", 0, lambda: NOW + 21600)
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("UPDATE send_policy SET state='allowed',actor='other' WHERE scope='global'")
        # An emergency hold and account-local policy change do not depend on
        # contact freshness or any human release attestation.
        db.execute("UPDATE send_policy SET state='held' WHERE scope='global'")
        db.execute("INSERT INTO send_policy(scope,owner_iss,owner_sub,state,reason_code,actor,updated_at) VALUES('account','issuer','owner','allowed','review','operator',unixepoch())")

    def test_hold_readback_works_before_direct_migration_and_denies_missing_state(self):
        """Deployment hold evidence neither requires nor adopts a role contract."""
        db = sqlite3.connect(":memory:")
        for migration in ("0001_initial.sql", "0002_reservation_lease.sql", "0006_outbound_abuse.sql"):
            db.executescript((ROOT / "legacy/crates/mail-worker/migrations" / migration).read_text(encoding="utf-8"))
        db.row_factory = sqlite3.Row
        self.assertTrue(check_send_hold.held(dict(db.execute(check_send_hold.HOLD_SQL).fetchone())))
        db.execute("UPDATE send_policy SET state='allowed' WHERE scope='global'")
        self.assertFalse(check_send_hold.held(dict(db.execute(check_send_hold.HOLD_SQL).fetchone())))
        db.execute("DELETE FROM send_policy WHERE scope='global'")
        self.assertFalse(check_send_hold.held(dict(db.execute(check_send_hold.HOLD_SQL).fetchone())))
        self.assertFalse(check_send_hold.held({"global_rows": True, "global_held": True}))

    def test_public_admission_requires_current_contract_and_exclusive_expiry(self):
        """Exact expiry, future observations and missing health deny admission."""
        for checked in (NOW - 21600, NOW - 21601):
            db = database()
            ready(db)
            db.execute("DELETE FROM role_contact_health")
            db.execute(health.WRITE_SQL, [CONTRACT, "healthy", checked, "2:1:direct-v1"])
            with self.assertRaises(sqlite3.IntegrityError):
                admit(db, "expired")
            sql, params = send_control.statement("global", "allowed", "", "", "launch_verified", "operator", "CASE_1")
            self.assertEqual(db.execute(sql, params).rowcount, 0)
        db = database()
        ready(db)
        admit(db, "valid")
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute(health.WRITE_SQL, [CONTRACT, "healthy", NOW + 1, "2:1:direct-v1"])
        db.execute("DELETE FROM role_contact_health")
        with self.assertRaises(sqlite3.IntegrityError):
            admit(db, "missing")

    def test_failure_holds_recovery_never_allows_and_stale_run_never_renews(self):
        """Same-second failure wins; older and equal success cannot override it."""
        db = database()
        ready(db)
        db.execute(health.WRITE_SQL, [CONTRACT, "unverified", NOW, "2:1:direct-v1"])
        self.assertEqual(db.execute("SELECT state FROM send_policy WHERE scope='global'").fetchone()[0], "held")
        for checked in (NOW - 1, NOW):
            self.assertEqual(db.execute(health.WRITE_SQL, [CONTRACT, "healthy", checked, "3:1:direct-v1"]).rowcount, 0)
        db.create_function("unixepoch", 0, lambda: NOW + 1)
        db.execute(health.WRITE_SQL, [CONTRACT, "healthy", NOW + 1, "4:1:direct-v1"])
        self.assertEqual(db.execute("SELECT state FROM send_policy WHERE scope='global'").fetchone()[0], "held")

    def test_replacement_revokes_and_obsolete_checker_cannot_commit(self):
        """A replaced/revoked contract is permanently non-reusable."""
        db = database()
        ready(db)
        adopt(db, OTHER)
        self.assertEqual(db.execute("SELECT state FROM send_policy WHERE scope='global'").fetchone()[0], "held")
        self.assertEqual(db.execute("SELECT abuse_contact_verified,abuse_contact_contract_id FROM send_release_gates").fetchone(), (0, None))
        self.assertEqual(db.execute(health.WRITE_SQL, [CONTRACT, "healthy", NOW, "2:1:direct-v1"]).rowcount, 0)
        with self.assertRaises(sqlite3.IntegrityError):
            adopt(db, CONTRACT)
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("UPDATE send_release_gates SET abuse_contact_verified=1,abuse_contact_contract_id=?", [CONTRACT])

    def test_adoption_compares_expected_absence_or_current_contract_atomically(self):
        """Stale manual runs cannot replace a contract selected after dispatch."""
        db = database()
        self.assertEqual(adopt(db, expected=OTHER), 0)
        self.assertEqual(adopt(db, expected="NONE"), 1)
        self.assertEqual(adopt(db, OTHER, expected="NONE"), 0)
        self.assertEqual(adopt(db, OTHER, expected=CONTRACT), 1)
        self.assertEqual(adopt(db, "33333333-3333-4333-8333-333333333333", expected=CONTRACT), 0)

    def test_explicit_repeated_contact_revoke_clears_health_without_other_gate_effects(self):
        """Flag-zero revocation still invalidates routes before provider mutation."""
        db = FakeDatabase()
        db.db.execute(health.WRITE_SQL, [CONTRACT, "healthy", NOW, "1:1:direct-v1"])
        db.db.execute("UPDATE send_release_gates SET preview_reviewed=0 WHERE id=1")
        self.assertEqual(db.db.execute("SELECT count(*) FROM role_contact_health").fetchone()[0], 1)
        invalidation.invalidate(db, "github:operator", "CASE_2")
        self.assertEqual(db.db.execute("SELECT count(*) FROM role_contact_health").fetchone()[0], 0)
        db.db.execute(health.WRITE_SQL, [CONTRACT, "healthy", NOW, "2:1:direct-v1"])
        invalidation.invalidate(db, "github:operator", "CASE_3")
        self.assertEqual(db.db.execute("SELECT count(*) FROM role_contact_health").fetchone()[0], 0)
        self.assertEqual(db.db.execute("SELECT state FROM send_policy WHERE scope='global'").fetchone()[0], "held")

    def test_ambiguous_invalidation_never_authorizes_a_provider_mutation(self):
        """A committed-but-unacknowledged revoke still blocks the caller's write."""
        db = FakeDatabase()
        query = db.query
        provider_calls = []

        def ambiguous(sql, params=None):
            """Model a successful D1 commit whose response was lost."""
            result = query(sql, params)
            if sql == invalidation.INVALIDATE_SQL:
                raise health.HealthError("database_unavailable")
            return result

        with patch.object(db, "query", side_effect=ambiguous):
            with self.assertRaises(health.HealthError):
                invalidation.invalidate(db, "github:operator", "CASE_2")
                provider_calls.append("mutation")
        self.assertEqual(provider_calls, [])
        self.assertEqual(db.db.execute("SELECT count(*) FROM role_contact_health").fetchone()[0], 0)

    def test_held_canary_does_not_depend_on_contact_health(self):
        """One held key is allowed without any adopted contract; second is denied."""
        db = database()
        db.execute("UPDATE send_release_gates SET canary_owner_iss='issuer',canary_owner_sub='owner',canary_recipient_sha256='synthetic',canary_expires_at=unixepoch()+900 WHERE id=1")
        admit(db, "first")
        with self.assertRaises(sqlite3.IntegrityError):
            admit(db, "second")
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("UPDATE send_policy SET state='allowed' WHERE scope='global'")
        db.execute("DELETE FROM send_requests")
        # Force the stored state after removing only the unhold guard to
        # independently test admission's fail-closed defense, not its order.
        db.execute("DROP TRIGGER send_policy_direct_allow_update")
        db.execute("UPDATE send_policy SET state='allowed' WHERE scope='global'")
        with self.assertRaises(sqlite3.IntegrityError):
            admit(db, "first")


class FakeRouting:
    """Return complete one-page synthetic inventories to the real paginator."""

    def __init__(self):
        """Create the exact versioned four-route contract."""
        self.addresses = [{"id": "destination", "email": DESTINATION, "verified": "2026-10-01"}]
        self.rules = [{"id": f"rule_{index}", "enabled": True, "source": "api",
            "matchers": [{"type": "literal", "field": "to", "value": role}],
            "actions": [{"type": "forward", "value": [DESTINATION]}]} for index, role in enumerate(health.forwarding.ROLES)]

    def request(self, method, path, body=None):
        """Require GET and simulate stable complete pagination metadata."""
        assert method == "GET" and body is None
        rows = self.addresses if "/addresses?" in path else self.rules
        return {"success": True, "result": rows, "result_info": {"page": 1, "per_page": 50, "count": len(rows), "total_count": len(rows), "total_pages": 1}}


class FakeDatabase:
    """Execute fixed checker SQL against the same real synthetic migrations."""

    def __init__(self, *, fail_write=False, adopted=True):
        """Adopt a held contract without manufacturing human acceptance."""
        self.db = database()
        if adopted:
            adopt(self.db)
        self.db.row_factory = sqlite3.Row
        self.fail_write = fail_write
        self.writes = 0

    def query(self, sql, params=None):
        """Expose D1's singleton result/meta shape, or one ambiguous write."""
        if sql == health.WRITE_SQL:
            self.writes += 1
            if self.fail_write:
                raise health.HealthError("database_unavailable")
        cursor = self.db.execute(sql, params or [])
        rows = [dict(row) for row in cursor.fetchall()] if cursor.description else []
        return {"success": True, "results": rows, "meta": {"changes": max(0, cursor.rowcount)}}


class DirectContactProviderTest(unittest.TestCase):
    """A new identity or malformed route never silently re-adopts the contract."""

    def test_discovery_resolves_only_exact_existing_provider_ids(self):
        """Complete GET inventories plus pinned readback determine all five IDs."""
        row = policy()
        for key in ("destination_id", *health.PIN_COLUMNS):
            row[key] = ""
        adoption.discover_pins(FakeRouting(), "a" * 32, row, DESTINATION)
        self.assertEqual(row, policy())

    def test_discovery_rejects_ambiguous_or_nonstandard_inventory(self):
        """Never select duplicates, accept malformed reserved roles, or repair routes."""
        mutations = ("missing_destination", "duplicate_destination", "duplicate_destination_id",
            "unverified", "bad_id", "missing_role", "duplicate_role", "duplicate_rule_id",
            "wrong_domain", "disabled", "wrong_action", "wrong_source", "wrong_type", "mixed")
        for mutation in mutations:
            client = FakeRouting()
            if mutation == "missing_destination":
                client.addresses.clear()
            elif mutation == "duplicate_destination":
                client.addresses.append(copy.deepcopy(client.addresses[0]))
            elif mutation == "duplicate_destination_id":
                client.addresses.append({"id": "destination", "email": "other@example.invalid", "verified": "date"})
            elif mutation == "unverified":
                client.addresses[0]["verified"] = None
            elif mutation == "bad_id":
                client.addresses[0]["id"] = "invalid id"
            elif mutation == "missing_role":
                client.rules.pop()
            elif mutation == "duplicate_role":
                client.rules.append(copy.deepcopy(client.rules[0]))
            elif mutation == "duplicate_rule_id":
                client.rules[1]["id"] = client.rules[0]["id"]
            elif mutation == "wrong_domain":
                client.rules[0]["matchers"][0]["value"] = "abuse@wrong.invalid"
            elif mutation == "disabled":
                client.rules[0]["enabled"] = False
            elif mutation == "wrong_action":
                client.rules[0]["actions"] = [{"type": "worker", "value": ["worker"]}]
            elif mutation == "wrong_source":
                client.rules[0]["source"] = "dashboard"
            elif mutation == "wrong_type":
                client.rules[0]["matchers"][0]["type"] = "all"
            else:
                client.rules[0]["matchers"].append({"type": "all"})
            with self.subTest(mutation=mutation), self.assertRaises(Exception):
                adoption.discover_pins(client, "a" * 32, policy(), DESTINATION)

    def test_discovery_accepts_unrelated_rules_under_existing_health_contract(self):
        """Discovery and pinned health agree without a global matcher-shape gate."""
        for matchers in ([], [{"type": "all"}],
            [{"type": "literal", "field": "to", "value": "*@moesegfault.dev"}]):
            client = FakeRouting()
            client.rules.append({"id": "extra", "enabled": True, "matchers": matchers,
                "actions": [{"type": "worker", "value": ["unrelated_worker"]}]})
            with self.subTest(matchers=matchers):
                row = policy()
                adoption.discover_pins(client, "a" * 32, row, DESTINATION)
                self.assertEqual(row, policy())
                self.assertEqual(health.snapshot(client, "a" * 32, row, DESTINATION)[0], "destination")

    def test_discovery_rejects_pinned_readback_drift_and_truncated_inventory(self):
        """No exact stable inventory means no policy write is eligible."""
        with patch.object(adoption, "snapshot", return_value=("changed",)):
            with self.assertRaises(health.HealthError):
                adoption.discover_pins(FakeRouting(), "a" * 32, policy(), DESTINATION)
        client = FakeRouting()
        reply = client.request("GET", "/addresses?")
        reply["result_info"]["total_count"] += 1
        with patch.object(client, "request", return_value=reply), self.assertRaises(Exception):
            adoption.discover_pins(client, "a" * 32, policy(), DESTINATION)

    def test_adoption_input_modes_preserve_single_write_and_hold(self):
        """Explicit pins need no routing read; omitted pins use the same CAS SQL."""
        base = {"GITHUB_ACTIONS": "true", "GITHUB_REF": "refs/heads/main",
            "GITHUB_ACTOR": "operator", "INPUT_TARGET": "staging", "INPUT_CASE_REF": "CASE_1",
            "INPUT_CONFIRM": "ADOPT_DIRECT_CONTACT_HELD", "INPUT_EXPECTED_CONTACT_CONTRACT_ID": "NONE",
            "CLOUDFLARE_ACCOUNT_ID": "a" * 32, "CLOUDFLARE_API_TOKEN": "synthetic"}
        keys = ("destination_id", *health.PIN_COLUMNS)
        for count in range(6):
            env = dict(base)
            env.update({"INPUT_" + key.upper(): policy()[key] for key in keys[:count]})
            if count == 0:
                env.update(CF_EMAIL_ROUTING_TOKEN="synthetic", ROLE_FORWARD_DESTINATION=DESTINATION)
            db = FakeDatabase(adopted=False)
            with self.subTest(supplied=count), patch.dict("os.environ", env, clear=True), \
                patch.object(adoption, "DatabaseClient", return_value=db) as database_client, \
                patch.object(adoption, "RoutingClient", return_value=FakeRouting()) as routing, \
                patch.object(db, "query", wraps=db.query) as query:
                self.assertEqual(adoption.main(), 0 if count in (0, 5) else 2)
                self.assertEqual(routing.call_count, 1 if count == 0 else 0)
                if count in (0, 5):
                    self.assertEqual([call.args[0] for call in query.call_args_list], [adoption.ADOPT_SQL, adoption.READ_SQL])
                    params = query.call_args_list[0].args[1]
                    self.assertRegex(params[0], health.UUID)
                    self.assertNotEqual(params[0], CONTRACT)
                    self.assertEqual(params[1:6], [policy()[key] for key in keys])
                    self.assertNotIn(DESTINATION, params)
                    self.assertEqual(db.db.execute("SELECT state FROM send_policy WHERE scope='global'").fetchone()[0], "held")
                    self.assertEqual(db.db.execute("SELECT abuse_contact_verified FROM send_release_gates").fetchone()[0], 0)
                else:
                    database_client.assert_not_called()
                    query.assert_not_called()

    def test_failed_discovery_never_constructs_database_client(self):
        """Provider rejection precedes the original SQL write and fixed diagnostics."""
        env = {"GITHUB_ACTIONS": "true", "GITHUB_REF": "refs/heads/main",
            "GITHUB_ACTOR": "operator", "INPUT_TARGET": "staging", "INPUT_CASE_REF": "CASE_1",
            "INPUT_CONFIRM": "ADOPT_DIRECT_CONTACT_HELD", "INPUT_EXPECTED_CONTACT_CONTRACT_ID": "NONE",
            "CLOUDFLARE_ACCOUNT_ID": "a" * 32, "CLOUDFLARE_API_TOKEN": "synthetic",
            "CF_EMAIL_ROUTING_TOKEN": "synthetic", "ROLE_FORWARD_DESTINATION": DESTINATION}
        client = FakeRouting()
        client.addresses[0]["verified"] = None
        with patch.dict("os.environ", env, clear=True), \
            patch.object(adoption, "RoutingClient", return_value=client), \
            patch.object(adoption, "DatabaseClient") as database_client, \
            patch.object(adoption.sys, "stderr", new_callable=io.StringIO) as diagnostics:
            self.assertEqual(adoption.main(), 1)
            database_client.assert_not_called()
            self.assertEqual(diagnostics.getvalue(), "direct_contact_policy=not_committed\n"
                "direct_contact_policy_diagnostic phase=discovery reason=destination_drift "
                "write_attempted=false commit_state=not_attempted\n")

    def test_adoption_diagnostics_are_closed_and_status_is_observed_only(self):
        """Exception bodies, private addresses and unknown text never reach output."""
        for error, expected in (
            (health.HealthError("provider_unavailable", http_status=403), "provider_unavailable"),
            (health.HealthError(DESTINATION), "unknown"),
            (health.forwarding.ProvisionError("Cloudflare API pagination invalid"), "pagination_invalid"),
            (health.forwarding.ProvisionError(DESTINATION), "unknown"),
            (ValueError(DESTINATION), "unknown"),
        ):
            with self.subTest(error=type(error).__name__), patch.object(adoption.sys, "stderr", new_callable=io.StringIO) as output:
                adoption.failure("discovery", False, error)
                text = output.getvalue()
                self.assertIn(f"reason={expected}", text)
                self.assertIn("write_attempted=false commit_state=not_attempted", text)
                self.assertNotIn(DESTINATION, text)
                self.assertEqual("http_status=403" in text, expected == "provider_unavailable")

    def test_adoption_write_ambiguity_always_reads_once_without_retry(self):
        """Committed lost responses succeed; failed readback remains unknown."""
        env = {"GITHUB_ACTIONS": "true", "GITHUB_REF": "refs/heads/main",
            "GITHUB_ACTOR": "operator", "INPUT_TARGET": "staging", "INPUT_CASE_REF": "CASE_1",
            "INPUT_CONFIRM": "ADOPT_DIRECT_CONTACT_HELD", "INPUT_EXPECTED_CONTACT_CONTRACT_ID": "NONE",
            "CLOUDFLARE_ACCOUNT_ID": "a" * 32, "CLOUDFLARE_API_TOKEN": "synthetic"}
        env.update({"INPUT_" + key.upper(): policy()[key] for key in ("destination_id", *health.PIN_COLUMNS)})
        for mode in ("committed_lost_response", "uncommitted", "readback_unavailable"):
            db = FakeDatabase(adopted=False)
            original = db.query

            def query(sql, params=None):
                """Exercise real SQL commit with synthetic ambiguous transport outcomes."""
                if sql == adoption.ADOPT_SQL:
                    if mode != "uncommitted":
                        original(sql, params)
                    raise health.HealthError("provider_unavailable", http_status=503)
                if mode == "readback_unavailable":
                    raise health.HealthError("database_unavailable")
                return original(sql, params)

            with self.subTest(mode=mode), patch.dict("os.environ", env, clear=True), \
                patch.object(adoption, "DatabaseClient", return_value=db), \
                patch.object(db, "query", side_effect=query) as calls, \
                patch.object(adoption.sys, "stderr", new_callable=io.StringIO) as output:
                self.assertEqual(adoption.main(), 0 if mode == "committed_lost_response" else 1)
                self.assertEqual([call.args[0] for call in calls.call_args_list], [adoption.ADOPT_SQL, adoption.READ_SQL])
                self.assertIn("phase=adopt_write reason=provider_unavailable write_attempted=true commit_state=unknown http_status=503", output.getvalue())
                if mode != "committed_lost_response":
                    self.assertIn("phase=adopt_readback", output.getvalue())
                    self.assertNotIn("commit_state=not_attempted", output.getvalue())

    def test_provider_span_records_only_bounded_observed_http_facts(self):
        """Reuse trace spans, retaining status/ray/codes but not provider messages."""
        payload = {"success": False, "errors": [{"code": 10000, "message": DESTINATION},
            {"code": True}, {"code": "private"}]}
        error = health.urllib.error.HTTPError("https://invalid.invalid/private", 403,
            DESTINATION, {"cf-ray": "abc123-SIN"}, io.BytesIO(json.dumps(payload).encode()))
        request = health.urllib.request.Request("https://invalid.invalid/private", method="GET")
        with patch.object(health.OPENER, "open", side_effect=error), \
            patch("control_plane_trace._emit") as emit:
            with self.assertRaises(health.HealthError) as raised:
                health.request_json(request, endpoint="email-routing.destinations")
            self.assertEqual(raised.exception.args, ("provider_unavailable",))
            self.assertEqual(raised.exception.http_status, 403)
            end = emit.call_args_list[-1].args[0]
            self.assertEqual(end["http_status"], 403)
            self.assertEqual(end["cf_ray"], "abc123-SIN")
            self.assertEqual(end["provider_error_codes"], [10000])
            self.assertNotIn(DESTINATION, json.dumps(end))
            self.assertNotIn("https://", json.dumps(end))
        with patch.object(health.OPENER, "open", side_effect=TimeoutError(DESTINATION)), \
            patch("control_plane_trace._emit") as emit:
            with self.assertRaises(health.HealthError):
                health.request_json(request, endpoint="email-routing.destinations")
            self.assertNotIn("http_status", emit.call_args_list[-1].args[0])

    def test_exact_snapshot_and_drift(self):
        """Destination, shape, rule identity and duplicate matches are checked."""
        self.assertEqual(health.snapshot(FakeRouting(), "a" * 32, policy(), DESTINATION)[0], "destination")
        for mutation in ("destination", "verified", "rule_id", "disabled", "duplicate", "mixed"):
            client = FakeRouting()
            if mutation == "destination":
                client.addresses[0]["id"] = "other"
            elif mutation == "verified":
                client.addresses[0]["verified"] = None
            elif mutation == "rule_id":
                client.rules[0]["id"] = "replacement"
            elif mutation == "disabled":
                client.rules[0]["enabled"] = False
            elif mutation == "duplicate":
                client.rules.append(copy.deepcopy(client.rules[0]))
            else:
                client.rules[0]["matchers"].append({"type": "all"})
            with self.subTest(mutation=mutation), self.assertRaises(Exception):
                health.snapshot(client, "a" * 32, policy(), DESTINATION)

    def test_old_generic_attestation_cannot_claim_coverage(self):
        """Without an exact contract and reviewed basis no provider call occurs."""
        env = {"INPUT_TARGET": "staging", "INPUT_GATE": "abuse_contact_verified", "INPUT_VERIFIED": "true",
            "INPUT_CASE_REF": "CASE_1", "GITHUB_ACTOR": "operator", "CLOUDFLARE_ACCOUNT_ID": "a" * 32,
            "CLOUDFLARE_API_TOKEN": "synthetic"}
        with patch.dict("os.environ", env, clear=True), patch.object(attest_gate.urllib.request, "urlopen") as request:
            self.assertEqual(attest_gate.main(), 2)
            request.assert_not_called()

    def test_contact_attestation_accepts_one_basis_without_unhold_or_health(self):
        """Both evidence paths bind the same contract and retain distinct logs."""
        for coverage, evidence, basis in (
            (attest_gate.CONTACT_COVERAGE, "", "human_coverage"),
            ("", attest_gate.CONTACT_EVIDENCE, "verified_destination_and_role_receipts"),
        ):
            db = database()
            adopt(db)
            env = {"INPUT_TARGET": "production", "INPUT_GATE": "abuse_contact_verified", "INPUT_VERIFIED": "true",
                "INPUT_CONTACT_CONTRACT_ID": CONTRACT, "INPUT_CONTACT_COVERAGE": coverage, "INPUT_CONTACT_EVIDENCE": evidence,
                "INPUT_CASE_REF": "CASE_1", "GITHUB_ACTOR": "operator", "CLOUDFLARE_ACCOUNT_ID": "a" * 32,
                "CLOUDFLARE_API_TOKEN": "synthetic"}

            def record(request, timeout):
                """Execute the unchanged SQL against synthetic migrations only."""
                body = json.loads(request.data)
                self.assertEqual(body["params"], [1, "github:operator", "CASE_1", CONTRACT])
                changes = db.execute(body["sql"], body["params"]).rowcount
                return io.BytesIO(json.dumps({"success": True, "result": [{"success": True, "meta": {"changes": changes}}]}).encode())

            with self.subTest(basis=basis), patch.dict("os.environ", env, clear=True), patch.object(attest_gate.urllib.request, "urlopen", side_effect=record) as request, patch("sys.stdout", new_callable=io.StringIO) as stdout:
                self.assertEqual(attest_gate.main(), 0)
                request.assert_called_once()
                self.assertIn(f"contact_basis={basis}", stdout.getvalue())
                self.assertNotIn(CONTRACT, stdout.getvalue())
            self.assertEqual(db.execute("SELECT abuse_contact_verified,abuse_contact_contract_id FROM send_release_gates").fetchone(), (1, CONTRACT))
            self.assertEqual(db.execute("SELECT state FROM send_policy WHERE scope='global'").fetchone()[0], "held")
            self.assertEqual(db.execute("SELECT count(*) FROM role_contact_health").fetchone()[0], 0)

    def test_contact_attestation_rejects_ambiguous_unknown_or_missing_basis(self):
        """Exactly one canonical path and a valid contract precede any request."""
        for contract, coverage, evidence in (
            (CONTRACT, "", ""), (CONTRACT, "unknown", ""), (CONTRACT, "", "unknown"),
            (CONTRACT, attest_gate.CONTACT_COVERAGE, attest_gate.CONTACT_EVIDENCE),
            (CONTRACT, attest_gate.CONTACT_COVERAGE, "unknown"),
            (CONTRACT, "unknown", attest_gate.CONTACT_EVIDENCE),
            (CONTRACT, "", attest_gate.CONTACT_EVIDENCE.lower()),
            ("", "", attest_gate.CONTACT_EVIDENCE),
            ("invalid", attest_gate.CONTACT_COVERAGE, ""),
        ):
            env = {"INPUT_TARGET": "production", "INPUT_GATE": "abuse_contact_verified", "INPUT_VERIFIED": "true",
                "INPUT_CONTACT_CONTRACT_ID": contract, "INPUT_CONTACT_COVERAGE": coverage, "INPUT_CONTACT_EVIDENCE": evidence,
                "INPUT_CASE_REF": "CASE_1", "GITHUB_ACTOR": "operator", "CLOUDFLARE_ACCOUNT_ID": "a" * 32,
                "CLOUDFLARE_API_TOKEN": "synthetic"}
            with self.subTest(contract=contract, coverage=coverage, evidence=evidence), patch.dict("os.environ", env, clear=True), patch.object(attest_gate.urllib.request, "urlopen") as request, patch("sys.stderr", new_callable=io.StringIO):
                self.assertEqual(attest_gate.main(), 2)
                request.assert_not_called()

    def test_contact_revocation_ignores_evidence_and_contract_inputs(self):
        """Revocation remains unconditional even when affirmative fields conflict."""
        env = {"INPUT_TARGET": "production", "INPUT_GATE": "abuse_contact_verified", "INPUT_VERIFIED": "false",
            "INPUT_CONTACT_CONTRACT_ID": "invalid", "INPUT_CONTACT_COVERAGE": attest_gate.CONTACT_COVERAGE,
            "INPUT_CONTACT_EVIDENCE": attest_gate.CONTACT_EVIDENCE, "INPUT_CASE_REF": "CASE_1", "GITHUB_ACTOR": "operator",
            "CLOUDFLARE_ACCOUNT_ID": "a" * 32, "CLOUDFLARE_API_TOKEN": "synthetic"}
        response = io.BytesIO(b'{"success":true,"result":[{"success":true,"meta":{"changes":1}}]}')
        with patch.dict("os.environ", env, clear=True), patch.object(attest_gate.urllib.request, "urlopen", return_value=response) as request, patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(attest_gate.main(), 0)
            request.assert_called_once()
            self.assertEqual(json.loads(request.call_args.args[0].data)["params"][0], 0)
            self.assertIn("contact_basis=revoked", stdout.getvalue())

    def test_routing_client_cannot_mutate_or_redirect(self):
        """The health helper has a fixed GET-only surface and rejects redirects."""
        client = health.RoutingClient("synthetic", "a" * 32)
        with self.assertRaises(health.HealthError):
            client.request("POST", "/zones/anything/email/routing/rules", {})
        self.assertIsNone(health.RejectRedirect().redirect_request(None, None, 302, None, None, "https://example.invalid"))

    def test_checker_failure_invalidates_but_health_success_does_not_attest(self):
        """Provider denial/malformed inventory writes unverified and stays held."""
        for failure in (health.HealthError("provider_unavailable"), ValueError("synthetic malformed inventory")):
            db = FakeDatabase()
            with patch.object(health, "snapshot", side_effect=failure):
                self.assertFalse(health.refresh(db, FakeRouting(), "a" * 32, DESTINATION, "1:1:direct-v1"))
            self.assertEqual(db.db.execute("SELECT state,expires_at FROM role_contact_health").fetchone()[0], "unverified")
        db = FakeDatabase()
        self.assertTrue(health.refresh(db, FakeRouting(), "a" * 32, DESTINATION, "1:1:direct-v1"))
        self.assertEqual(db.db.execute("SELECT state FROM send_policy WHERE scope='global'").fetchone()[0], "held")
        self.assertEqual(db.db.execute("SELECT abuse_contact_verified FROM send_release_gates").fetchone()[0], 0)
        self.assertEqual(db.db.execute("SELECT count(*) FROM direct_role_contact_ready").fetchone()[0], 0)

    def test_snapshot_drift_denies_and_ambiguous_write_is_not_retried(self):
        """Read bracketing detects drift; D1 failure cannot announce renewal."""
        db = FakeDatabase()
        with patch.object(health, "snapshot", side_effect=[("first",), ("changed",)]):
            self.assertFalse(health.refresh(db, FakeRouting(), "a" * 32, DESTINATION, "1:1:direct-v1"))
        db = FakeDatabase(fail_write=True)
        with self.assertRaises(health.HealthError):
            health.refresh(db, FakeRouting(), "a" * 32, DESTINATION, "1:1:direct-v1")
        self.assertEqual(db.writes, 1)

    def test_optional_no_adoption_skip_requires_explicit_held_readback(self):
        """Only real absence plus a proven legacy hold can yield a safe skip."""
        db = FakeDatabase(adopted=False)
        self.assertIsNone(health.refresh(db, FakeRouting(), "a" * 32, DESTINATION, "1:1:direct-v1", skip_unadopted_held=True))
        self.assertEqual(db.writes, 0)
        db.db.execute("DROP TRIGGER send_policy_direct_allow_update")
        db.db.execute("UPDATE send_policy SET state='allowed' WHERE scope='global'")
        with self.assertRaises(health.HealthError):
            health.optional_held_policy(db)
        db.db.execute("UPDATE send_policy SET state='held' WHERE scope='global'")
        db.db.execute("DROP VIEW direct_role_contact_ready")
        with self.assertRaises(health.HealthError):
            health.optional_held_policy(db)

    def test_optional_idle_schema_executes_actual_view_and_health_columns(self):
        """Matching catalog names cannot disguise unusable or nonempty readiness."""
        for malformed in ("nonzero_view", "broken_view", "broken_health"):
            db = FakeDatabase(adopted=False)
            if malformed == "nonzero_view":
                db.db.execute("DROP VIEW direct_role_contact_ready")
                db.db.execute("CREATE VIEW direct_role_contact_ready AS SELECT 1 AS contract_id")
                expected_error = health.HealthError
            elif malformed == "broken_view":
                db.db.execute("DROP VIEW direct_role_contact_ready")
                db.db.execute("CREATE VIEW direct_role_contact_ready AS SELECT contract_id FROM absent_synthetic_table")
                expected_error = sqlite3.OperationalError
            else:
                db.db.execute("DROP TABLE role_contact_health")
                db.db.execute("CREATE TABLE role_contact_health(id INTEGER PRIMARY KEY)")
                expected_error = sqlite3.OperationalError
            with self.subTest(malformed=malformed), self.assertRaises(expected_error):
                health.optional_held_policy(db)
    def test_optional_pre_migration_skip_never_treats_provider_errors_as_absence(self):
        """Catalog absence is queried positively; all errors still fail closed."""
        db = FakeDatabase(adopted=False)
        db.db = sqlite3.connect(":memory:")
        db.db.row_factory = sqlite3.Row
        for migration in ("0001_initial.sql", "0002_reservation_lease.sql", "0006_outbound_abuse.sql"):
            db.db.executescript((ROOT / "legacy/crates/mail-worker/migrations" / migration).read_text(encoding="utf-8"))
        self.assertIsNone(health.optional_held_policy(db))
        with patch.object(db, "query", side_effect=health.HealthError("database_unavailable")):
            with self.assertRaises(health.HealthError):
                health.optional_held_policy(db)

    def test_optional_held_main_needs_no_routing_secret_before_adoption(self):
        """No-adoption held readback never touches the routing client or mailbox."""
        env = {"GITHUB_ACTIONS": "true", "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ID": "1", "GITHUB_RUN_ATTEMPT": "1",
            "CLOUDFLARE_ACCOUNT_ID": "a" * 32, "CLOUDFLARE_API_TOKEN": "synthetic", "INPUT_SKIP_UNADOPTED_HELD": "true"}
        with patch.dict("os.environ", env, clear=True), patch.object(health, "DatabaseClient", return_value=FakeDatabase(adopted=False)), patch.object(health, "RoutingClient") as client:
            self.assertEqual(health.main(), 0)
            client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
