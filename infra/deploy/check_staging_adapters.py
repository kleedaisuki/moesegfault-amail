"""Bracket exact staging email/Queue adapters without reading message payloads.

Immutable bindings come from reviewed TOML, not mutable settings. Complete Queue,
subscription and public-route inventories use existing bounded readers. No write,
HTTP probe, dequeue, replay or production selection is available.
"""
from __future__ import annotations

import argparse
from fnmatch import fnmatchcase
import json
import os
import re
from pathlib import Path
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "legacy/crates/mail-worker"))
sys.path.insert(0, str(ROOT / "infra/provider"))
import check_observability as capture
import check_trace_sink_isolation as isolation
import ensure_role_forwarding as forwarding
import ensure_trace_queues as queues
from check_mail_maintenance import config_realm, entry_surface_match, schedules_match
from ensure_email_events import EVENTS, ZONE
from pin_staging_mail import ACCOUNT, UUID, _bindings_match, serving_deployment

INGRESS = "amail-inbound-staging"
EVENTS_WORKER = "amail-events-staging"
QUEUE = "amail-sending-events-staging"
DLQ = "amail-sending-events-dlq-staging"
DOMAIN = "mail-staging.moesegfault.dev"
TMP_DOMAIN = "tmpaddr-staging.moesegfault.dev"
FAILURE_REASONS = frozenset({
    "adapter_source_unreviewed", "adapter_staging_resources_unreviewed", "adapter_script_unreviewed",
    "adapter_serving_unverified", "adapter_public_surface_unverified", "adapter_zones_unverified",
    "adapter_queue_missing", "adapter_queue_unverified", "adapter_queue_ownership_unverified",
    "adapter_consumer_unverified", "adapter_subscription_unverified", "adapter_coordinates_unverified",
    "adapter_capabilities_unverified", "adapter_capture_or_surface_unverified", "adapter_graph_changed",
    "adapter_readback_unverified",
})


def failure_reason(error: Exception) -> str:
    """Project only source-owned closed reasons; never stringify provider errors."""
    reason = error.args[0] if isinstance(error, ValueError) and len(error.args) == 1 else None
    return reason if isinstance(reason, str) and reason in FAILURE_REASONS else "adapter_readback_unverified"


def source_match(value: object, domain: str = DOMAIN) -> bool:
    """Match exact sending selectors while admitting only the returned display label.

    Pinned Wrangler 4.142.0 EmailSendingEventSource requests type/zone_id/domain.
    The live read additionally returns name as metadata, never another selector.
    Its bounded string value is not guessed or printed; every other extra field
    remains a contract failure. Raw snapshots still bracket metadata stability.
    """
    if (not isinstance(value, dict) or set(value) - {"type", "zone_id", "domain", "name"}
            or any(value.get(key) != expected for key, expected in
                   {"type": "email.sending", "zone_id": ZONE, "domain": domain}.items())):
        return False
    return "name" not in value or isinstance(value["name"], str) and len(value["name"]) <= 256


