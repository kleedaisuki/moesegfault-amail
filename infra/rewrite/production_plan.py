"""Render an offline production rollout plan from the original checked artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .staging import (
    HANDLERS,
    PERIPHERAL_MANIFEST_SHA256,
    PERIPHERAL_PRODUCER,
    RUST_WINDOWS_SHA256,
    SCOPES,
    WITNESS_LEGACY_MIME,
    WITNESS_LEGACY_REGEX,
    WITNESS_MANIFEST_SHA256,
    WITNESS_PRODUCER,
    WITNESS_RECEIPT_SHA256,
    WITNESS_WINDOWS_SHA256,
    uuid,
)
from .worker_artifact import ROOT, safe_read, verify


@dataclass(frozen=True)
class Evidence:
    run_id: str
    artifact_id: str
    sha256: str

    def checked_bytes(self, file: Path) -> bytes:
        raw = safe_read(file)
        if len(raw) > 64 * 1024 or hashlib.sha256(raw).hexdigest() != self.sha256:
            raise ValueError(f"artifact {self.artifact_id}: pinned evidence differs")
        return raw


CANDIDATE_SOURCE = WITNESS_PRODUCER
STAGED = Evidence(WITNESS_PRODUCER["run_id"], "15424222670", WITNESS_MANIFEST_SHA256)
CANDIDATE = STAGED
DEPLOYMENT = Evidence(WITNESS_PRODUCER["run_id"], "15425481081", WITNESS_RECEIPT_SHA256)
ROLE_MONITOR = Evidence("46451952622", "15394587452",
                        "b5363a0ade5229bbb42e6806160fe80374ffc092e81d8fc8a30a4da524619e16")
MONITOR_BUNDLE = Evidence(PERIPHERAL_PRODUCER["run_id"], "15393415259", PERIPHERAL_MANIFEST_SHA256)
MONITOR_SOURCE = "44cf9c6035126665a160b18182bdbfeb260aacc0"
INBOUND = Evidence("46516711534", "15425598982",
                   "bff9e16a42e67ad480ecd22134d04dd5730dc3a1314cd823923945e564bd22a9")
RUST_INBOUND = Evidence("46517585174", "15425834383",
                        "4321f26f2b1422b3cf31e0af693609b01318723447966caf1bd1d437b9e86cea")
INBOUND_OUTCOME = "native_pkce_smtp_zip_search_delete_and_cleanup_verified"
OUTBOUND = Evidence("46519356152", "15427480537",
                    "a5ad43cfcdde72ea0fa9b43a5323462d543f07916889d44d6de96222471adabb")
RUNTIME_PATHS = ("workers/ts", "workers/deployment", ":(exclude)workers/ts/README.md")
LEGACY = ROOT / "legacy"
LEGACY_CONFIG = {
    "api": LEGACY / "crates/mail-worker/wrangler.toml",
    "maintenance": LEGACY / "crates/mail-worker/wrangler-maintenance.toml",
    "ingress": LEGACY / "workers/mail-ingress/wrangler.toml",
    "events": LEGACY / "workers/mail-events/wrangler.toml",
    "trace-sink": LEGACY / "workers/trace-sink/wrangler.toml",
    "role-monitor": LEGACY / "workers/role-monitor/wrangler.toml",
}
LEGACY_MIGRATIONS = {
    "mail-migrations": LEGACY / "crates/mail-worker/migrations",
    "role-monitor-migrations": LEGACY / "workers/role-monitor/migrations",
}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def runtime_lineage() -> None:
    staged = WITNESS_PRODUCER["source_sha"]
    candidate = CANDIDATE_SOURCE["source_sha"]
    for args in (("merge-base", "--is-ancestor", staged, candidate),
                 ("merge-base", "--is-ancestor", candidate, "HEAD"),
                 ("diff", "--quiet", staged, candidate, "--", *RUNTIME_PATHS),
                 ("diff", "--quiet", candidate, "--", *RUNTIME_PATHS)):
        subprocess.run(["git", *args], cwd=ROOT, timeout=30, check=True)


def staging_pins(file: Path, proof: Evidence, *, role_monitor: bool = False) -> dict[str, dict[str, str]]:
    lines = proof.checked_bytes(file).splitlines()
    require(0 < len(lines) <= 100, "invalid staging journal")
    row = json.loads(lines[-1])
    identity = ({"kind": "hosted", "run_id": ROLE_MONITOR.run_id, "run_attempt": "1",
                 "source_sha": MONITOR_SOURCE, "artifact_run_id": MONITOR_BUNDLE.run_id,
                 "artifact_source_sha": PERIPHERAL_PRODUCER["source_sha"]} if role_monitor else WITNESS_PRODUCER)
    roles = SCOPES["role-monitor" if role_monitor else "mail"]
    require(isinstance(row, dict) and row.get("schema") == "amail-ts-staging/v1"
            and row.get("event") == "deployment_verified" and row.get("realm") == "staging"
            and row.get("manifest_sha256") == (MONITOR_BUNDLE if role_monitor else STAGED).sha256
            and all(row.get(k) == v for k, v in identity.items())
            and isinstance(row.get("roles"), dict) and set(row["roles"]) == set(roles),
            "staging deployment does not attest these modules")
    return {role: {field: uuid(row["roles"][role][field]) for field in ("deployment_id", "version_id")}
            for role in roles}


def mail_witness(file: Path, proof: Evidence, kind: str, mailbox: str, outcome: str,
                 *, executable: str = WITNESS_WINDOWS_SHA256) -> None:
    expected = {
        "schema": f"amail-rewrite-staging-{kind}/v1", "run_id": proof.run_id, "binary_sha256": executable,
        "mailbox_kind": mailbox, "outcome": outcome,
    }
    if kind == "inbound" and WITNESS_LEGACY_MIME:
        expected["mime_fixture"] = "archived_rust_header_values"
    if kind == "inbound" and WITNESS_LEGACY_REGEX:
        expected["regex_fixture"] = "archived_rust_counted_and_scalar_search"
    require(json.loads(proof.checked_bytes(file)) == expected,
            f"staging {kind} acceptance does not cover the expected binary and journey")


def bundle(proof: Evidence, source: dict[str, str]) -> dict[str, str]:
    return source | {"artifact_id": proof.artifact_id, "manifest_sha256": proof.sha256}


def root_configuration(plan: dict[str, Any], migration_dir: str | None = None) -> dict[str, Any]:
    result = {k: v for k, v in plan.items() if k not in {"main", "no_bundle", "env"}}
    if migration_dir is not None and "d1_databases" in result:
        result["d1_databases"] = [
            db | {"migrations_dir": migration_dir} if db.get("migrations_dir") == "migrations" else db
            for db in result["d1_databases"]
        ]
    return result


def deployment_plan(
    folder: Path, sums: dict[str, str], *, mail_tail: tuple[str, ...] = (),
) -> tuple[dict[str, Any], dict[str, str]]:
    roles: dict[str, Any] = {}
    for role, path in LEGACY_CONFIG.items():
        manifest = json.loads(safe_read(folder / f"{role}.json"))
        config = root_configuration(manifest)
        reference = tomllib.loads(safe_read(path).decode())
        legacy = root_configuration(reference, "role-monitor-migrations" if role == "role-monitor" else "mail-migrations")
        require(config == legacy, f"{role}: production config differs from the archived runtime")
        roles[role] = {
            "script": config["name"], "event_handlers": list(HANDLERS[role]), "module": manifest["main"],
            "module_sha256": sums[manifest["main"]], "config_sha256": sums[f"{role}.json"],
            "compatibility_date": config["compatibility_date"], "crons": config.get("triggers", {}).get("crons", []),
        }
    require(len({entry["script"] for entry in roles.values()}) == len(roles), "production script name is ambiguous")
    migrations: dict[str, str] = {}
    for scope, directory in LEGACY_MIGRATIONS.items():
        original = {f"{scope}/{path.name}": hashlib.sha256(safe_read(path)).hexdigest()
                    for path in sorted(directory.glob("*.sql"))}
        if scope == "mail-migrations":
            for name in mail_tail:
                key = f"{scope}/{name}"
                require(key not in original, f"{scope}: migration tail overlaps historical prefix")
                original[key] = hashlib.sha256(safe_read(ROOT / "workers/deployment" / key)).hexdigest()
        require(bool(original) and original == {k: v for k, v in sums.items() if k.startswith(scope + "/")},
                f"{scope}: migration history differs from the reviewed prefix and tail")
        migrations.update(original)
    return roles, migrations


def monitor_witness(folder: Path, current: dict[str, str]) -> dict[str, str]:
    """Retain the independent monitor proof only when every relevant byte agrees."""
    artifact = json.loads(MONITOR_BUNDLE.checked_bytes(folder / "manifest.json"))
    verify(folder, producer=PERIPHERAL_PRODUCER)

    def files(inventory: dict[str, str]) -> dict[str, str]:
        return {k: value for k, value in inventory.items()
                if k in {"role-monitor.mjs", "role-monitor.json"} or k.startswith("role-monitor-migrations/")}
    require(files(current) == files(artifact["files"]), "role monitor runtime differs from its retained staging proof")
    return bundle(MONITOR_BUNDLE, PERIPHERAL_PRODUCER)


def build(candidate: Path, staged: Path, deployment: Path, monitor: Path, inbound: Path, outbound: Path,
          *, rust_inbound: Path, monitor_bundle: Path | None = None) -> dict[str, Any]:
    runtime_lineage()
    current = json.loads(CANDIDATE.checked_bytes(candidate / "manifest.json"))
    previous = json.loads(STAGED.checked_bytes(staged / "manifest.json"))
    verify(candidate, producer=CANDIDATE_SOURCE)
    verify(staged, producer=WITNESS_PRODUCER)
    require(current["files"] == previous["files"], "checked candidate differs from the staging bundle")
    independent: dict[str, Any] = {}
    if MONITOR_BUNDLE != STAGED:
        require(monitor_bundle is not None, "missing independent role monitor staging artifact")
        assert monitor_bundle is not None
        independent["role_monitor_bundle"] = monitor_witness(monitor_bundle, current["files"])
    pins = staging_pins(deployment, DEPLOYMENT) | staging_pins(monitor, ROLE_MONITOR, role_monitor=True)
    mail_witness(inbound, INBOUND, "inbound", "tmpaddr", INBOUND_OUTCOME)
    mail_witness(rust_inbound, RUST_INBOUND, "inbound", "tmpaddr", INBOUND_OUTCOME, executable=RUST_WINDOWS_SHA256)
    mail_witness(outbound, OUTBOUND, "outbound", "managed_permanent",
                 "native_pkce_one_provider_acceptance_idempotent_replay_feedback_self_delivery_and_cleanup_verified")
    roles, migrations = deployment_plan(candidate, current["files"])
    return {
        "schema": "amail-typescript-production-plan/v1", "realm": "production", "writes": False,
        "candidate": bundle(CANDIDATE, CANDIDATE_SOURCE),
        "staging": {"bundle": bundle(STAGED, WITNESS_PRODUCER), "mail_deployment": asdict(DEPLOYMENT),
                    "role_monitor_deployment": asdict(ROLE_MONITOR), "verified_serving": pins,
                    "inbound": asdict(INBOUND), "outbound": asdict(OUTBOUND), "windows_sha256": WITNESS_WINDOWS_SHA256,
                    "rust_reference": {"inbound": asdict(RUST_INBOUND), "windows_sha256": RUST_WINDOWS_SHA256},
                    **independent},
        "workers": roles, "migration_history": migrations,
        "mail_activation_order": list(SCOPES["mail"]), "independent_production": ["role-monitor"],
        "staging_only": ["identity-test-inbox"],
        "requires_fresh_production_observation": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("candidate", "staged", "deployment", "monitor", "inbound", "outbound", "rust-inbound"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--monitor-bundle", type=Path)
    args = parser.parse_args()
    try:
        result = build(args.candidate, args.staged, args.deployment, args.monitor, args.inbound, args.outbound,
                       rust_inbound=args.rust_inbound, monitor_bundle=args.monitor_bundle)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"Production plan not prepared: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
