"""Exercise CLI wire contracts and a Rust -> C# -> Rust same-home transition."""

from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from typing import Any
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
PENDING_KEY = "45641426-7f6b-4be5-a6a6-76e22213eb90"
ACCEPTED_KEY = "c48defbf-7a98-4f58-8987-c073a60cf681"
TOPICS = ("auth", "billing", "mail", "send", "send.schema", "events", "events.schema",
          "search", "semantic", "draft", "trust", "recipes", "machine")


@dataclass(frozen=True)
class Cli:
    exe: Path
    home: Path

    def run(self, *args: str, code: int = 0) -> subprocess.CompletedProcess[str]:
        env = os.environ | {
            "AMAIL_HOME": str(self.home), "AMAIL_TELEMETRY": "off", "NO_COLOR": "1",
            "AMAIL_TERMINAL_ID": "rewrite cafe\u0301 ✳\ufe0f ｶﾞ",
            "AMAIL_API_BASE": "https://mail.example.test",
            "AMAIL_ISSUER": "https://identity.example.test",
            "AMAIL_CLIENT_ID": "synthetic", "AMAIL_REDIRECT_URI": "http://127.0.0.1/callback",
        }
        result = subprocess.run([str(self.exe), *args], cwd=self.home, env=env,
                                capture_output=True, text=True, encoding="utf-8",
                                timeout=30, check=False)
        if result.returncode != code:
            raise AssertionError(f"{self.exe.name} {args[0]} {args[1:2]}: "
                                 f"exit {result.returncode}, expected {code}\n{result.stderr}")
        return result

    def json(self, *args: str) -> Any:
        return json.loads(self.run(*args).stdout)

    def stop(self) -> None:
        if self.json("daemon", "status")["running"]:
            assert self.json("daemon", "stop") == {"stopped": True}
        assert self.json("daemon", "status") == {"running": False}


def compare_offline(old: Cli, new: Cli, candidate_version: str) -> None:
    assert old.run("--version").stdout == "amail 0.4.0\n"
    assert new.run("--version").stdout == f"amail {candidate_version}\n"
    for topic in ((), *((topic,) for topic in TOPICS)):
        assert old.json("discover", *topic) == new.json("discover", *topic), topic
    for cli in (old, new):
        assert cli.json("--machine", "discover", "--machine") == cli.json("discover")
        assert json.loads(cli.run("--human", "discover", "--human").stdout) == cli.json("discover")
        assert cli.json("discover", "--", "auth") == cli.json("discover", "auth")
        assert cli.json("--machine", "daemon", "--machine", "status", "--machine") == {"running": False}
        for arguments in (("--machine", "--machine", "discover"),
                          ("discover", "--machine", "--machine"),
                          ("daemon", "--machine", "--machine", "status"),
                          ("--machine", "--", "discover"),
                          ("--machine", "daemon", "--", "status")):
            result = cli.run(*arguments, code=1)
            assert not result.stdout
            failure, = (json.loads(line) for line in result.stderr.splitlines())
            assert failure["data"]["code"] == "invalid_arguments"
    envelopes: list[list[dict[str, Any]]] = []
    for cli in (old, new):
        result = cli.run("--machine", "discover", "bad-topic", code=1)
        events = [json.loads(line) for line in result.stderr.splitlines()]
        assert not result.stdout and events and all(row["schema"] == "amail.machine.v1" for row in events)
        envelopes.append(events)
    assert envelopes[0] == envelopes[1]
    print("PASS offline discovery and machine error envelope")


def seed_send_state(cli: Cli) -> tuple[str, dict[str, str]]:
    cli.run("send-receipts")
    digest = hashlib.sha256(b"isolated pending-send archive").hexdigest()
    receipt = {"id": "synthetic-local-mail", "idempotency_key": ACCEPTED_KEY,
               "interpretation": "past_api_acceptance_not_current_delivery",
               "schema": "amail.send-receipt.v1", "source": "local", "state": "accepted"}
    with closing(sqlite3.connect(cli.home / "telemetry.sqlite3")) as db, db:
        db.execute("INSERT INTO send_attempts(payload_hash,attempt_key) VALUES (?,?)", (digest, PENDING_KEY))
        db.execute("INSERT INTO send_receipts VALUES (?,?,?)", (ACCEPTED_KEY, json.dumps(receipt), 123456))
    return digest, receipt


def assert_pending(home: Path, digest: str) -> None:
    with closing(sqlite3.connect(home / "telemetry.sqlite3")) as db:
        assert db.execute("SELECT attempt_key,accepted FROM send_attempts WHERE payload_hash=?",
                          (digest,)).fetchone() == (PENDING_KEY, 0)