def diagnostic_facts(account: str, token: str) -> dict:
    """Read bounded infrastructure facts, not admission or private provider content.

    Failed reads remain explicitly unavailable. Only closed labels, counts,
    booleans and bounded numeric settings are returned; no names, identifiers,
    domain values, event payloads or unknown provider fields leave this boundary.
    """
    facts = {}
    try:
        configs = source_configs()
        facts["sourceaccount_match"] = account == configs[EVENTS_WORKER]["vars"]["CF_ACCOUNT_ID"]
        if ACCOUNT.fullmatch(account) is None or not token:
            raise ValueError("adapter_coordinates_unverified")
        catalog = queues.inventory(account, token)
        found = {name: queues.exact_queue(catalog, name) for name in (QUEUE, DLQ)}
        facts["queue_inventory_complete"] = True
    except (ValueError, KeyError, TypeError, OSError, forwarding.ProvisionError) as error:
        return {**facts, "read_failure": failure_reason(error)}

    def number(value):
        """Provider numerics are typed and bounded; arbitrary strings stay private."""
        return value if value is None or type(value) is int and 0 <= value <= 1_000_000_000 else "invalid"

    def item_facts(value):
        """Count fixed identity kinds, distinguishing an omitted optional type."""
        if not isinstance(value, list) or len(value) > 10000:
            return {"shape_valid": False}
        kinds = {kind: 0 for kind in ("worker", "http_pull", "r2_bucket", "missing", "unknown")}
        for item in value:
            if isinstance(item, dict) and "type" not in item:
                kinds["missing"] += 1
                continue
            kind = item.get("type") if isinstance(item, dict) else None
            kinds[kind if isinstance(kind, str) and kind in kinds else "unknown"] += 1
        return {"shape_valid": True, "count": len(value), "itemtypes": kinds}

    for name, label in ((QUEUE, "main_queue"), (DLQ, "dlq")):
        row = found[name]
        projected = {"present": row is not None}
        facts[label] = projected
        if row is None:
            continue
        try:
            detail = queues.request(account, token, f"queues/{row['queue_id']}").get("result")
            if not isinstance(detail, dict):
                raise ValueError("adapter_queue_unverified")
            projected["identity_match"] = detail.get("queue_name") == name and detail.get("queue_id") == row["queue_id"]
            for field in ("consumers", "producers"):
                items = item_facts(detail.get(field))
                count = detail.get(f"{field}_total_count")
                items["reported_count"] = number(count) if count is not None else "invalid"
                items["count_complete"] = type(count) is int and items.get("count") == count
                projected[field] = items
            consumers = detail.get("consumers")
            if name == QUEUE and isinstance(consumers, list) and len(consumers) == 1 and isinstance(consumers[0], dict):
                consumer = consumers[0]
                settings = consumer.get("settings")
                projected["mainconsumer"] = {"script_match": consumer.get("script_name") == EVENTS_WORKER,
                    "dlq_match": consumer.get("dead_letter_queue") == DLQ, "settings_valid": isinstance(settings, dict),
                    "settings": {key: number(settings.get(key)) if isinstance(settings, dict) and key in settings else "invalid"
                        for key in ("batch_size", "max_wait_time_ms", "max_retries", "retry_delay", "max_concurrency")}}
        except (ValueError, KeyError, TypeError, OSError) as error:
            projected["read_failure"] = failure_reason(error)
    try:
        rows = forwarding.pages(forwarding.Client(token=token, account=account),
                                f"/accounts/{account}/event_subscriptions/subscriptions")
        identities = [row.get("id") for row in rows]
        identity_valid = all(isinstance(value, str) and 1 <= len(value) <= 256 for value in identities)
        ids = {row["queue_id"] for row in found.values() if row is not None}
        related = [row for row in rows if isinstance(row.get("source"), dict) and isinstance(row.get("destination"), dict)
                   and (row["source"].get("type") == "email.sending" and row["source"].get("domain") in (DOMAIN, TMP_DOMAIN)
                        or row["destination"].get("queue_id") in ids)]
        subscription = {"inventory_complete": True, "identity_valid": identity_valid,
                        "identity_unique": identity_valid and len(set(identities)) == len(identities),
                        "related_count": len(related)}
        facts["subscription"] = subscription
        primary = [row for row in related if row["source"].get("domain") == DOMAIN]
        if len(primary) == 1:
            row, source, destination = primary[0], primary[0]["source"], primary[0]["destination"]
            events = row.get("events")
            subscription.update(name_match=row.get("name") == "amail-sending-lifecycle-staging", enabled=row.get("enabled") is True,
                source_type_match=source.get("type") == "email.sending", zone_match=source.get("zone_id") == ZONE,
                domain_match=source.get("domain") == DOMAIN,
                source_exact=source_match(source),
                destination_exact=found[QUEUE] is not None and destination == {"type": "queues.queue", "queue_id": found[QUEUE]["queue_id"]},
                events_match=isinstance(events, list) and len(events) == len(EVENTS.split(","))
                    and all(isinstance(event, str) for event in events) and set(events) == set(EVENTS.split(",")))
            extra = {key: value for key, value in source.items() if key not in {"type", "zone_id", "domain"}}
            subscription.update(extra_source_field_count=len(extra), extra_source_fields_all_null=all(value is None for value in extra.values()),
                                source_has_account_id="account_id" in source, source_account_match=source.get("account_id") == account,
                                source_has_zone_name="zone_name" in source)
            # Provider-owned schema labels only, never source values or prose.
            subscription["extra_source_fields"] = (sorted(extra) if len(extra) <= 4 and
                all(isinstance(key, str) and re.fullmatch(r"[a-z_][a-z0-9_]{0,47}", key) for key in extra)
                else "unavailable")
    except (ValueError, KeyError, TypeError, OSError, forwarding.ProvisionError) as error:
        facts["subscription"] = {"read_failure": failure_reason(error)}
    return facts


