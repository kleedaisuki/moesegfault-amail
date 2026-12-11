"""Verify production serves the separately admitted TypeScript Worker runtime."""

from __future__ import annotations

import argparse
import base64
from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib
from typing import Any

from select_runtime import ROOT

sys.path.insert(0, str(ROOT))
from infra.rewrite.staging import ACCOUNT, SCOPES, Cloudflare, Pin, pin, uuid


RECEIPT = ROOT / "infra/release/typescript-production.json"
PLAN = ROOT / "infra/release/typescript-production-plan.json"
LEASE_RECEIPT = ROOT / "infra/release/typescript-production-receipt-v0.5.0.json"
LEASE_PLAN = ROOT / "infra/release/typescript-production-upgrade-v0.5.0.json"
PRODUCT_RECEIPT = ROOT / "infra/release/typescript-production-receipt-v0.5.1.json"
PRODUCT_PLAN = ROOT / "infra/release/typescript-production-product-patch-v0.5.1.json"
RUNTIME = ("workers/ts", "workers/deployment")
SHA = re.compile("[0-9a-f]{40}")
DIGEST = re.compile("[0-9a-f]{64}")


@dataclass(frozen=True)
class Worker:
    live: Pin
    module_sha256: str


def script_names(root: Path) -> dict[str, str]:
    # The independent role monitor and stage-only Identity inbox are not Mail.
    return {role: tomllib.loads((root / f"workers/deployment/{role}.toml").read_text(
        encoding="utf-8"))["name"] for role in SCOPES["mail"]}


def admit(path: Path, scripts: dict[str, str]) -> tuple[str, dict[str, Worker]]:
    if not path.exists():
        raise ValueError("no separately admitted production TypeScript receipt")
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 16_384:
        raise ValueError("invalid production TypeScript receipt")
    receipt = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(receipt, dict) or set(receipt) != {"schema", "realm", "source_sha", "workers"}:
        raise ValueError("invalid production TypeScript receipt")
    source, workers = receipt.get("source_sha"), receipt.get("workers")
    if (receipt["schema"] != "amail-typescript-production/v1" or receipt["realm"] != "production"
            or not isinstance(source, str) or not SHA.fullmatch(source)
            or not isinstance(workers, dict) or workers.keys() != scripts.keys()):
        raise ValueError("production TypeScript receipt does not cover the runtime")
    admitted: dict[str, Worker] = {}
    for role, row in workers.items():
        if (not isinstance(row, dict) or set(row) != {"script", "deployment_id", "version_id", "module_sha256"}
                or row["script"] != scripts[role] or not isinstance(row["module_sha256"], str)
                or not DIGEST.fullmatch(row["module_sha256"])):
            raise ValueError(f"invalid production TypeScript coordinates: {role}")
        admitted[role] = Worker(Pin(uuid(row["deployment_id"]), uuid(row["version_id"])), row["module_sha256"])
    return source, admitted


def require_source_match(root: Path, source: str, release: str) -> None:
    if not SHA.fullmatch(release):
        raise ValueError("invalid release source")
    for args in (("merge-base", "--is-ancestor", source, release),
                 ("merge-base", "--is-ancestor", release, "HEAD"),
                 ("diff", "--quiet", source, release, "--", *RUNTIME),
                 ("diff", "--quiet", release, "--", *RUNTIME)):
        if subprocess.run(["git", *args], cwd=root, check=False, timeout=30).returncode != 0:
            raise ValueError("released TypeScript closure differs from the admitted production source")


def require_planned_bytes(path: Path, source: str, scripts: dict[str, str], workers: dict[str, Worker]) -> None:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024:
        raise ValueError("no reviewed offline TypeScript production plan")
    plan = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(plan, dict) or plan.get("schema") != "amail-typescript-production-plan/v1"
            or plan.get("realm") != "production" or plan.get("writes") is not False
            or plan.get("requires_fresh_production_observation") is not True
            or not isinstance(plan.get("candidate"), dict) or plan["candidate"].get("source_sha") != source
            or not isinstance(plan.get("workers"), dict) or set(plan["workers"]) != set(scripts) | {"role-monitor"}):
        raise ValueError("production receipt does not identify the planned TypeScript candidate")
    for role, worker in workers.items():
        row = plan["workers"][role]
        if (not isinstance(row, dict) or row.get("script") != scripts[role]
                or row.get("module_sha256") != worker.module_sha256):
            raise ValueError(f"production receipt module differs from the planned candidate: {role}")


def module_digest(version: dict[str, Any], expected_id: str, expected_module: str) -> str:
    modules = version.get("modules")
    if (version.get("id") != expected_id or version.get("main_module") != expected_module
            or not isinstance(modules, list) or len(modules) != 1 or not isinstance(modules[0], dict)):
        raise ValueError("production TypeScript module shape differs from admission")
    module = modules[0]
    if (module.get("name") != expected_module
            or module.get("content_type") not in ("application/javascript+module", "text/javascript+module")
            or not isinstance(module.get("content_base64"), str)):
        raise ValueError("production TypeScript module metadata differs from admission")
    return hashlib.sha256(base64.b64decode(module["content_base64"], validate=True)).hexdigest()


def verify_live(scripts: dict[str, str], workers: dict[str, Worker],
                read: Callable[[str], dict[str, Any]]) -> None:
    for role, script in scripts.items():
        worker = workers[role]
        current = read(f"workers/scripts/{script}/deployments?per_page=1&page=1")
        if pin(current) != worker.live:
            raise ValueError(f"production TypeScript deployment differs from admission: {role}")
        version = read(f"workers/workers/{script}/versions/{worker.live.version_id}?include=modules")
        if module_digest(version, worker.live.version_id, f"{role}.mjs") != worker.module_sha256:
            raise ValueError(f"production TypeScript module bytes differ from admission: {role}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    lane = parser.add_mutually_exclusive_group()
    lane.add_argument("--lease-upgrade", action="store_true", help="use the separately admitted v0.5.0 production receipt")
    lane.add_argument("--product-patch", action="store_true", help="use the separately admitted v0.5.1 production receipt")
    args = parser.parse_args()
    if args.product_patch:
        receipt, plan = PRODUCT_RECEIPT, PRODUCT_PLAN
    elif args.lease_upgrade:
        receipt, plan = LEASE_RECEIPT, LEASE_PLAN
    else:
        receipt, plan = RECEIPT, PLAN
    try:
        scripts = script_names(ROOT)
        source, workers = admit(receipt, scripts)
        require_planned_bytes(plan, source, scripts, workers)
        require_source_match(ROOT, source, os.environ.get("RELEASE_SOURCE_SHA", ""))
        token = os.environ.get("CLOUDFLARE_API_TOKEN", "")
        if os.environ.get("CLOUDFLARE_ACCOUNT_ID") != ACCOUNT or not token:
            raise ValueError("production Cloudflare read credentials are unavailable")
        verify_live(scripts, workers, Cloudflare(token).request)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"Release blocked: {error}", file=sys.stderr)
        return 1
    print(f"Production serves the exact admitted TypeScript Worker bytes from {source}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
