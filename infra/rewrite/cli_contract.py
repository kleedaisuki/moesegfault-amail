"""Exercise CLI wire contracts and a Rust -> C# -> Rust same-home transition."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from typing import Any
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
PENDING_KEY = "45641426-7f6b-4be5-a6a6-76e22213eb90"
ACCEPTED_KEY = "c48defbf-7a98-4f58-8987-c073a60cf681"
LEGACY_PROFILE_CONFIG = "yolo = true\n[compat]\nprofiles = true\n"
TOPICS = ("auth", "billing", "mail", "send", "send.schema", "events", "events.schema",
          "search", "semantic", "draft", "trust", "recipes", "machine")


@dataclass(frozen=True)
class Cli:
    exe: Path
    home: Path

    def run(self, *args: str, code: int = 0, cwd: Path | None = None,
            settings: Mapping[str, str | None] | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ | {
            "AMAIL_HOME": str(self.home), "AMAIL_TELEMETRY": "off", "NO_COLOR": "1",
            "AMAIL_TERMINAL_ID": "rewrite cafe\u0301 ✳\ufe0f ｶﾞ",
            "AMAIL_API_BASE": "https://mail.example.test",
            "AMAIL_ISSUER": "https://identity.example.test",
            "AMAIL_CLIENT_ID": "synthetic", "AMAIL_REDIRECT_URI": "http://127.0.0.1/callback",
        }
        for key, value in (settings or {}).items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        result = subprocess.run([str(self.exe), *args], cwd=cwd or self.home, env=env,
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
    lease_mode = tuple(map(int, candidate_version.split("."))) >= (0, 5, 0)
    lease_documentation = {
        "index": {"topics"}, "auth": {"contract"}, "mail": {"children", "contract"}, "send": {"contract"},
        "search": {"privacy"}, "semantic": {"contract", "privacy"}, "trust": {"privacy"}, "machine": {"next_actions"},
    }
    for topic in ((), *((topic,) for topic in TOPICS)):
        previous = old.json("discover", *topic)
        current = new.json("discover", *topic)
        if lease_mode and current["topic"] == "machine":
            assert current["capabilities"]["fields"].pop("search_complete") == (
                "result_count for the completed page; 0 means an empty page"
            )
        for key in lease_documentation.get(current["topic"], ()) if lease_mode else ():
            updated = current["capabilities"].pop(key)
            former = previous["capabilities"].pop(key)
            if isinstance(former, list):
                assert updated[:len(former)] == former, (topic, key)
            else:
                assert isinstance(updated, str) and updated, (topic, key)
        assert current == previous, topic
    if lease_mode:
        catalog = new.json("discover")
        assert "mailbox" in catalog["capabilities"]["topics"]
        assert "skill" in catalog["capabilities"]["topics"]
        assert "agent" in catalog["capabilities"]["topics"]
        skill = new.json("discover", "skill")
        assert skill["schema"] == catalog["schema"] and skill["topic"] == "skill"
        skill_schema = new.json("discover", "skill.schema")
        assert skill_schema["capabilities"]["result_schema"] == "amail.skill.v1"
        leases = new.json("discover", "mailbox")
        assert leases["schema"] == catalog["schema"] and leases["topic"] == "mailbox"
        assert leases["capabilities"]["actions"] == ["read", "send", "mark", "delete", "export", "retire"]
        assert "mailbox acquire ADDRESS [--mode read|write]" in leases["capabilities"]["commands"]
        assert "[compat] profiles=true" in leases["capabilities"]["compatibility"]
        assert "Acquire shared read or exclusive write" in new.run("mailbox", "--help").stdout
        configuration = new.json("discover", "config")
        assert configuration["schema"] == catalog["schema"] and configuration["topic"] == "config"
        assert configuration["capabilities"]["commands"] == ["config", "config show", "config path", "config check"]
        assert "--yolo" in new.run("--help").stdout
        assert "without OAuth or starting the daemon" in new.run("config", "check", "--help").stdout
    for cli in (old, new):
        assert cli.json("--machine", "discover", "--machine") == cli.json("discover")
        assert json.loads(cli.run("--human", "discover", "--human").stdout) == cli.json("discover")
        assert cli.json("discover", "--", "auth") == cli.json("discover", "auth")
        assert cli.json("--machine", "daemon", "--machine", "status", "--machine") == {"running": False}
        for arguments in (("--human", "discover", "--machine"), ("--machine", "discover", "--human")):
            result = cli.run(*arguments)
            assert result.stdout == cli.run("discover", "--human").stdout and not result.stderr
        for arguments in (("--human", "daemon", "--machine", "status"),
                          ("daemon", "--human", "status", "--machine"),
                          ("--machine", "daemon", "--human", "status", "--machine")):
            result = cli.run(*arguments)
            assert result.stdout == cli.run("daemon", "status", "--human").stdout and not result.stderr
        assert cli.run("--human", "--machine", "daemon", "status", "--help").stdout == cli.run(
            "daemon", "status", "--help").stdout
        for arguments in (("--machine", "--machine", "discover"),
                          ("discover", "--machine", "--machine"),
                          ("daemon", "--machine", "--machine", "status"),
                          ("--human", "--machine", "daemon", "status", "--human"),
                          ("daemon", "--human", "--machine", "status"),
                          ("daemon", "status", "--machine", "--human"),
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


def agent_workflows(executable: Path, fixture: Path) -> None:
    cli = Cli(executable, fixture / "uncreated-home")
    values = {
        "mailbox": "reports@example.test",
        "message_id": ACCEPTED_KEY,
        "job_id": PENDING_KEY,
        "cursor": "opaque-page",
        "archive": "protected mail.zip",
        "draft": "today's report",
        "intent_id": PENDING_KEY,
        "rfc_message_id": "<verified-header@example.test>",
    }

    def expand(template: list[Any]) -> list[str]:
        assert template[0] == "amail", template
        return [
            item if isinstance(item, str) else item.get("prefix", "") + values[item["input"]]
            for item in template[1:]
        ]

    def offline(*args: str) -> dict[str, Any]:
        result = cli.run(*args, cwd=fixture, settings={"AMAIL_ISSUER": "not-an-issuer"})
        assert not result.stderr and len(result.stdout.splitlines()) == 1, result
        return json.loads(result.stdout)

    index = offline("discover", "agent")
    assert index["schema"] == "amail.agent.v1"
    assert index["results"] == {"stdout": "jsonl", "stderr": "amail.machine.v1"}
    cards = {
        task: offline(*expand(selection["discover"]))
        for task, selection in index["workflows"].items()
    }
    assert set(cards) == {"read", "send", "reply"}
    read, send, reply = (cards[task] for task in ("read", "send", "reply"))
    assert read["search"][:3] == ["amail", "--machine", "search"]
    assert read["result"]["event"] == "search_complete"
    assert read["on_error"]["acquire_mailbox"]["then"] == "retry_original_argv"
    assert expand(read["on_error"]["acquire_mailbox"]["argv"]) == [
        "--machine", "mailbox", "acquire", values["mailbox"], "--mode", "read",
    ]
    assert expand(read["on_error"]["resume_search"]["argv"]) == [
        "--machine", "search", "--resume", values["job_id"], "--wait-seconds", "3",
    ]
    assert read["on_error"]["resume_search"]["retain"] == ["mailbox", "job_id"]
    assert read["on_event"]["search_running"] == {
        "bind": {"job_id": "/data/job_id"}, "retain": ["mailbox", "job_id"],
    }
    assert read["on_resume_error"]["not_found"]["then"] == "retry_same_job_once"
    assert read["next_page"]["argv"][:-2] == read["search"]
    assert "export_policy" in read["optional"]["body_or_attachments"]["requires"]
    assert send["retain_before_send"] == ["intent_id", "archive_bytes"]
    assert send["on_error"]["acquire_mailbox"]["then"] == "retry_saved_archive_and_intent"
    assert send["accepted_message_id"] == "/id"
    assert expand(send["recover"]["argv"]) == ["--machine", "send-status", values["intent_id"]]
    assert reply["header_fields"]["rfc_message_id"] == "/metadata/rfc_message_id"
    assert f"in_reply_to={values['rfc_message_id']}" in expand(reply["related"])
    assert offline(*expand(reply["continue"])) == send
    manifest = offline(*expand(send["more"]["draft"]))
    assert "from_name" in manifest["manifest"]["optional"]
    assert manifest["from_name"]["empty"] == "address_only"
    assert manifest["from_name"]["max_utf8_bytes"] == 512

    for template in (read["search"], read["next_page"]["argv"],
                     read["on_error"]["acquire_mailbox"]["argv"],
                     read["optional"]["lease_status"], read["optional"]["body_or_attachments"]["argv"],
                     send["pack"], send["acquire"], send["send"], send["recover"]["argv"],
                     reply["get"], reply["related"]):
        help_result = cli.run(*expand(template), "--help", cwd=fixture)
        assert "Usage:" in help_result.stdout and not help_result.stderr, template
    assert not cli.home.exists(), "offline workflow navigation created the application home"
    print("PASS offline agent workflow navigation, argv slots, and concrete recovery paths")


def skill_tools(executable: Path, candidate_version: str, fixture: Path) -> None:
    sources = ROOT / "skills" / "amail"
    documents = {
        "overview": sources / "SKILL.md",
        "session": sources / "references/session-addresses.md",
        "mailbox": sources / "references/profiles.md",
        "search": sources / "references/search-jobs.md",
        "archive": sources / "references/archive.md",
        "send": sources / "references/send-recovery.md",
        "reply": sources / "references/replies.md",
        "feedback": sources / "references/feedback.md",
        "billing": sources / "references/billing.md",
        "privacy": sources / "references/privacy.md",
        "workflows": sources / "references/workflows.md",
    }
    expected_sources = {sources / "SKILL.md", *(sources / "references").glob("*.md")}
    assert set(documents.values()) == expected_sources, "register every shipped skill reference"
    aliases = {
        "session-addresses": "session", "profiles": "mailbox", "search-jobs": "search",
        "send-recovery": "send", "replies": "reply",
    }
    # The copied split frontend has neither its companion nor docs next to it.
    app = fixture / executable.name
    shutil.copy2(executable, app)
    cwd = fixture / "cwd without docs"
    cwd.mkdir()
    home = fixture / "unused home"
    env = os.environ | {
        "HOME": str(fixture), "USERPROFILE": str(fixture),
        "AMAIL_HOME": str(home), "AMAIL_TELEMETRY": "off",
        "AMAIL_API_BASE": "http://127.0.0.1:1", "AMAIL_CLIENT_ID": "",
    }

    def run(*args: str, code: int = 0) -> subprocess.CompletedProcess[bytes]:
        result = subprocess.run([app, *args], cwd=cwd, env=env, capture_output=True, timeout=15, check=False)
        assert result.returncode == code, (args, result.returncode, result.stdout, result.stderr)
        if code == 0:
            assert not result.stderr, (args, result.stderr)
        return result

    index = run("skill").stdout
    assert 0 < len(index) < 2048 and b"amail skill" in index, index
    assert all(topic.encode("ascii") in index for topic in documents), index
    assert run("--machine", "skill").stdout == index
    assert not home.exists(), "skill catalog created the application home"
    assert b"skill" in run("--help").stdout
    skill_help = run("skill", "--help").stdout
    assert b"amail skill" in skill_help and b"--json" in skill_help, skill_help

    home.mkdir()
    config = home / "config.toml"
    invalid_config = b"[malformed fixture"
    config.write_bytes(invalid_config)
    decoy = cwd / "skills" / "amail" / "SKILL.md"
    decoy.parent.mkdir(parents=True)
    decoy.write_text("# Unrelated working-directory document", encoding="utf-8")
    config_before = sorted(home.iterdir())

    schema = {"schema": "amail.skill.v1", "version": candidate_version}
    catalog = json.loads(run("skill", "--json").stdout)
    assert catalog["schema"] == schema["schema"] and catalog["version"] == schema["version"], catalog
    assert isinstance(catalog["topics"], list), catalog
    metadata = {entry["topic"]: entry for entry in catalog["topics"]}
    assert len(metadata) == len(catalog["topics"]) and set(metadata) == set(documents), catalog
    for topic, doc in documents.items():
        entry = metadata[topic]
        assert isinstance(entry["title"], str) and entry["title"], entry
        assert isinstance(entry["summary"], str) and entry["summary"], entry
        assert entry["command"] == f"amail skill {topic}", entry
        assert set(entry["aliases"]) == {alias for alias, target in aliases.items() if target == topic}, entry
        raw = doc.read_bytes()
        assert run("skill", topic).stdout == raw, topic
        assert run("--machine", "skill", topic).stdout == raw, topic
        structured = json.loads(run("skill", topic, "--json").stdout)
        assert structured == schema | {"topic": topic, "title": entry["title"], "markdown": raw.decode("utf-8")}, topic

    for alias, topic in aliases.items():
        raw = documents[topic].read_bytes()
        assert run("skill", alias).stdout == raw, alias
        assert json.loads(run("--machine", "skill", alias, "--json").stdout) == schema | {
            "topic": topic, "title": metadata[topic]["title"], "markdown": raw.decode("utf-8"),
        }, alias

    for unknown in ("missing-topic", "../overview", "references/privacy.md", str(config)):
        failure = run("--machine", "skill", unknown, code=1)
        assert not failure.stdout, (unknown, failure.stdout)
        event, = (json.loads(row) for row in failure.stderr.splitlines())
        assert event["schema"] == "amail.machine.v1" and event["event"] == "error", event
        assert event["data"]["code"] == "unknown_skill_topic", event
        assert event["data"]["next_action"] == "list_skill_topics", event
    assert sorted(home.iterdir()) == config_before and config.read_bytes() == invalid_config
    print("PASS offline embedded skill catalog, raw topics, JSON, aliases and typed lookup")


def compare_config_read(old: Cli, new: Cli) -> None:
    config = old.home / "config.toml"
    for cli in (old, new):
        assert cli.json("daemon", "status") == {"running": False}
        before = set(cli.home.iterdir())
        config.mkdir()
        try:
            error = cli.run("daemon", "status", code=1)
            assert not error.stdout and error.stderr.startswith("amail: ")
            assert set(cli.home.iterdir()) == before | {config}
        finally:
            config.rmdir()
    print("PASS missing config uses defaults; directory at config path fails before daemon startup")


def config_tools(cli: Cli) -> None:
    config = cli.home / "config.toml"
    before = set(cli.home.iterdir())
    assert cli.json("config", "path") == {"path": str(config)}
    assert set(cli.home.iterdir()) == before, "config path changed the state directory"

    baseline = (
        '[policy]\ndefault = "forbid"\nmax_daily_deliveries = 30\n'
        '[[mailbox]]\naddress = "BUILD@MAIL.EXAMPLE.TEST"\n'
        'actions = ["mark", "read"]\nread_from = ["ci@example.test"]\nmax_recipients = 2\n'
    )
    config.write_text(baseline, encoding="utf-8")
    initial = cli.json("config", "show")
    assert initial["path"] == str(config) and initial["bypass"] is False
    assert initial["policy"] == {
        "default": "forbid", "max_daily_deliveries": 30,
        "mailboxes": [{
            "address": "build@mail.example.test", "default": "forbid", "actions": ["read", "mark"],
            "read_from": ["ci@example.test"], "max_recipients": 2,
        }],
    }
    assert cli.json("config", "check") == {"path": str(config), "valid": True, "bypass": False}
    assert cli.json("--yolo", "config", "show") == initial | {"bypass": True}
    assert cli.json("config", "show") == initial
    assert config.read_text(encoding="utf-8") == baseline, "transient --yolo rewrote configuration"
    config.write_text("yolo = true\n" + baseline, encoding="utf-8")
    persistent = cli.json("config", "show")
    assert persistent["bypass"] is True and persistent["yolo"] is True and persistent["policy"] == initial["policy"]

    config.write_text(baseline + '[[mailbox]]\naddress = "build@mail.example.test"\n', encoding="utf-8")
    failed = cli.run("--machine", "config", "check", code=1)
    assert not failed.stdout
    assert json.loads(failed.stderr.splitlines()[-1])["event"] == "error"
    assert not (cli.home / "daemon.json").exists(), "configuration inspection started a daemon"
    assert not (cli.home / "auth.sqlite3").exists(), "configuration inspection opened OAuth state"
    config.unlink()
    print("PASS offline config path, flat validation, normalization and one-invocation bypass")


def compare_origin_config(old: Cli, new: Cli) -> None:
    accepted = ("https:mail.example.test", "https:////mail.example.test", "https://mail.example.test\\",
                "https://mail%2eexample.test/", "https://%E4%BE%8B%E5%AD%90.example.test",
                "https://ma\til.example.test", "https://[::1]:443/")
    rejected = ("https://ma%2fil.example.test", "https://ma%40il.example.test", "https://mail.example.test:65536",
                "https://alice@mail.example.test", "https://mail.example.test/a", "https://mail.example.test?",
                "http://mail.example.test")
    for cli in (old, new):
        for value in accepted:
            settings = {"AMAIL_API_BASE": value, "AMAIL_ISSUER": value}
            result = cli.run("daemon", "status", settings=settings)
            assert json.loads(result.stdout) == {"running": False}, value
        for value in rejected:
            result = cli.run("daemon", "status", code=1, settings={"AMAIL_API_BASE": value})
            assert not result.stdout and result.stderr.startswith("amail: "), value
        settings = {"AMAIL_API_BASE": accepted[3], "AMAIL_ISSUER": accepted[4]}
        try:
            result = json.loads(cli.run("config", settings=settings).stdout)
            assert result["api_base"] == accepted[3].rstrip("/") and result["issuer"] == accepted[4], result
        finally:
            cli.run("daemon", "stop", settings=settings)
    print("PASS HTTP URL variants preserve offline status and raw configuration identity")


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


def compare_preformatted_tabs(old: Cli, new: Cli) -> None:
    draft = old.home / "html-only"
    draft.mkdir()
    (draft / "manifest.toml").write_text(
        'version=1\nfrom="a@example.test"\nto=["b@example.test"]\nsubject="HTML fallback"\n',
        encoding="utf-8",
    )
    html = ("<pre>hello\tworld\r\n\t界\tx\nCafe\u0301\tz\n🙂\tend\nlast\t \n"
            + "a" * 75 + "\tX\n" + "b" * 74 + " \tY</pre>")
    (draft / "body.html").write_bytes(html.encode("utf-8"))
    expected = ("hello   world\n        界      x\nCafe\u0301    z\n🙂      end\nlast    \n"
                + "a" * 75 + "     \nX\n" + "b" * 74 + "     \nY\n").encode("utf-8")
    for index, cli in enumerate((old, new)):
        archive = old.home / f"html-packed-{index}.zip"
        try:
            assert cli.json("pack", str(draft), "--out", str(archive))["packed"]
            with ZipFile(archive) as packed:
                assert packed.read("body.txt") == expected
                assert packed.read("body.html") == html.encode("utf-8")
        finally:
            cli.stop()
    print("PASS HTML-only draft preformatted tabs, display widths, line breaks and wrap")


def compare_html_lists(old: Cli, new: Cli) -> None:
    cases = (
        ("wrapped", "<ul><div><li>One</li></div><li>Two</li></ul>", "* One\n* Two\n"),
        ("text", "<ul>Intro<li>One</li>between<li>Two</li>tail</ul>",
         "* Intro\n* One\n* between\n* Two\n* tail\n"),
        ("sibling", "<ul><li>One</li><ul><li>Nested</li></ul><li>Two</li></ul>",
         "* One\n* * Nested\n* Two\n"),
        ("styled", "<ul><strong>Alpha</strong><li>One</li></ul>", "* **Alpha**\n* One\n"),
        ("blocks", "<ul><div>Alpha<p>Beta</p>Gamma</div><li>One</li></ul>",
         "* Alpha\n  \n  Beta\n  \n  Gamma\n* One\n"),
        ("spacing", "<ul> \n<!-- comment --><li></li><script>hidden</script><li>One</li> \n</ul>",
         "* One\n"),
        ("optional", "<ul><li>One<li>Two</ul>", "* One\n* Two\n"),
        ("nested", "<ul><li>One<ul><li>Nested</li></ul></li><li>Two</li></ul>",
         "* One\n  \n  * Nested\n* Two\n"),
        ("ordered", "<ol>Intro<div><li>Hidden</li></div><li>One</li><ol><li>Hidden</li></ol><li>Two</li></ol>",
         "1. One\n2. Two\n"),
        ("hidden-context", "A<ul><script>hidden</script></ul>B", "AB\n"),
        ("comment-context", "A<ul><!-- comment --></ul>B", "AB\n"),
        ("empty-context", "A<ul></ul>B", "AB\n"),
        ("empty-item-context", "A<ul><li></li></ul>B", "A\n\nB\n"),
        ("space-context", "A<ul> </ul>B", "A\n\nB\n"),
        ("ordered-filter-context", "A<ol><span>x</span></ol>B", "A\n\nB\n"),
    )
    draft = old.home / "html-lists"
    draft.mkdir()
    (draft / "manifest.toml").write_text(
        'version=1\nfrom="a@example.test"\nto=["b@example.test"]\nsubject="List fallback"\n',
        encoding="utf-8",
    )
    for index, cli in enumerate((old, new)):
        try:
            for name, html, expected in cases:
                original = html.encode("utf-8")
                (draft / "body.html").write_bytes(original)
                archive = old.home / f"html-list-{index}-{name}.zip"
                assert cli.json("pack", str(draft), "--out", str(archive))["packed"]
                with ZipFile(archive) as packed:
                    assert packed.read("body.txt") == expected.encode("utf-8"), name
                    assert packed.read("body.html") == original
        finally:
            cli.stop()
    print("PASS HTML-only draft retains malformed unordered-list content and legacy ordered-list filtering")


def compare_html_links(old: Cli, new: Cli) -> None:
    reference = "\n\n[1]: https://example.test\n"
    cases = (
        ("space", 'A<a href="https://example.test"> \n </a>B', "AB\n"),
        ("empty", 'A<a href="https://example.test"></a>B', "AB\n"),
        ("nbsp", 'A<a href="https://example.test">&nbsp;</a>B', "AB\n"),
        ("no-href", "A<a> \n </a>B", "A B\n"),
        ("text", 'A<a href="https://example.test"> Link </a>B', "A[ Link ][1]B" + reference),
        ("span-space", 'A<a href="https://example.test"><span> </span></a>B', "A[ ][1]B" + reference),
        ("strong-space", 'A<a href="https://example.test"><strong> </strong></a>B',
         "A[** **][1]B" + reference),
        ("strong-empty", 'A<a href="https://example.test"><strong></strong></a>B', "AB\n"),
        ("span-empty", 'A<a href="https://example.test"><span></span></a>B', "AB\n"),
        ("hidden", 'A<a href="https://example.test"><script>hidden</script></a>B', "AB\n"),
        ("nested-text", 'A<a href="https://example.test"><span><b>Text</b></span></a>B',
         "A[Text][1]B" + reference),
        ("break", 'A<a href="https://example.test"><br></a>B', "AB\n"),
        ("image-space", 'A<a href="https://example.test"><img src="x" alt=" "></a>B', "AB\n"),
        ("empty-block", 'A<a href="https://example.test"><div></div></a>B', "AB\n"),
        ("space-block", 'A<a href="https://example.test"><div> </div></a>B', "A[\n][1]B" + reference),
        ("span-break", 'A<a href="https://example.test"><span><br></span></a>B', "A[\n][1]B" + reference),
        ("paragraph-space", 'A<a href="https://example.test"><p> </p></a>B',
         "A[\n\n\n][1]B" + reference),
        ("nested-paragraph", 'A<a href="https://example.test"><div><p> </p></div></a>B',
         "A[\n\n\n][1]B" + reference),
        ("pre-space", 'A<a href="https://example.test"><pre> </pre></a>B',
         "A[\n\n\n][1]B" + reference),
        ("blockquote-space", 'A<a href="https://example.test"><blockquote> </blockquote></a>B',
         "A[\n\n\n][1]B" + reference),
        ("header-space", 'A<a href="https://example.test"><h1> </h1></a>B',
         "A[\n\n\n][1]B" + reference),
        ("list-text", 'A<a href="https://example.test"><ul>X</ul></a>B',
         "A[\n\n* X\n][1]B" + reference),
        ("description-filter", 'A<a href="https://example.test"><dl>X</dl></a>B', "AB\n"),
        ("table-filter", 'A<a href="https://example.test"><table> </table></a>B', "AB\n"),
    )
    draft = old.home / "html-links"
    draft.mkdir()
    (draft / "manifest.toml").write_text(
        'version=1\nfrom="a@example.test"\nto=["b@example.test"]\nsubject="Link fallback"\n',
        encoding="utf-8",
    )
    for index, cli in enumerate((old, new)):
        try:
            for name, html, expected in cases:
                original = html.encode("utf-8")
                (draft / "body.html").write_bytes(original)
                archive = old.home / f"html-link-{index}-{name}.zip"
                assert cli.json("pack", str(draft), "--out", str(archive))["packed"]
                with ZipFile(archive) as packed:
                    assert packed.read("body.txt") == expected.encode("utf-8"), name
                    assert packed.read("body.html") == original
        finally:
            cli.stop()
    print("PASS HTML-only draft preserves shallow empty-anchor projection and href-less whitespace")


def compare_html_blocks(old: Cli, new: Cli) -> None:
    cases = (
        ("paragraph-empty", "A<p></p>B", "AB\n"),
        ("paragraph-space", "A<p> </p>B", "A\n\n\nB\n"),
        ("div-empty", "A<div></div>B", "AB\n"),
        ("div-space", "A<div> </div>B", "A\nB\n"),
        ("pre-empty", "A<pre></pre>B", "A\n\n\nB\n"),
        ("pre-space", "A<pre> </pre>B", "A\n\n\nB\n"),
        ("blockquote-empty", "A<blockquote></blockquote>B", "AB\n"),
        ("blockquote-space", "A<blockquote> </blockquote>B", "A\n\n\nB\n"),
        ("header-empty", "A<h1></h1>B", "A\n\n\nB\n"),
        ("header-space", "A<h1> </h1>B", "A\n\n\nB\n"),
        ("list-inline", "A<ul>X</ul>B", "A\n\n* X\nB\n"),
        ("paragraphs", "<p>A</p><p>B</p>", "A\n\nB\n"),
        ("paragraph-trailing", "<p>A</p> \n ", "A\n"),
        ("paragraph-break", "<p>A</p><br>B", "A\n\nB\n"),
        ("paragraph-empty-next", "<p>A</p><p></p>B", "A\n\nB\n"),
        ("paragraph-space-next", "<p>A</p><p> </p>B", "A\n\n\nB\n"),
        ("paragraph-div", "<p>A</p><div>B</div>C", "A\n\nB\nC\n"),
        ("div-paragraph", "<div>A</div><p>B</p>C", "A\n\nB\n\nC\n"),
        ("paragraph-list", "<p>A</p><ul><li>B</li></ul>C", "A\n\n* B\nC\n"),
        ("list-paragraph", "<ul><li>A</li></ul><p>B</p>C", "* A\n\nB\n\nC\n"),
    )
    draft = old.home / "html-blocks"
    draft.mkdir()
    (draft / "manifest.toml").write_text(
        'version=1\nfrom="a@example.test"\nto=["b@example.test"]\nsubject="Block fallback"\n',
        encoding="utf-8",
    )
    for index, cli in enumerate((old, new)):
        try:
            for name, html, expected in cases:
                original = html.encode("utf-8")
                (draft / "body.html").write_bytes(original)
                archive = old.home / f"html-block-{index}-{name}.zip"
                assert cli.json("pack", str(draft), "--out", str(archive))["packed"]
                with ZipFile(archive) as packed:
                    assert packed.read("body.txt") == expected.encode("utf-8"), name
                    assert packed.read("body.html") == original
        finally:
            cli.stop()
    print("PASS HTML-only draft preserves immediate block starts, deferred ends and inline list tails")


def check_unix_path_boundary(cli: Cli) -> None:
    if sys.platform not in ("linux", "darwin"):
        return
    literal = cli.home / "literal-\ufffd"
    create_draft(cli.home).rename(literal)
    raw = cli.home / os.fsdecode(b"literal-\xff")
    status = cli.run("--machine", "get", raw.name, code=1)
    rejected, = (json.loads(line) for line in status.stderr.splitlines())
    assert not status.stdout and rejected["data"]["code"] == "invalid_arguments"

    archive = cli.home / "out.zip"
    outcome = "amail: daemon operation failed unexpectedly; mutation outcome may be unknown\n"
    try:
        assert json.loads(cli.run("pack", ".", "--out", str(archive), cwd=literal).stdout)["packed"]
        with ZipFile(archive) as packed:
            assert packed.read("body.txt") == (literal / "body.txt").read_bytes()
        try:
            create_draft(cli.home).rename(raw)
        except OSError as error:
            if sys.platform != "darwin" or error.errno not in (errno.EILSEQ, errno.EINVAL, errno.ENOENT):
                raise
            assert not raw.exists(), "raw path unexpectedly exists after refusal"
            print("PASS native UTF-8 filename; macOS fixture filesystem refuses arbitrary bytes")
            return

        (raw / "body.txt").write_bytes(b"raw-name body")
        wrong_cwd = cli.home / "wrong-cwd.zip"
        invalid = cli.run("pack", ".", "--out", str(wrong_cwd), code=1, cwd=raw)
        assert invalid.stderr == "amail: path contains invalid UTF-8 characters\n"
        assert not invalid.stdout and not wrong_cwd.exists()
        raw_source = cli.home / "from-raw.zip"
        assert cli.json("pack", raw.name, "--out", str(raw_source))["packed"]
        with ZipFile(raw_source) as packed:
            assert packed.read("body.txt") == b"raw-name body"

        raw_archive = raw / os.fsdecode(b"output-\xfe.zip")
        result = cli.run("--machine", "pack", literal.name, "--out", str(raw_archive), code=1)
        assert not result.stdout and result.stderr == outcome
        assert raw_archive.stat().st_mode & 0o777 == 0o600
        with ZipFile(raw_archive) as packed:
            assert packed.read("body.txt") == (literal / "body.txt").read_bytes()
        assert not (literal / "output-\ufffd.zip").exists()
        assert cli.json("unpack", str(raw_archive), "--out", "restored")["unpacked"]
        assert (cli.home / "restored" / "body.txt").read_bytes() == (literal / "body.txt").read_bytes()

        raw_destination = cli.home / os.fsdecode(b"extract-\xff")
        result = cli.run("--machine", "unpack", str(raw_source), "--out", str(raw_destination), code=1)
        assert not result.stdout and result.stderr == outcome
        assert (raw_destination / "body.txt").read_bytes() == b"raw-name body"
        assert not (cli.home / "extract-\ufffd").exists()

        raw_entry = literal / "assets" / os.fsdecode(b"entry-\xff.txt")
        raw_entry.write_bytes(b"not a valid archive entry name")
        invalid = cli.run("pack", literal.name, "--out", "invalid.zip", code=1)
        assert not invalid.stdout and not (cli.home / "invalid.zip").exists()
    finally:
        cli.stop()
    print("PASS byte-native archive inputs and outputs, without changing UTF-8 filenames")


def compare_unix_home(old: Path, new: Path, scratch: Path) -> None:
    probe = scratch / os.fsdecode(b"probe-\xff")
    try:
        probe.mkdir()
    except OSError as error:
        if sys.platform != "darwin" or error.errno not in (errno.EILSEQ, errno.EINVAL, errno.ENOENT):
            raise
        shadow = scratch / "explicit-\ufffd"
        shadow.mkdir()
        for executable in (old, new):
            failed = Cli(executable, scratch).run(
                "daemon", "status", code=1, settings={"AMAIL_HOME": os.fsdecode(b"explicit-\xff")})
            assert not failed.stdout
        assert not any(shadow.iterdir()), "a refused byte path touched a different home"
        print("PASS a refused raw state path never aliases a native UTF-8 filename")
        return
    probe.rmdir()

    for mode in ("explicit", "implicit"):
        raw = scratch / os.fsdecode(mode.encode() + b"-\xff?#%")
        shadow = scratch / f"{mode}-\ufffd?#%"
        home, shadow_home = (raw, shadow) if mode == "explicit" else (raw / ".amail", shadow / ".amail")
        shadow_home.mkdir(parents=True)
        (shadow_home / "config.toml").write_text(LEGACY_PROFILE_CONFIG, encoding="utf-8")
        settings = ({"AMAIL_HOME": raw.name} if mode == "explicit"
                    else {"AMAIL_HOME": None, "HOME": str(raw), "XDG_DATA_HOME": None})
        baseline, replacement = Cli(old, scratch), Cli(new, scratch)
        try:
            for cli, peer in ((baseline, replacement), (replacement, baseline)):
                assert json.loads(cli.run("daemon", "status", settings=settings).stdout) == {"running": False}
                failed = cli.run("config", code=1, settings=settings)
                assert not failed.stdout and failed.stderr == "amail: path contains invalid UTF-8 characters\n"
                running = json.loads(peer.run("daemon", "status", settings=settings).stdout)
                assert running["running"] and running["protocol"] == 1
                assert (home / "profiles.sqlite3").is_file()
                assert json.loads(peer.run("daemon", "stop", settings=settings).stdout) == {"stopped": True}
                assert not (home / "daemon.json").exists()
            assert {item.name for item in shadow_home.iterdir()} == {"config.toml"}
        finally:
            for path in (home, shadow_home):
                if (path / "daemon.json").exists():
                    baseline.run("daemon", "stop", settings={"AMAIL_HOME": str(path)})
    for label, executable in (("reference", old), ("replacement", new)):
        base = scratch / label
        raw_home = base / os.fsdecode(b"user-\xff")
        legacy = (raw_home / "Library/Application Support/dev.moesegfault.amail" if sys.platform == "darwin"
                  else raw_home / ".local/share/amail")
        legacy.mkdir(parents=True)
        with closing(sqlite3.connect(legacy / "auth.sqlite3")) as db, db:
            db.execute("CREATE TABLE fixture(key TEXT)")
        refused = Cli(executable, scratch).run("daemon", "status", code=1,
            settings={"AMAIL_HOME": None, "HOME": str(raw_home), "XDG_DATA_HOME": None})
        assert not refused.stdout and refused.stderr == "amail: legacy migration path must be Unicode\n"
        assert (raw_home / ".amail/.legacy-migration-pending").is_file()
        assert not (raw_home / ".amail/auth.sqlite3").exists()
    print("PASS raw AMAIL_HOME and HOME retain Rust daemon startup, cross-runtime stop and path serialization")


def compare_home_traversal(old: Path, new: Path, scratch: Path) -> None:
    physical_roots = [scratch / "physical"]
    if sys.platform == "linux":
        physical_roots.append(scratch / os.fsdecode(b"physical-\xff"))
    baseline, replacement = Cli(old, scratch), Cli(new, scratch)
    for index, physical in enumerate(physical_roots):
        lexical = scratch / f"lexical-{index}"
        target = physical / "target"
        target.mkdir(parents=True)
        shadow, state = lexical / "state", physical / "state"
        shadow.mkdir(parents=True)
        state.mkdir()
        (lexical / "link").symlink_to(target, target_is_directory=True)
        (shadow / "config.toml").write_text("yolo = false\n", encoding="utf-8")
        (state / "config.toml").write_text(LEGACY_PROFILE_CONFIG, encoding="utf-8")
        create_draft(lexical)
        draft = create_draft(physical)
        body = b"physical draft\n"
        (draft / "body.txt").write_bytes(body)
        (lexical / "archive.zip").write_bytes(b"untouched lexical file")
        route = lexical / "link" / ".."
        home, archive, unpacked = (route / part for part in ("state", "archive.zip", "unpacked"))
        settings = {"AMAIL_HOME": str(home)}
        try:
            baseline.run("profile", "create", "path-handoff", settings=settings)
            assert json.loads(replacement.run("daemon", "status", settings=settings).stdout)["running"]
            replacement.run("daemon", "stop", settings=settings)
            actual = json.loads(replacement.run("config", settings=settings).stdout)
            assert actual["home"] == str(home) and actual["yolo"] is True
            profiles = json.loads(replacement.run("profile", "list", settings=settings).stdout)["profiles"]
            assert any(row["name"] == "path-handoff" for row in profiles)
            packed = replacement.run("pack", str(route / "draft"), "--out", str(archive), settings=settings)
            assert json.loads(packed.stdout) == {"packed": True, "path": str(archive)}
            with ZipFile(physical / "archive.zip") as zipped:
                assert zipped.read("body.txt") == body
            restored = replacement.run("unpack", str(archive), "--out", str(unpacked), settings=settings)
            assert json.loads(restored.stdout)["path"] == str(unpacked)
            assert (physical / "unpacked/body.txt").read_bytes() == body
            assert not (lexical / "unpacked").exists()
            assert (lexical / "archive.zip").read_bytes() == b"untouched lexical file"
            assert json.loads(baseline.run("daemon", "status", settings=settings).stdout)["running"]
            baseline.run("daemon", "stop", settings=settings)
            assert {item.name for item in shadow.iterdir()} == {"config.toml"}
        finally:
            if (state / "daemon.json").exists():
                baseline.run("daemon", "stop", settings=settings)

    for label, cli in (("reference", baseline), ("replacement", replacement)):
        base = scratch / label
        prefix = base / "missing"
        request = prefix / ".." / "state"
        assert json.loads(cli.run("daemon", "status", settings={"AMAIL_HOME": str(request)}).stdout) == {"running": False}
        assert prefix.is_dir() and (base / "state/bin").is_dir()
        parent = base / "searchable"
        (parent / "child").mkdir(parents=True)
        parent.chmod(0o300)
        try:
            request = parent / "child" / ".." / "state"
            assert json.loads(cli.run("daemon", "status", settings={"AMAIL_HOME": str(request)}).stdout) == {"running": False}
            assert (parent / "state/bin").is_dir()
        finally:
            parent.chmod(0o700)
    print("PASS physical parent traversal preserves profile handoff, archive bytes and reported path spelling")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--candidate-version", default="0.4.0")
    parser.add_argument("--split", action="store_true", help="also verify the adjacent amaild installation")
    args = parser.parse_args()
    scratch = ROOT / ".temp" / "ci" / "rewrite"
    scratch.mkdir(parents=True, exist_ok=True)
    old_exe = args.reference.resolve(strict=True)
    new_exe = args.candidate.resolve(strict=True)
    if args.split:
        if __package__:
            from .split_contract import verify
        else:
            from split_contract import verify
        verify(new_exe, args.candidate_version, scratch)
    if tuple(map(int, args.candidate_version.split("."))) >= (0, 5, 0):
        with tempfile.TemporaryDirectory(prefix="embedded-skill-", dir=scratch) as directory:
            skill_tools(new_exe, args.candidate_version, Path(directory))
        with tempfile.TemporaryDirectory(prefix="agent-workflows-", dir=scratch) as directory:
            agent_workflows(new_exe, Path(directory))
    with tempfile.TemporaryDirectory(prefix="config-", dir=scratch) as directory:
        home = Path(directory)
        compare_config_read(Cli(old_exe, home), Cli(new_exe, home))
        if tuple(map(int, args.candidate_version.split("."))) >= (0, 5, 0):
            config_tools(Cli(new_exe, home))
        (home / "config.toml").write_text("yolo = true\n", encoding="utf-8")
        compare_origin_config(Cli(old_exe, home), Cli(new_exe, home))
    with tempfile.TemporaryDirectory(prefix="state-", dir=scratch) as directory:
        home = Path(directory)
        (home / "config.toml").write_text(LEGACY_PROFILE_CONFIG, encoding="utf-8")
        old, new = Cli(old_exe, home), Cli(new_exe, home)
        compare_offline(old, new, args.candidate_version)
        compare_handoff(old, new)
        compare_preformatted_tabs(old, new)
        compare_html_lists(old, new)
        compare_html_links(old, new)
        compare_html_blocks(old, new)
    if sys.platform in ("linux", "darwin"):
        with tempfile.TemporaryDirectory(prefix="unix-home-", dir=scratch) as directory:
            root = Path(directory)
            compare_unix_home(old_exe, new_exe, root)
            compare_home_traversal(old_exe, new_exe, root)
        for executable in (old_exe, new_exe):
            with tempfile.TemporaryDirectory(prefix="unix-argv-", dir=scratch) as directory:
                home = Path(directory)
                (home / "config.toml").write_text("yolo = true\n", encoding="utf-8")
                check_unix_path_boundary(Cli(executable, home))


if __name__ == "__main__":
    main()