def source_configs() -> dict[str, dict]:
    """Require private capture-off source intent and exact staging dependencies."""
    selected = {}
    for folder, name, main in (("mail-ingress", INGRESS, "entry/email.mjs"),
                               ("mail-events", EVENTS_WORKER, "entry/queue.mjs")):
        path = ROOT / "legacy/workers" / folder / "wrangler.toml"
        with path.open("rb") as source:
            root = tomllib.load(source)
        value = config_realm(path, "staging")
        allowed = {"name", "workers_dev", "preview_urls", "vars", "services", "d1_databases",
                   "queues", "observability", "routes", "triggers", "logpush"}
        if (set(value) - allowed or root.get("main") != main or value.get("name") != name
                or value.get("workers_dev") is not False or value.get("preview_urls") is not False
                or value.get("routes", []) != [] or value.get("triggers", {"crons": []}) != {"crons": []}
                or value.get("logpush", False) is not False
                or not capture.capture_disabled(value.get("observability"))
                or value["observability"].get("logs", {}).get("invocation_logs") is not False
                or value["observability"].get("issues", {}).get("enabled") is not False):
            raise ValueError("adapter_source_unreviewed")
        selected[name] = value
    ingress, events = selected[INGRESS], selected[EVENTS_WORKER]
    api = config_realm(ROOT / "legacy/crates/mail-worker/wrangler.toml", "staging")
    if (ingress.get("services") != [{"binding": "MAIL_API", "service": "amail-mail-staging"}]
            or ingress.get("vars") != {"MAIL_API_ORIGIN": f"https://{DOMAIN}"}
            or events.get("d1_databases") != [{key: api["d1_databases"][0][key]
                                               for key in ("binding", "database_name", "database_id")}]
            or ingress.get("d1_databases") or ingress.get("queues") or events.get("services")
            or events.get("vars") != {"CF_ACCOUNT_ID": "07109e406d4e1ab7a0997dd399db6fd5",
                                       "CF_ZONE_ID": ZONE, "MAIL_DOMAIN": DOMAIN, "MAIL_TMP_DOMAIN": TMP_DOMAIN}
            or events.get("queues") != {"consumers": [{"queue": QUEUE, "max_batch_size": 10,
                "max_batch_timeout": 5, "max_retries": 5, "retry_delay": 120, "dead_letter_queue": DLQ}]}):
        raise ValueError("adapter_staging_resources_unreviewed")
    return selected


def expected_bindings(configs: dict[str, dict], script: str) -> dict:
    """Expose only ingress delegation/secret or lifecycle D1 plus exact vars."""
    value = configs[script]
    expected = {key: ("plain_text", text) for key, text in value["vars"].items()}
    if script == INGRESS:
        expected.update({"MAIL_API": ("service", value["services"][0]["service"]),
                         "INGRESS_SECRET": ("secret_text", None)})
    elif script == EVENTS_WORKER:
        expected["MAIL_DB"] = ("d1", value["d1_databases"][0]["database_id"])
    else:
        raise ValueError("adapter_script_unreviewed")
    return expected


def bindings_match(value: dict, version: str, expected: dict) -> bool:
    """Supplement the shared exact binding matcher with exact service target."""
    if not _bindings_match(value, version, expected):
        return False
    rows = value["resources"]["bindings"]
    rows = rows["result"] if isinstance(rows, dict) else rows
    return all(row.get("service") == expected[row["name"]][1]
               and row.get("entrypoint") is None and row.get("environment") in (None, "production")
               for row in rows if row.get("type") == "service")


def serving(account: str, token: str, pins: dict[str, str]) -> dict:
    """Select one exact 100-percent version and retain deployment identity."""
    result = {}
    for script, version in pins.items():
        pin = serving_deployment(capture.readback(account, token, script, "deployments?per_page=1&page=1"))
        if pin is None or pin[1] != version:
            raise ValueError("adapter_serving_unverified")
        result[script] = pin
    return result


