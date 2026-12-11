"""Verify the acknowledged upload recovery at the provider write boundary."""

from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
from typing import Any
import unittest
from unittest.mock import Mock, call, patch

from . import staging as stage
from . import staging_v051 as recovery


def identifier(value: int) -> str:
    return f"00000000-0000-0000-0000-{value:012x}"


class StagingV051RecoveryTest(unittest.TestCase):
    def run_recovery(self, *, resume: bool, api_readback_failed: bool = False) -> Mock:
        roles = {name: stage.Role(name, name + ".mjs", {}, "2026-09-25", ()) for name in recovery.NAMES}
        pins = {name: stage.Pin(identifier(i), identifier(i + 10)) for i, name in enumerate(recovery.NAMES)}
        api = Mock()
        api.serving.side_effect = pins.__getitem__
        api.uploaded_module.side_effect = lambda name, version: {"id": version}
        api.upload.return_value = identifier(100)
        maintenance = api.upload.return_value
        journal = Mock()
        prior = recovery.Original(pins, {name: [] for name in recovery.NAMES})

        def verify_candidate(
            client: stage.Cloudflare, role: stage.Role, version: str, body: dict[str, Any],
            bindings: dict[str, Any], runtime: dict[str, Any], catalog: list[dict[str, Any]],
        ) -> None:
            api.checked.call(role.name, version)
            if role.name == "api" and api_readback_failed:
                raise stage.StageError("provider_read_http_404")

        def activate(
            client: stage.Cloudflare, record: stage.Journal, names: tuple[str, ...], current: dict[str, stage.Pin],
            candidates: dict[str, str], order: tuple[str, ...], run: str,
        ) -> None:
            self.assertEqual(order, ("maintenance", "api"))
            self.assertEqual(candidates["api"], recovery.API_VERSION)
            self.assertEqual(candidates["maintenance"], maintenance)
            for role in order:
                api.deploy(role, candidates[role], run)

        with ExitStack() as stack:
            for key, mocked in {
                "role_config": Mock(side_effect=roles.__getitem__), "Journal": Mock(return_value=journal),
                "inventory_rows": Mock(return_value=[]), "check_surfaces": Mock(), "health": Mock(),
                "queue_topology": Mock(), "script_topology": Mock(return_value={"schedules": {"schedules": []}}),
                "checked_manifest": Mock(return_value={}), "lease_schema_state": Mock(return_value=True),
                "check_version": Mock(return_value=({}, {})), "runtime_metadata": Mock(return_value={}),
                "upload_body": Mock(return_value={}), "checked_module": Mock(return_value=b"worker"),
                "check_uploaded_module": Mock(), "verify_candidate": Mock(side_effect=verify_candidate),
                "module_matches": Mock(return_value=False), "verify_graph": Mock(), "activate": Mock(side_effect=activate),
            }.items():
                stack.enter_context(patch.object(stage, key, mocked))
            if api_readback_failed:
                with self.assertRaisesRegex(stage.StageError, "provider_read_http_404"):
                    recovery.recover(api, {"run_id": "45"}, prior, resume=resume)
            else:
                recovery.recover(api, {"run_id": "45"}, prior, resume=resume)
        return api

    def test_exact_api_return_is_read_then_only_maintenance_is_uploaded(self) -> None:
        api = self.run_recovery(resume=True)
        self.assertEqual(api.checked.call.call_args_list, [call("api", recovery.API_VERSION),
                                                           call("maintenance", identifier(100))])
        api.upload.assert_called_once_with("maintenance", {})
        self.assertEqual(api.deploy.call_args_list, [call("maintenance", identifier(100), "45"),
                                                     call("api", recovery.API_VERSION, "45")])

    def test_inspection_and_unreadable_api_return_make_no_writes(self) -> None:
        for resume, api_readback_failed in ((False, False), (True, True)):
            with self.subTest(resume=resume):
                api = self.run_recovery(resume=resume, api_readback_failed=api_readback_failed)
                api.checked.call.assert_called_once_with("api", recovery.API_VERSION)
                api.upload.assert_not_called()
                api.deploy.assert_not_called()

    def test_version_read_polling_is_bounded_and_only_for_404(self) -> None:
        read = Mock(side_effect=[stage.StageError("provider_read_http_404"), {"id": recovery.API_VERSION}])
        with patch.object(stage.time, "sleep") as sleep:
            self.assertEqual(stage.read_acknowledged_version(read), {"id": recovery.API_VERSION})
            sleep.assert_called_once_with(1)
            denied = Mock(side_effect=stage.StageError("provider_read_http_403"))
            with self.assertRaisesRegex(stage.StageError, "provider_read_http_403"):
                stage.read_acknowledged_version(denied)
            denied.assert_called_once_with()
            missing = Mock(side_effect=stage.StageError("provider_read_http_404"))
            with self.assertRaisesRegex(stage.StageError, "provider_read_http_404"):
                stage.read_acknowledged_version(missing)
            self.assertEqual(missing.call_count, 7)

    def test_tampered_original_never_enters_recovery(self) -> None:
        with patch.object(recovery, "safe_read", return_value=b'{"event":"upload_returned"}\n'):
            with self.assertRaisesRegex(stage.StageError, "v051_original_journal_digest_changed"):
                recovery.original_journal(Path("unverified.jsonl"))
