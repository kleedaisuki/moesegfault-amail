"""Read back only the retired temporary mailbox from the failed MIME witness."""

from __future__ import annotations

import json
import os
import re
import urllib.request

from staging_hosted_e2e import HostedProbeError, recoverable_run_nonce
from staging_mail_e2e import (
    API,
    STAGING,
    TEMPORARY_DOMAIN,
    ProbeFailure,
    check,
    control_open,
    route_snapshot,
    row_snapshot,
)

FAILED_RUN = "46479817756"
INVENTORY = """
SELECT COUNT(*) AS archived, COUNT(*) FILTER (WHERE deleted_at IS NULL) AS active,
       COUNT(*) FILTER (WHERE subject='' AND metadata_json='{}') AS scrubbed
FROM messages WHERE address=?1
"""


def main() -> None:
    account = os.environ["CLOUDFLARE_ACCOUNT_ID"]
    token = os.environ["CLOUDFLARE_API_TOKEN"]
    zone = os.environ["CLOUDFLARE_ZONE_ID"]
    check(all(re.fullmatch(r"[0-9a-f]{32}", value) is not None for value in (account, zone)),
          "staging_mime_diagnostic_coordinates_invalid")
    suffix = recoverable_run_nonce(os.environ["STAGING_E2E_PASSWORD"], FAILED_RUN, "1")
    address = f"e2e-{suffix}@{TEMPORARY_DOMAIN}"
    route = route_snapshot(zone, os.environ["CF_EMAIL_ROUTING_TOKEN"], address)
    state = row_snapshot(account, token, address)
    request = urllib.request.Request(
        f"{API}/accounts/{account}/d1/database/{STAGING.mail_database_id}/query",
        data=json.dumps({"sql": INVENTORY, "params": [address]}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    with control_open(request, timeout=25) as response:
        raw = response.read(16_385)
        check(response.status == 200 and len(raw) <= 16_384, "staging_mime_diagnostic_read_failed")
    envelope = json.loads(raw)
    batches = envelope["result"]
    check(envelope["success"] is True and len(batches) == 1 and batches[0]["success"] is True,
          "staging_mime_diagnostic_result_invalid")
    records = batches[0]["results"]
    check(len(records) == 1 and set(records[0]) == {"archived", "active", "scrubbed"}
          and all(type(value) is int and value >= 0 for value in records[0].values()),
          "staging_mime_diagnostic_result_invalid")
    print(json.dumps({"failed_run": FAILED_RUN, "route": route, "address_state": state, **records[0]}, sort_keys=True))
    check(route == "route_absent" and state in (("retired", "null", "reconcile_0"), ("row_absent", "absent", "absent"))
          and records[0]["active"] == 0, "staging_mime_diagnostic_cleanup_unverified")


if __name__ == "__main__":
    try:
        main()
    except (HostedProbeError, ProbeFailure, OSError, ValueError, KeyError, TypeError, IndexError):
        raise SystemExit("staging_mime_diagnostic_failed") from None