def private_surfaces(account: str, token: str, names: set[str] | None = None, *,
                     custom_only: tuple[str, str] | None = None) -> None:
    """Exclude adapter workers.dev, previews, custom domains and all zone routes."""
    names = {INGRESS, EVENTS_WORKER} if names is None else names
    if any(row["service"] in names for row in isolation.worker_domains(account, token)):
        raise ValueError("adapter_public_surface_unverified")
    zones = isolation.inventory(token, f"/zones?account.id={account}&type=full,partial,secondary,internal")
    if not zones or len(zones) > 20:
        raise ValueError("adapter_zones_unverified")
    reserved = names if custom_only is None else names | {custom_only[0]}
    for zone in zones:
        if not isinstance(zone.get("account"), dict) or zone["account"].get("id") != account:
            raise ValueError("adapter_zones_unverified")
        payload = isolation.envelope(token, f"/zones/{zone['id']}/workers/routes")
        rows = payload.get("result")
        if (not isinstance(rows, list) or len(rows) > 1000 or payload.get("result_info") not in (None, {})
                or not all(isinstance(row, dict) and isinstance(row.get("id"), str)
                    and ACCOUNT.fullmatch(row["id"]) and isinstance(row.get("pattern"), str)
                    and (row.get("script") is None or isinstance(row["script"], str)) for row in rows)
                or len({row["id"] for row in rows}) != len(rows)
                or any(row.get("script") in reserved for row in rows)):
            raise ValueError("adapter_public_surface_unverified")
        if custom_only is not None and any(fnmatchcase(
                custom_only[1], row["pattern"].removeprefix("https://").removeprefix("http://").split("/", 1)[0],
        ) for row in rows):
            raise ValueError("adapter_public_domain_shadowed")


def lifecycle_snapshot(account: str, token: str, *, realm: str = "staging", temporary: bool = True) -> dict:
    """Require one exact consumer and one subscription per reviewed mail domain.

    Queue consumer API milliseconds correspond to TOML batch timeout seconds.
    Subscription inventory is account-wide and page-complete: an extra delivery
    path for the staging domain or either selected queue is not silently adopted.
    https://developers.cloudflare.com/api/resources/queues/subresources/consumers/
    https://developers.cloudflare.com/api/resources/queues/subresources/subscriptions/methods/list/
    """
    if realm not in ("staging", "production"):
        raise ValueError("adapter_coordinates_unverified")
    suffix = "-staging" if realm == "staging" else ""
    queue_name, dlq_name = f"amail-sending-events{suffix}", f"amail-sending-events-dlq{suffix}"
    worker_name = f"amail-events{suffix}"
    domain, tmp_domain = f"mail{suffix}.moesegfault.dev", f"tmpaddr{suffix}.moesegfault.dev"
    catalog = queues.inventory(account, token)
    found = {name: queues.exact_queue(catalog, name) for name in (queue_name, dlq_name)}
    if any(row is None for row in found.values()):
        raise ValueError("adapter_queue_missing")
    details = {}
    for name, row in found.items():
        detail = queues.request(account, token, f"queues/{row['queue_id']}").get("result")
        if (not isinstance(detail, dict) or detail.get("queue_name") != name
                or detail.get("queue_id") != row["queue_id"]):
            raise ValueError("adapter_queue_unverified")
        for field in ("consumers", "producers"):
            items = detail.get(field)
            if (not isinstance(items, list) or type(detail.get(f"{field}_total_count")) is not int
                    or detail[f"{field}_total_count"] != len(items)):
                raise ValueError("adapter_queue_ownership_unverified")
        if detail["producers"] or (name == dlq_name and detail["consumers"]):
            raise ValueError("adapter_queue_ownership_unverified")
        if name == queue_name:
            consumers = detail["consumers"]
            if len(consumers) != 1 or not isinstance(consumers[0], dict):
                raise ValueError("adapter_consumer_unverified")
            consumer = consumers[0]
            settings = consumer.get("settings")
            if (consumer.get("type") != "worker" or consumer.get("script_name") != worker_name
                    or consumer.get("dead_letter_queue") != dlq_name or not isinstance(settings, dict)
                    or any(type(settings.get(key)) is not int or settings[key] != value for key, value in
                           {"batch_size": 10, "max_wait_time_ms": 5000, "max_retries": 5, "retry_delay": 120}.items())
                    or settings.get("max_concurrency") is not None):
                raise ValueError("adapter_consumer_unverified")
        details[name] = {key: detail[key] for key in ("queue_id", "queue_name", "consumers", "producers")}
    subscriptions = forwarding.pages(forwarding.Client(token=token, account=account),
                                     f"/accounts/{account}/event_subscriptions/subscriptions")
    seen = set()
    related = []
    for row in subscriptions:
        identity, source, destination = row.get("id"), row.get("source"), row.get("destination")
        if (not isinstance(identity, str) or not 1 <= len(identity) <= 256 or identity in seen
                or not isinstance(source, dict) or not isinstance(destination, dict)):
            raise ValueError("adapter_subscription_unverified")
        seen.add(identity)
        if (source.get("type") == "email.sending" and source.get("domain") in (domain, tmp_domain)
                or destination.get("queue_id") in {row["queue_id"] for row in found.values()}):
            related.append(row)
    contracts = [(domain, f"amail-sending-lifecycle{suffix}")]
    if temporary:
        contracts.append((tmp_domain, f"amail-tmpaddr-lifecycle{suffix}"))
    if len(related) != len(contracts):
        raise ValueError("adapter_subscription_unverified")
    selected = {}
    for selected_domain, name in contracts:
        matches = [row for row in related if row.get("name") == name]
        if len(matches) != 1:
            raise ValueError("adapter_subscription_unverified")
        subscription = matches[0]
        if (subscription.get("enabled") is not True or not source_match(subscription["source"], selected_domain)
                or subscription["destination"] != {"type": "queues.queue", "queue_id": found[queue_name]["queue_id"]}
                or not isinstance(subscription.get("events"), list)
                or sorted(subscription["events"]) != sorted(EVENTS.split(","))):
            raise ValueError("adapter_subscription_unverified")
        selected[selected_domain] = subscription
    snapshot = {"queues": details, "subscription": selected[domain]}
    if temporary:
        snapshot["temporary_subscription"] = selected[tmp_domain]
    return snapshot