def create_draft(home: Path) -> Path:
    draft = home / "draft"
    (draft / "assets").mkdir(parents=True)
    (draft / "manifest.toml").write_text(
        "version=1\nfrom='a@mail.example.test'\nto=['b@example.test']\n"
        "subject='Résumé 東京'\n"
        "[[assets]]\npath='assets/summary.bin'\n"
        "content_type='application/octet-stream'\ndisposition='attachment'\n",
        encoding="utf-8")
    (draft / "body.txt").write_bytes("Résumé 東京\r\n".encode())
    (draft / "assets" / "summary.bin").write_bytes(bytes(range(256)))
    return draft


def assert_archive(archive: Path, unpacked: Path) -> None:
    with ZipFile(archive) as payload:
        files = {entry.filename for entry in payload.infolist() if not entry.is_dir()}
        assert files == {"manifest.toml", "body.txt", "assets/summary.bin"}, files
        for filename in files:
            assert payload.read(filename) == (unpacked / filename).read_bytes()
    assert (unpacked / "body.txt").read_bytes() == "Résumé 東京\r\n".encode()
    assert (unpacked / "assets" / "summary.bin").read_bytes() == bytes(range(256))


def compare_handoff(old: Cli, new: Cli) -> None:
    draft = create_draft(old.home)
    archive, resolved = (old.home / item for item in ("draft.zip", "unpacked"))
    back_archive, back_resolved = (old.home / item for item in ("back.zip", "back-unpacked"))
    owned: Cli = old
    try:
        config = old.json("config")
        old.json("profile", "activate", "user")
        old.json("profile", "create", "migration-check")
        digest, receipt = seed_send_state(old)
        assert old.json("pack", str(draft), "-o", str(archive))["packed"]
        old.json("profile", "deactivate")
        active = old.json("profile", "activate", "migration-check")
        old_profile = old.json("profile", "status")["profile"]
        assert active and old_profile["name"] == "migration-check"
        assert new.json("daemon", "status")["protocol"] == 1
        new.stop()

        owned = new
        assert new.json("config") == config
        assert new.json("profile", "status")["profile"] == old_profile
        assert new.json("unpack", str(archive), "-o", str(resolved))["unpacked"]
        assert_archive(archive, resolved)
        assert new.json("pack", str(draft), "-o", str(back_archive))["packed"]
        new.json("profile", "deactivate")
        new.json("profile", "activate", "user")
        assert new.json("send-status", ACCEPTED_KEY, "--local") == receipt
        assert_pending(new.home, digest)
        assert old.json("daemon", "status")["protocol"] == 1
        old.stop()

        owned = old
        assert old.json("profile", "status")["profile"]["name"] == "user"
        assert old.json("send-status", ACCEPTED_KEY, "--local") == receipt
        assert_pending(old.home, digest)
        assert old.json("unpack", str(back_archive), "-o", str(back_resolved))["unpacked"]
        assert_archive(back_archive, back_resolved)
    finally:
        owned.stop()
    print("PASS cross-runtime daemon, profile, send state and ZIP handoff")


def check_unix_path_boundary(cli: Cli) -> None:
    if sys.platform not in ("linux", "darwin"):
        return
    literal = cli.home / "literal-\ufffd"
    create_draft(cli.home).rename(literal)
    archive = cli.home / "out.zip"
    decoded_with_substitution = os.fsdecode(b"literal-\xff")
    try:
        result = cli.run("--machine", "pack", decoded_with_substitution, "--out", str(archive), code=1)
        assert not result.stdout and not archive.exists()
        rejected, = (json.loads(line) for line in result.stderr.splitlines())
        assert rejected["data"]["code"] == "invalid_input"
        assert cli.json("pack", str(literal), "--out", str(archive))["packed"]
        with ZipFile(archive) as packed:
            assert packed.read("body.txt") == (literal / "body.txt").read_bytes()
    finally:
        cli.stop()
    print("PASS invalid Unix argv cannot select a different UTF-8 file")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--candidate-version", default="0.4.0")
    args = parser.parse_args()
    scratch = ROOT / ".temp" / "ci" / "rewrite"
    scratch.mkdir(parents=True, exist_ok=True)
    old_exe = args.reference.resolve(strict=True)
    new_exe = args.candidate.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="state-", dir=scratch) as directory:
        home = Path(directory)
        (home / "config.toml").write_text("yolo = true\n", encoding="utf-8")
        old, new = Cli(old_exe, home), Cli(new_exe, home)
        compare_offline(old, new, args.candidate_version)
        compare_handoff(old, new)
    with tempfile.TemporaryDirectory(prefix="unix-argv-", dir=scratch) as directory:
        home = Path(directory)
        (home / "config.toml").write_text("yolo = true\n", encoding="utf-8")
        check_unix_path_boundary(Cli(new_exe, home))


if __name__ == "__main__":
    main()
