"""Package immutable JavaScript Worker bundles and their complete deployment config."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "workers" / "ts"
DEPLOYMENT = ROOT / "workers" / "deployment"
OUTPUT = ROOT / ".temp" / "ci" / "rewrite" / "workers"
ROLES = ("api", "maintenance", "ingress", "events", "trace-sink", "role-monitor", "identity-test-inbox")
SCHEMAS = ("mail-migrations", "role-monitor-migrations")
MAX_BYTES = 32 * 1024 * 1024


def provenance() -> dict[str, str]:
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return {"source_sha": head, "kind": "local"}
    sha, run, attempt = (os.environ[key] for key in ("GITHUB_SHA", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"))
    if sha != head or re.fullmatch(r"[a-f0-9]{40}", sha) is None:
        raise ValueError("artifact source checkout does not match CI")
    if any(re.fullmatch(r"[1-9][0-9]{0,19}", field) is None for field in (run, attempt)):
        raise ValueError("artifact run identity is invalid")
    return {"source_sha": sha, "run_id": run, "run_attempt": attempt, "kind": "hosted"}


def safe_read(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError(f"not a bounded regular file: {path}")
    return path.read_bytes()


def config_paths(plan: dict[str, Any]) -> set[str]:
    return {db["migrations_dir"] for db in plan.get("d1_databases", []) if "migrations_dir" in db}


def render(path: Path, role: str) -> bytes:
    plan = tomllib.loads(safe_read(path).decode())
    if plan["main"] != f"../ts/dist/{role}.mjs" or plan["no_bundle"] is not True or "build" in plan:
        raise ValueError(f"Worker is not prebundled: {role}")
    for env in [plan, *plan.get("env", {}).values()]:
        if not config_paths(env).issubset(SCHEMAS):
            raise ValueError(f"Worker migration path is not packaged: {role}")
    plan["main"] = f"{role}.mjs"
    return (json.dumps(plan, sort_keys=True, indent=2) + "\n").encode()


def migration_paths() -> list[Path]:
    names = [path.relative_to(DEPLOYMENT) for schema in SCHEMAS
             for path in sorted((DEPLOYMENT / schema).glob("*.sql"))]
    if not all(any(path.parent.name == schema for path in names) for schema in SCHEMAS):
        raise ValueError("missing migration history")
    return names


def required_paths() -> set[Path]:
    return {Path(f"{role}.{ext}") for role in ROLES for ext in ("mjs", "json")} | set(migration_paths())


def inventory(folder: Path) -> dict[str, str]:
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("Worker artifact directory missing")
    manifest = folder / "manifest.json"
    files: set[Path] = set()
    for item in folder.rglob("*"):
        if item.is_symlink() or not (item.is_dir() or item.is_file()):
            raise ValueError(f"Worker artifact contains a non-regular path: {item}")
        if item.is_file() and item != manifest:
            files.add(item.relative_to(folder))
    if files != required_paths():
        raise ValueError("Worker artifact file set differs from its required runtime closure")
    result: dict[str, str] = {}
    total = 0
    for path in sorted(files):
        data = safe_read(folder / path)
        total += len(data)
        if not data or total > MAX_BYTES:
            raise ValueError("Worker artifact is empty or oversized")
        result[path.as_posix()] = hashlib.sha256(data).hexdigest()
    return result


def create(folder: Path, dist: Path) -> None:
    if {path.name for path in dist.iterdir()} != {f"{role}.mjs" for role in ROLES}:
        raise ValueError("expected exactly seven stand-alone Worker bundles")
    identity = provenance()
    folder.mkdir(parents=True, exist_ok=False)
    try:
        for role in ROLES:
            (folder / f"{role}.mjs").write_bytes(safe_read(dist / f"{role}.mjs"))
            (folder / f"{role}.json").write_bytes(render(DEPLOYMENT / f"{role}.toml", role))
        for path in migration_paths():
            target = folder / path
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(safe_read(DEPLOYMENT / path))
        value = {"schema": "amail-ts-worker-artifact/v1", "producer": identity, "files": inventory(folder)}
        (folder / "manifest.json").write_text(json.dumps(value, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    except BaseException:
        shutil.rmtree(folder)
        raise


def verify(folder: Path, *, producer: dict[str, str] | None = None) -> None:
    """Verify the same-run artifact, or a separately admitted immutable producer."""
    value = {"schema": "amail-ts-worker-artifact/v1", "producer": producer or provenance(), "files": inventory(folder)}
    if json.loads(safe_read(folder / "manifest.json")) != value:
        raise ValueError("Worker artifact manifest differs from the tested bytes or producer")
    for role in ROLES:
        if safe_read(folder / f"{role}.json") != render(DEPLOYMENT / f"{role}.toml", role):
            raise ValueError(f"Worker deployment config drift: {role}")
    for path in migration_paths():
        if safe_read(folder / path) != safe_read(DEPLOYMENT / path):
            raise ValueError(f"Worker migration drift: {path}")


def preflight(folder: Path) -> None:
    """Have pinned Wrangler resolve bindings and confirm it uses the exact tested module."""
    folder = folder.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="worker-preflight-", dir=folder.parent) as directory:
        for role in ROLES:
            realms = ((),) if role == "identity-test-inbox" else ((), ("--env", "staging"))
            for flags in realms:
                with tempfile.TemporaryDirectory(dir=directory) as output:
                    subprocess.run(
                        ["pnpm", "exec", "wrangler", "deploy", "--dry-run", "--config",
                         str(folder / f"{role}.json"), "--outdir", output, *flags],
                        cwd=PROJECT, timeout=60, check=True,
                        env=os.environ | {"WRANGLER_SEND_METRICS": "false"},
                    )
                    candidates = list(Path(output).glob("*.mjs"))
                    if len(candidates) != 1 or safe_read(candidates[0]) != safe_read(folder / f"{role}.mjs"):
                        raise ValueError(f"Wrangler changed the already tested bundle: {role}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("create", "verify", "preflight"))
    parser.add_argument("--artifact", type=Path, default=OUTPUT)
    parser.add_argument("--dist", type=Path, default=PROJECT / "dist")
    args = parser.parse_args()
    if args.operation == "create":
        create(args.artifact, args.dist)
    verify(args.artifact)
    if args.operation == "preflight":
        preflight(args.artifact)
    print(f"PASS verified {len(ROLES)} Worker bundles and deployment config")


if __name__ == "__main__":
    main()