def verify(ingress_version: str, events_version: str) -> dict:
    """Bracket immutable adapters and non-versioned graph with exact serving pins."""
    configs = source_configs()
    account, token = os.getenv("CLOUDFLARE_ACCOUNT_ID", ""), os.getenv("CLOUDFLARE_API_TOKEN", "")
    pins = {INGRESS: ingress_version, EVENTS_WORKER: events_version}
    if (ACCOUNT.fullmatch(account) is None or not token
            or account != configs[EVENTS_WORKER]["vars"]["CF_ACCOUNT_ID"]
            or any(UUID.fullmatch(value) is None for value in pins.values())):
        raise ValueError("adapter_coordinates_unverified")
    before = serving(account, token, pins)
    first = lifecycle_snapshot(account, token)
    for script, version in pins.items():
        value = capture.readback(account, token, script, f"versions/{version}")
        if (not bindings_match(value, version, expected_bindings(configs, script))
                or not entry_surface_match(value, version, "email" if script == INGRESS else "queue")):
            raise ValueError("adapter_capabilities_unverified")
        settings = capture.readback(account, token, script, "settings")
        legacy = capture.readback(account, token, script, "script-settings")
        worker = capture.worker_readback(account, token, script)
        subdomain = capture.readback(account, token, script, "subdomain")
        if (not capture.effective_api_settings(worker, script, settings, legacy)
                or not isinstance(subdomain, dict) or subdomain.get("enabled") is not False
                or subdomain.get("previews_enabled") is not False
                or not schedules_match(capture.readback(account, token, script, "schedules"))):
            raise ValueError("adapter_capture_or_surface_unverified")
    private_surfaces(account, token)
    if lifecycle_snapshot(account, token) != first or serving(account, token, pins) != before:
        raise ValueError("adapter_graph_changed")
    return before


def main() -> int:
    """Print only a fixed result; provider bodies never reach public CI output."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-only", action="store_true")
    parser.add_argument("--diagnostic", action="store_true")
    parser.add_argument("--ingress-version", default=os.getenv("AMAIL_EXPECTED_INGRESS_VERSION", ""))
    parser.add_argument("--events-version", default=os.getenv("AMAIL_EXPECTED_EVENTS_VERSION", ""))
    args = parser.parse_args()
    try:
        source_configs() if args.source_only else verify(args.ingress_version, args.events_version)
    except (ValueError, KeyError, TypeError, OSError, forwarding.ProvisionError) as error:
        print("staging_adapters=UNVERIFIED")
        if args.diagnostic:
            print(json.dumps({"reason": failure_reason(error), "facts": diagnostic_facts(
                os.getenv("CLOUDFLARE_ACCOUNT_ID", ""), os.getenv("CLOUDFLARE_API_TOKEN", ""))}, sort_keys=True))
        return 1
    print("staging_adapters=source_checked" if args.source_only else "staging_adapters=exact_selected_graph")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
