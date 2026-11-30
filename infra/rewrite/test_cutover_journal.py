"""Exercise the typed evidence consumed before permitting production writes."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest

from .cutover_journal import ROLES, SCHEMA, apply_evidence, inspect_evidence
from .worker_artifact import ROOT

RUN = "42"
SOURCE = "0" * 40
DIGEST = "a" * 64


def identity(n: int) -> str:
    return f"00000000-0000-0000-0000-{n:012x}"


def event(name: str, **facts: Any) -> dict[str, Any]:
    return {"schema": SCHEMA, "realm": "production", "run_id": RUN, "source_sha": SOURCE, "event": name, **facts}


class ProductionJournalTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch_root = ROOT / ".temp"
        scratch_root.mkdir(exist_ok=True)
        scratch = tempfile.TemporaryDirectory(dir=scratch_root)
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / "journal.jsonl"
        self.old = {
            role: {"deployment_id": identity(index), "version_id": identity(index + 100)}
            for index, role in enumerate(ROLES, 1)
        }
        self.predecessor = event("predecessor", checksum=DIGEST, graph_sha256="b" * 64, roles=self.old)

    def record(self, *rows: dict[str, Any]) -> None:
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def verified(self) -> list[dict[str, Any]]:
        # The candidate may reuse a serving version; only changed roles have requests.
        role, version, deployment = "events", identity(201), identity(301)
        candidates = {key: row["version_id"] for key, row in self.old.items()}
        candidates[role] = version
        current = deepcopy(self.old)
        current[role] = {"deployment_id": deployment, "version_id": version}
        return [
            self.predecessor,
            event("upload_requested", role=role, inherited_version=self.old[role]["version_id"]),
            event("upload_returned", role=role, version_id=version),
            event("all_candidate_versions_verified", versions=candidates),
            event("deployment_requested", role=role, version_id=version),
            event("deployment_returned", role=role, version_id=version, deployment_id=deployment),
            event("deployment_verified", roles=current),
        ]

    def test_completed_inspection_is_exact_and_bound_to_identity(self) -> None:
        self.record(self.predecessor, event("inspection_complete"))
        self.assertEqual(inspect_evidence(self.path, RUN, SOURCE), DIGEST)
        with self.assertRaisesRegex(ValueError, "identity"):
            inspect_evidence(self.path, "43", SOURCE)
        with self.assertRaisesRegex(ValueError, "identity"):
            inspect_evidence(self.path, RUN, "1" * 40)
        with self.assertRaisesRegex(ValueError, "verified_candidates|all_candidate_versions_verified"):
            apply_evidence(self.path, RUN)
        self.record(self.predecessor)
        with self.assertRaisesRegex(ValueError, "completed inspection"):
            inspect_evidence(self.path, RUN, SOURCE)

    def test_valid_write_prefixes_remain_unresolved_without_verification(self) -> None:
        rows = self.verified()
        self.record(rows[0])
        self.assertEqual(apply_evidence(self.path, RUN), "no_writes")
        for end in range(2, len(rows)):
            with self.subTest(end=end):
                self.record(*rows[:end])
                self.assertEqual(apply_evidence(self.path, RUN), "unresolved")
        self.record(*rows)
        self.assertEqual(apply_evidence(self.path, RUN), "verified")
        self.assertEqual(apply_evidence(self.path, RUN, SOURCE), "verified")

    def test_verified_noop_needs_no_provider_requests(self) -> None:
        selected = event("all_candidate_versions_verified", versions={
            role: pin["version_id"] for role, pin in self.old.items()
        })
        self.record(self.predecessor, selected)
        self.assertEqual(apply_evidence(self.path, RUN), "no_writes")
        self.record(self.predecessor, selected, event("deployment_verified", roles=self.old))
        self.assertEqual(apply_evidence(self.path, RUN), "verified")

    def test_refuses_a_mismatched_target_predecessor_or_terminal(self) -> None:
        rows = self.verified()
        for index, replacement in (
            (1, rows[1] | {"inherited_version": identity(9)}),
            (2, rows[2] | {"role": "ingress"}),
            (4, rows[4] | {"version_id": identity(202)}),
            (6, rows[6] | {"roles": self.old}),
            (6, rows[6] | {"source_sha": "1" * 40}),
        ):
            with self.subTest(index=index):
                changed = rows.copy()
                changed[index] = replacement
                self.record(*changed)
                with self.assertRaises(ValueError):
                    apply_evidence(self.path, RUN)
        self.record(*rows, event("inspection_complete"))
        with self.assertRaisesRegex(ValueError, "terminal verification"):
            apply_evidence(self.path, RUN)

    def test_missing_truncated_unknown_and_duplicate_evidence_fails_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "regular file"):
            apply_evidence(self.path, RUN)
        self.path.write_text(json.dumps(self.predecessor), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "truncated"):
            apply_evidence(self.path, RUN)
        self.record(self.predecessor, event("something-unknown"))
        with self.assertRaisesRegex(ValueError, "all_candidate_versions_verified"):
            apply_evidence(self.path, RUN)
        duplicate = json.dumps(self.predecessor)
        self.path.write_text(duplicate[:-1] + ', "run_id": "42"}\n', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            apply_evidence(self.path, RUN)


if __name__ == "__main__":
    unittest.main()
