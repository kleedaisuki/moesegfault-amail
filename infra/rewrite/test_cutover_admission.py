"""Exercise the apply's hosted admission with bounded GitHub Actions fixtures."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest

from . import cutover_admission as gate
from .cutover_journal import ROLES
from .test_cutover_journal import DIGEST, SOURCE, event, identity
from .worker_artifact import ROOT


HEAD = "b" * 40
NOW = datetime(2026, 11, 30, 18, tzinfo=timezone.utc)
PINS = {role: {"deployment_id": identity(index), "version_id": identity(100 + index)}
        for index, role in enumerate(ROLES, 1)}


def observed(run_id: int) -> dict[str, Any]:
    return event("predecessor", checksum=DIGEST, graph_sha256="b" * 64, roles=PINS) | {"run_id": str(run_id)}


def run(run_id: int, number: int, mode: str, *, conclusion: str | None = None) -> dict[str, Any]:
    return {
        "id": run_id, "run_number": number, "run_attempt": 1, "display_title": f"TypeScript production Mail {mode}",
        "path": f".github/workflows/{gate.WORKFLOW}", "head_branch": "main", "head_sha": HEAD,
        "head_repository": {"full_name": gate.REPO}, "event": "workflow_dispatch",
        "status": "completed" if conclusion else "in_progress", "conclusion": conclusion,
        "updated_at": "2026-11-30T17:55:00Z",
    }


class History:
    def __init__(self) -> None:
        self.runs = {42: run(42, 4, "apply"), 20: run(20, 3, "inspect", conclusion="success")}
        self.journals: dict[int, list[dict[str, Any]]] = {
            20: [observed(20), event("inspection_complete") | {"run_id": "20"}],
        }
        self.skipped: set[int] = set()
        self.downloaded: list[int] = []

    def get(self, path: str) -> dict[str, Any]:
        if path.startswith("workflows/"):
            return {"total_count": len(self.runs), "workflow_runs": list(self.runs.values())}
        _, identifier, *rest = path.split("/")
        run_id = int(identifier)
        if not rest or rest == ["attempts", "1"]:
            return self.runs[run_id]
        if rest == ["attempts", "1", "jobs?per_page=100"]:
            return {"total_count": 1, "jobs": [{"name": gate.JOB, "status": "completed", "steps": [
                {"name": gate.OPERATION, "conclusion": "skipped" if run_id in self.skipped else "failure"},
                {"name": gate.ADMISSION, "conclusion": "success"},
            ]}]}
        if rest == ["artifacts?per_page=100"]:
            rows = [{"name": f"typescript-production-journal-{run_id}", "expired": False}] if run_id in self.journals else []
            return {"total_count": len(rows), "artifacts": rows}
        raise AssertionError(path)

    def fetch(self, run_id: int, name: str, folder: Path) -> None:
        assert name == f"typescript-production-journal-{run_id}"
        self.downloaded.append(run_id)
        (folder / "journal.jsonl").write_text(
            "".join(json.dumps(line) + "\n" for line in self.journals[run_id]), encoding="utf-8",
        )


class AdmissionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.history = History()
        (ROOT / ".temp").mkdir(exist_ok=True)

    def invoke(self, checksum: str = DIGEST) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / ".temp") as scratch:
            gate.admit(42, 20, HEAD, SOURCE, checksum, Path(scratch),
                       get=self.history.get, fetch=self.history.fetch, now=NOW)

    def previous_apply(self, *, number: int = 2) -> None:
        self.history.runs[10] = run(10, number, "apply", conclusion="failure")

    def test_requires_fresh_same_commit_successful_inspection_and_exact_digest(self) -> None:
        self.invoke()
        with self.assertRaisesRegex(ValueError, "checksum_differs"):
            self.invoke("f" * 64)
        self.history.runs[20]["head_sha"] = "c" * 40
        with self.assertRaisesRegex(ValueError, "inspection_unverified"):
            self.invoke()
        self.history.runs[20] |= {"head_sha": HEAD, "updated_at": "2026-11-30T16:55:00Z"}
        with self.assertRaisesRegex(ValueError, "inspection_expired"):
            self.invoke()

    def test_lost_upload_blocks_even_a_new_inspection_with_same_serving_digest(self) -> None:
        self.previous_apply()
        self.history.journals[10] = [
            observed(10),
            event("upload_requested", role="trace-sink", inherited_version=PINS["trace-sink"]["version_id"])
            | {"run_id": "10"},
        ]
        with self.assertRaisesRegex(ValueError, "apply_unresolved:10"):
            self.invoke()
        self.assertEqual(self.history.downloaded, [20, 10])
        # A later dispatch can finish first; the same ambiguity fence still applies.
        self.history.runs[10]["run_number"] = 7
        with self.assertRaisesRegex(ValueError, "apply_unresolved:10"):
            self.invoke()

    def test_only_typed_no_write_evidence_or_github_confirmed_skip_is_clear(self) -> None:
        self.previous_apply()
        with self.assertRaisesRegex(ValueError, "prior_apply_unverified:10"):
            self.invoke()
        self.history.journals[10] = [observed(10)]
        self.invoke()
        self.history.journals.pop(10)
        self.history.skipped.add(10)
        self.invoke()

    def test_does_not_reuse_inspection_preceding_an_already_verified_apply(self) -> None:
        self.previous_apply(number=5)
        self.history.journals[10] = [
            observed(10),
            event("all_candidate_versions_verified", versions={k: v["version_id"] for k, v in PINS.items()})
            | {"run_id": "10"},
            event("deployment_verified", roles=PINS) | {"run_id": "10"},
        ]
        with self.assertRaisesRegex(ValueError, "inspection_precedes_verified_apply"):
            self.invoke()


if __name__ == "__main__":
    unittest.main()
