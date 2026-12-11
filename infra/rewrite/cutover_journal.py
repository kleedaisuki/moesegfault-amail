"""Validate production cutover evidence without querying or mutating providers."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Literal

from .staging import SCOPES, uuid

MAX_BYTES = 262_144
MAX_RECORDS = 256
SCHEMA = "amail-typescript-production-journal/v1"
ROLES = SCOPES["mail"]
COMMON = {"schema", "realm", "run_id", "source_sha", "event"}
HEX = re.compile(r"[0-9a-f]{64}")
SHA = re.compile(r"[0-9a-f]{40}")
RUN = re.compile(r"[1-9][0-9]{0,19}")
Evidence = Literal["no_writes", "verified", "unresolved"]
Record = tuple[str, dict[str, Any]]


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(f"production journal {message}")


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value = dict(pairs)
    require(len(value) == len(pairs), "has duplicate fields")
    return value


def records(file: Path, run_id: str, source_sha: str | None) -> list[Record]:
    require(RUN.fullmatch(run_id) is not None, "expected run is invalid")
    require(not file.is_symlink() and file.is_file(), "is not a regular file")
    with file.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    require(0 < len(raw) <= MAX_BYTES and raw.endswith(b"\n"), "is missing, truncated or oversized")
    lines = raw.splitlines()
    require(len(lines) <= MAX_RECORDS, "contains too many records")
    result: list[Record] = []
    for line in lines:
        row = json.loads(line.decode("utf-8"), object_pairs_hook=unique_object)
        require(isinstance(row, dict) and COMMON <= row.keys(), "record is incomplete")
        if source_sha is None:
            source_sha = row["source_sha"]
        require(isinstance(source_sha, str) and SHA.fullmatch(source_sha) is not None
                and row["schema"] == SCHEMA and row["realm"] == "production"
                and row["run_id"] == run_id and row["source_sha"] == source_sha
                and isinstance(row["event"], str), "identity does not match")
        result.append((row["event"], {key: value for key, value in row.items() if key not in COMMON}))
    return result


def fields(record: Record, event: str, *keys: str) -> dict[str, Any]:
    name, facts = record
    require(name == event and facts.keys() == set(keys), f"has invalid {event} record")
    return facts


def role_pins(value: object) -> dict[str, tuple[str, str]]:
    require(isinstance(value, dict) and value.keys() == set(ROLES), "has invalid role pins")
    assert isinstance(value, dict)
    pins: dict[str, tuple[str, str]] = {}
    for role, pin in value.items():
        require(isinstance(pin, dict) and pin.keys() == {"deployment_id", "version_id"}, "has invalid role pin")
        pins[role] = uuid(pin["deployment_id"]), uuid(pin["version_id"])
    return pins


def predecessor(record: Record) -> tuple[str, dict[str, tuple[str, str]]]:
    facts = fields(record, "predecessor", "checksum", "graph_sha256", "roles")
    for key in ("checksum", "graph_sha256"):
        require(isinstance(facts[key], str) and HEX.fullmatch(facts[key]) is not None, "has invalid predecessor digest")
    return facts["checksum"], role_pins(facts["roles"])


def inspect_evidence(file: Path, run_id: str, source_sha: str) -> str:
    """Return the digest only for the exact completed read-only inspection."""
    journal = records(file, run_id, source_sha)
    require(len(journal) == 2, "does not contain a completed inspection")
    checksum, _ = predecessor(journal[0])
    fields(journal[1], "inspection_complete")
    return checksum


def apply_evidence(
    file: Path, run_id: str, source_sha: str | None = None, *, activation_order: tuple[str, ...] = ROLES,
) -> Evidence:
    """Classify a recorded apply; a durable request is unresolved until terminal verification."""
    require(len(activation_order) == len(ROLES) and set(activation_order) == set(ROLES),
            "has invalid activation order")
    journal = records(file, run_id, source_sha)
    _, pins = predecessor(journal[0])
    current = pins.copy()
    index = 1
    uploads: dict[str, str] = {}
    last_role = -1

    while index < len(journal) and journal[index][0] == "upload_requested":
        asked = fields(journal[index], "upload_requested", "role", "inherited_version")
        role = asked["role"]
        require(isinstance(role, str) and role in pins and ROLES.index(role) > last_role
                and asked["inherited_version"] == pins[role][1], "has invalid upload order or predecessor")
        last_role = ROLES.index(role)
        index += 1
        if index == len(journal):
            return "unresolved"
        returned = fields(journal[index], "upload_returned", "role", "version_id")
        require(returned["role"] == role, "has a mismatched upload acknowledgement")
        uploads[role] = uuid(returned["version_id"])
        require(uploads[role] != pins[role][1], "has an upload acknowledgement for the predecessor")
        index += 1

    prefix: Evidence = "unresolved" if uploads else "no_writes"
    if index == len(journal):
        return prefix

    selected = fields(journal[index], "all_candidate_versions_verified", "versions")
    candidates = {role: uploads.get(role, pin[1]) for role, pin in pins.items()}
    require(selected["versions"] == candidates, "has invalid verified candidates")
    index += 1
    for role in activation_order:
        version = candidates[role]
        if version == pins[role][1]:
            continue
        if index == len(journal):
            return "unresolved"
        asked = fields(journal[index], "deployment_requested", "role", "version_id")
        require(asked == {"role": role, "version_id": version}, "has invalid deployment order or target")
        index += 1
        if index == len(journal):
            return "unresolved"
        returned = fields(journal[index], "deployment_returned", "role", "version_id", "deployment_id")
        require(returned["role"] == role and returned["version_id"] == version,
                "has a mismatched deployment acknowledgement")
        deployment_id = uuid(returned["deployment_id"])
        require(deployment_id != pins[role][0], "has a deployment acknowledgement for the predecessor")
        current[role] = deployment_id, version
        index += 1

    if index == len(journal):
        return prefix
    finished = fields(journal[index], "deployment_verified", "roles")
    require(index + 1 == len(journal) and role_pins(finished["roles"]) == current,
            "terminal verification does not match the observed deployments")
    return "verified"
