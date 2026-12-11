"""Exercise the actual C# Native AOT CLI and TS Worker via isolated HTTPS."""

from __future__ import annotations

import argparse
from base64 import b64encode
from collections.abc import Iterator
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import selectors
import shutil
import ssl
import subprocess
import tempfile
import tomllib
from typing import Any, TextIO
from urllib.parse import quote
from urllib.request import build_opener, HTTPSHandler, ProxyHandler, Request
from zipfile import ZipFile

from tls_fixture import generate

ROOT = Path(__file__).resolve().parents[2]
SCRATCH = ROOT / ".temp/ci/rewrite"
OWN_ID = "a0000000-0000-4000-8000-000000000001"
FOREIGN_ID = "a0000000-0000-4000-8000-000000000002"
MAILBOX = "runtime-parity@mail-staging.moesegfault.dev"
SUBJECT = "Runtime parity 測試"
TEXT = b"first line\r\nsecond line\n"
BINARY_BYTES = bytes(range(256))
TOKEN = "amail-cli-staging"
SEND_RECIPIENT = "parity@outbound.example.test"
BLOCKED_ID = "a0000000-0000-4000-8000-000000000003"
BLOCKLIST_MAILBOX = "runtime-allow@mail-staging.moesegfault.dev"
BLOCKLIST_OWN_ID = "a0000000-0000-4000-8000-000000000004"
BLOCKLIST_HIDDEN_ID = "a0000000-0000-4000-8000-000000000005"
HEADLESS_SUBJECT = "Headless policy accepted"
HEADLESS_FROM_NAME = '发布, "报告" — Café e\u0301 🐾'
HEADLESS_OVERRIDE_NAME = "Release 日本語"
HEADLESS_RECIPIENTS = ("to@outbound.example.test", "cc@outbound.example.test", "bcc@outbound.example.test")
BLOCKED_RECIPIENT = "blocked@outbound.example.test"


PROVIDER_ADAPTER: str = r'''
import MailApi from "./checked-api.mjs";
export default class EmailFixture extends MailApi {
  constructor(ctx, env) {
    super(ctx, {...env, EMAIL: {
      async send(message) {
        const attachment = message.attachments?.[0];
        const response = await env.TEST_PROVIDER.fetch("https://fixture.invalid/send", {
          method: "POST",
          body: JSON.stringify({
            from: message.from, to: message.to, cc: message.cc, bcc: message.bcc,
            subject: message.subject, text: message.text,
            attachment: attachment && {
              filename: attachment.filename, type: attachment.type, bytes: Array.from(attachment.content),
            },
          }),
        });
        if (!response.ok) throw new Error("fixture provider response unavailable");
        return await response.json();
      },
    }});
  }
}
'''

BRIDGE: str = r'''
import assert from "node:assert/strict";
import { createHash, generateKeyPairSync, sign } from "node:crypto";
import { readFileSync } from "node:fs";
import { createServer } from "node:https";
import { createRequire } from "node:module";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
const root = process.env.FIXTURE_ROOT;
const require = createRequire(join(root, "workers/ts/package.json"));
const { Miniflare, convertV4MiniflareOptions } = createRequire(require.resolve("wrangler/package.json"))("miniflare");
const { applyMigrations, seedResourceAccount } = await import(pathToFileURL(join(root, "infra/tests/worker-boundary/migration-fixture.mjs")));
const workerIssuer = "https://identity-staging.moesegfault.dev";
const client = "amail-cli-staging";
const user = "runtime-parity-fixture";
const ownId = "a0000000-0000-4000-8000-000000000001";
const foreignId = "a0000000-0000-4000-8000-000000000002";
const mailbox = "runtime-parity@mail-staging.moesegfault.dev";
const recipient = "parity@outbound.example.test";
const outbound = process.env.FIXTURE_OUTBOUND === "1";
const headless = process.env.FIXTURE_HEADLESS === "1";
const blocklistMailbox = "runtime-allow@mail-staging.moesegfault.dev";
const blockedSender = "blocked@example.test";
const headlessSubject = "Headless policy accepted";
let sendAttempts = 0;

const providerCalls = [];
let dropAccepted = false;
let droppedAccepted = 0;
const { privateKey, publicKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
const jwks = { keys: [{ ...publicKey.export({ format: "jwk" }), kid: "fixture", alg: "RS256", use: "sig" }] };
const encode = value => Buffer.from(JSON.stringify(value)).toString("base64url");
function token(issuer, use, nonce) {
  const now = Math.floor(Date.now() / 1000);
  const text = `${encode({alg: "RS256", kid: "fixture"})}.${encode({
    iss: issuer, sub: user, aud: client, token_use: use, exp: now + 600, iat: now, ...(nonce ? {nonce} : {}),
  })}`;
  return `${text}.${sign("RSA-SHA256", Buffer.from(text), privateKey).toString("base64url")}`;
}
let egress = 0;
const runtime = new Miniflare(convertV4MiniflareOptions({ cf: false, workers: [{
  name: "native-two-runtime-fixture",
  ...(outbound ? {
    modulesRoot: root,
    modules: [
      {type: "ESModule", path: join(root, "provider-adapter.mjs"), contents: process.env.FIXTURE_PROVIDER_ADAPTER},
      {type: "ESModule", path: join(root, "checked-api.mjs"), contents: readFileSync(process.env.FIXTURE_WORKER, "utf8")},
    ],
    serviceBindings: {
      async TEST_PROVIDER(request) {
        assert.equal(request.url, "https://fixture.invalid/send");
        const data = await request.json();
        providerCalls.push(data);
        return data.subject === "Runtime outbound accepted" || headless && data.subject === headlessSubject ?
          Response.json({messageId: "fixture-provider-id"}) : new Response(null, {status: 502});
      },
    },
  } : {modules: true, scriptPath: process.env.FIXTURE_WORKER}),
  compatibilityDate: process.env.FIXTURE_COMPAT_DATE,
  d1Databases: ["MAIL_DB"], r2Buckets: ["MAIL_BODIES"],
  bindings: {
    IDENTITY_ISSUER: workerIssuer, OIDC_CLIENT_ID: client,
    MAIL_DOMAIN: "mail-staging.moesegfault.dev", MAIL_TMP_DOMAIN: "tmpaddr-staging.moesegfault.dev"
  },
  async outboundService(request) {
    if (request.url === `${workerIssuer}/.well-known/openid-configuration`)
      return Response.json({issuer: workerIssuer, jwks_uri: `${workerIssuer}/jwks`});
    if (request.url === `${workerIssuer}/jwks`) return Response.json(jwks);
    egress++;
    throw new Error("nonfixture network egress denied");
  },
}] }));
const db = await runtime.getD1Database("MAIL_DB", "native-two-runtime-fixture");
const bucket = await runtime.getR2Bucket("MAIL_BODIES", "native-two-runtime-fixture");
await applyMigrations(db, process.env.FIXTURE_MIGRATIONS);
await seedResourceAccount(db, workerIssuer, user);
const address = db.prepare("INSERT INTO addresses(address,local_part,owner_iss,owner_sub,slot,state,created_at) VALUES (?, ?, ?, ?, ?, 'active', 1)");
await address.bind(mailbox, "runtime-parity", workerIssuer, user, 0).run();
await seedResourceAccount(db, workerIssuer, "foreign");
await address.bind("foreign@mail-staging.moesegfault.dev", "foreign", workerIssuer, "foreign", 0).run();
const zip = readFileSync(process.env.FIXTURE_ARCHIVE);
await bucket.put("messages/archive.zip", zip);
const query = db.prepare("INSERT INTO messages(id,address,owner_iss,owner_sub,direction,sender,recipients_json,subject,body_text,metadata_json,received_at,has_html,has_text,attachment_count,r2_key,size_bytes) VALUES(?,?,?,?,'inbound','origin@example.test','[]',?,'integration text','{}',unixepoch(),0,1,1,'messages/archive.zip',?)");
await query.bind(ownId, mailbox, workerIssuer, user, "Runtime parity 測試", zip.length).run();
await query.bind(foreignId, "foreign@mail-staging.moesegfault.dev", workerIssuer, "foreign", "Invisible subject", zip.length).run();
if (headless) {
  await db.prepare("UPDATE resource_accounts SET grandfathered_addresses=2 WHERE owner_iss=? AND owner_sub=?")
    .bind(workerIssuer, user).run();
  await address.bind(blocklistMailbox, "runtime-allow", workerIssuer, user, 1).run();
  const extra = db.prepare("INSERT INTO messages(id,address,owner_iss,owner_sub,direction,sender,recipients_json,subject,body_text,metadata_json,received_at,has_html,has_text,attachment_count,r2_key,size_bytes) VALUES(?,?,?,?,'inbound',?,'[]',?,'integration text','{}',unixepoch(),0,1,1,'messages/archive.zip',?)");
  await db.batch([
    extra.bind("a0000000-0000-4000-8000-000000000003", mailbox, workerIssuer, user, blockedSender, "Runtime parity hidden", zip.length),
    extra.bind("a0000000-0000-4000-8000-000000000004", blocklistMailbox, workerIssuer, user, "other@example.test", "Blocklist visible", zip.length),
    extra.bind("a0000000-0000-4000-8000-000000000005", blocklistMailbox, workerIssuer, user, blockedSender, "Blocklist hidden", zip.length),
  ]);
  if (outbound) {
    // All four release checks are simulated only in this isolated fixture.
    const contract = "1191f210-ec3f-4df1-9521-a8d2dde0356b";
    await db.batch([
      db.prepare(`INSERT INTO role_contact_policy VALUES
        (1,1,?,'fixture','apex-abuse','apex-postmaster','mail-abuse','mail-postmaster','fixture','headless',unixepoch())`).bind(contract),
      db.prepare(`INSERT INTO role_contact_health VALUES
        (1,?,'healthy',unixepoch(),unixepoch()+21600,'headless')`).bind(contract),
      db.prepare(`UPDATE send_release_gates SET feedback_verified=1,delivery_canary_verified=1,preview_reviewed=1,
        abuse_contact_verified=1,abuse_contact_contract_id=? WHERE id=1`).bind(contract),
      db.prepare("UPDATE send_policy SET state='allowed' WHERE scope='global'"),
    ]);
  }
}

let grant;
let issuer;
let exchanges = 0;
let revoked = 0;
const deviceGrant = "urn:ietf:params:oauth:grant-type:device_code";
let deviceApproved = false;
let deviceExchanges = 0;
let deviceRevoked = 0;
let leaseRenewals = 0;
let leaseAcquisitions = 0;
const respond = (res, code, value) => {
  res.writeHead(code, {"content-type": "application/json"});
  res.end(JSON.stringify(value));
};
const server = createServer({
  key: readFileSync(join(process.env.FIXTURE_CERT, "key.pem")),
  cert: readFileSync(join(process.env.FIXTURE_CERT, "certificate.pem")),
}, async (req, res) => {
  try {
    const url = new URL(req.url, issuer);
    if (url.pathname === "/.well-known/openid-configuration") {
      respond(res, 200, {issuer, authorization_endpoint: `${issuer}/authorize`, token_endpoint: `${issuer}/token`,
        revocation_endpoint: `${issuer}/revoke`, jwks_uri: `${issuer}/jwks`,
        device_authorization_endpoint: `${issuer}/device`,
        grant_types_supported: ["authorization_code", deviceGrant],
        code_challenge_methods_supported: ["S256"], authorization_response_iss_parameter_supported: true});
      return;
    }
    if (url.pathname === "/jwks") return respond(res, 200, jwks);
    if (url.pathname === "/authorize") {
      grant = Object.fromEntries(url.searchParams);
      assert.equal(grant.client_id, client);
      assert.equal(grant.code_challenge_method, "S256");
      const callback = new URL(grant.redirect_uri);
      assert.equal(callback.hostname, "127.0.0.1");
      callback.search = new URLSearchParams({state: grant.state, iss: issuer, code: "runtime-fixture-code"});
      res.writeHead(302, {location: callback.toString()});
      res.end();
      return;
    }
    const parts = [];
    let size = 0;
    for await (const part of req) {
      size += part.length;
      if (size > 64 * 1024) return respond(res, 413, {code: "fixture_body_limit"});
      parts.push(part);
    }
    const data = Buffer.concat(parts);
    if (url.pathname === "/device") {
      assert.equal(new URLSearchParams(data.toString()).get("client_id"), client);
      deviceApproved = false;
      return respond(res, 200, {device_code: "runtime-device-fixture", user_code: "TEST-1234",
        verification_uri: `${issuer}/fixture/device-review`, interval: 1, expires_in: 30});
    }
    if (url.pathname === "/fixture/device-review") {
      assert.equal(new URLSearchParams(data.toString()).get("user_code"), "TEST-1234");
      deviceApproved = true;
      return respond(res, 200, {approved: true});
    }
    if (url.pathname === "/token") {
      const values = new URLSearchParams(data.toString());
      if (values.get("grant_type") === deviceGrant) {
        assert.equal(values.get("client_id"), client);
        assert.equal(values.get("device_code"), "runtime-device-fixture");
        if (!deviceApproved) return respond(res, 400, {error: "authorization_pending"});
        deviceExchanges++;
        return respond(res, 200, {token_type: "Bearer", id_token: token(issuer, "id"),
          access_token: token(workerIssuer, "access"), refresh_token: "runtime-device-refresh", expires_in: 600});
      }
      assert.equal(values.get("grant_type"), "authorization_code");
      assert.equal(values.get("code"), "runtime-fixture-code");
      assert.equal(values.get("client_id"), client);
      assert.equal(values.get("redirect_uri"), grant.redirect_uri);
      assert.equal(createHash("sha256").update(values.get("code_verifier")).digest("base64url"), grant.code_challenge);
      exchanges++;
      return respond(res, 200, {token_type: "Bearer", id_token: token(issuer, "id", grant.nonce),
        access_token: token(workerIssuer, "access"), refresh_token: "runtime-fixture-refresh", expires_in: 600});
    }
    if (url.pathname === "/revoke") {
      const refresh = new URLSearchParams(data.toString()).get("token");
      if (refresh === "runtime-device-refresh") deviceRevoked++;
      else {
        assert.equal(refresh, "runtime-fixture-refresh");
        revoked++;
      }
      return respond(res, 200, {});
    }
    if (url.pathname === "/fixture/evidence") {
      const row = await db.prepare("SELECT is_read, deleted_at FROM messages WHERE id=?").bind(ownId).first();
      const send = outbound ? {
        calls: providerCalls, dropped: droppedAccepted,
        journals: (await db.prepare("SELECT idem_key, state, provider_id FROM send_requests ORDER BY idem_key").all()).results,
      } : null;
      return respond(res, 200, {egress, exchanges, revoked, row, send, deviceExchanges, deviceRevoked,
        leaseRenewals, leaseAcquisitions, sendAttempts});
    }
    if (outbound && url.pathname === "/fixture/arm-send" && req.method === "POST") {
      const mode = data.toString();
      assert.ok(mode === "drop-accepted" || mode === "ambiguous");
      assert.equal(providerCalls.length, mode === "drop-accepted" ? 0 : 1);
      await db.prepare(`UPDATE send_release_gates SET canary_owner_iss=?1,canary_owner_sub=?2,
        canary_recipient_sha256=?3,canary_expires_at=unixepoch()+600,canary_used_by=NULL
        WHERE id=1 AND EXISTS(SELECT 1 FROM send_policy WHERE scope='global' AND state='held')`)
        .bind(workerIssuer, user, createHash("sha256").update(recipient).digest("hex")).run();
      dropAccepted = mode === "drop-accepted";
      return respond(res, 200, {ready: true});
    }
    assert.ok(url.pathname.startsWith("/v1/"), url.pathname);
    const headers = new Headers();
    for (const [key, value] of Object.entries(req.headers))
      if (!["host", "connection", "transfer-encoding"].includes(key))
        headers.set(key, String(value));
    if (url.pathname === "/v1/messages/send" && req.method === "POST") sendAttempts++;
    const response = await runtime.dispatchFetch(`https://mail.invalid${url.pathname}${url.search}`, {
      method: req.method, headers, ...(data.length > 0 ? {body: data} : {}),
    });
    if (response.ok && headers.has("x-amail-lease-session")) {
      if (url.pathname === "/v1/leases/renew") leaseRenewals++;
      if (url.pathname === "/v1/leases/acquire") {
        leaseAcquisitions++;
        // Advertise an approaching deadline so the CLI renews during the journey.
        // The real API still admits, fences, and renews the lease in D1.
        const lease = await response.json();
        return respond(res, response.status, {...lease, expires_at: Math.floor(Date.now() / 1000) + 30});
      }
    }
    const reply = Object.fromEntries(response.headers);
    for (const key of ["connection", "transfer-encoding", "content-encoding", "content-length"]) delete reply[key];
    const bytes = Buffer.from(await response.arrayBuffer());
    if (dropAccepted && url.pathname === "/v1/messages/send" && response.status === 202) {
      dropAccepted = false;
      droppedAccepted++;
      assert.ok(bytes.length > 5);
      res.writeHead(response.status, {...reply, "content-length": bytes.length});
      res.write(bytes.subarray(0, 5));
      setTimeout(() => res.destroy(), 20);
      return;
    }
    res.writeHead(response.status, reply);
    res.end(bytes);
  } catch (error) {
    console.error(error);
    respond(res, 500, {code: "fixture_failure"});
  }
});
server.setTimeout(15_000);
server.listen(0, "127.0.0.1", () => {
  issuer = `https://localhost:${server.address().port}`;
  console.log(issuer);
});
process.on("SIGTERM", async () => {
  server.close();
  await runtime.dispose();
  process.exit(0);
});
'''


def wait_line(process: subprocess.Popen[str], timeout: float) -> str:
    assert process.stdout is not None
    with selectors.DefaultSelector() as read:
        read.register(process.stdout, selectors.EVENT_READ)
        if not read.select(timeout):
            raise RuntimeError("fixture failed to produce expected initial line")
        line = process.stdout.readline().strip()
    if not line:
        raise RuntimeError("fixture exited before producing expected initial line")
    return line


def make_archive(output: Path) -> None:
    with ZipFile(output, "w") as zip:
        zip.writestr("manifest.toml", 'version=1\nkind="received"\n')
        zip.writestr("body.txt", TEXT)
        zip.writestr("assets/octet.bin", BINARY_BYTES)


def digest(path: Path) -> str:
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def headless_journey(binary: Path, origin: str, certificate: Path, home: Path, *, outbound: bool) -> list[str]:
    tls = ssl.create_default_context(cafile=str(certificate))
    local = build_opener(ProxyHandler({}), HTTPSHandler(context=tls))
    credentials = home / "credentials"
    credentials.mkdir(mode=0o700)
    key = credentials / "amail-vault-key"
    vault_key = os.urandom(32)
    with key.open("xb") as file:
        os.chmod(key, 0o600)
        file.write(vault_key)
    config = home / "config.toml"
    policy = (
        '[policy]\ndefault = "forbid"\n'
        f'[[mailbox]]\naddress = "{MAILBOX.upper()}"\nactions = ["mark", "export"]\n'
        f'read_from = ["origin@example.test"]\nsend_to = {json.dumps(HEADLESS_RECIPIENTS)}\n'
        f'from_name = {json.dumps(HEADLESS_FROM_NAME, ensure_ascii=False)}\n'
        'max_daily_deliveries = 3\n'
        f'[[mailbox]]\naddress = "{BLOCKLIST_MAILBOX}"\ndefault = "allow"\n'
        'actions = ["delete", "export"]\nread_from = ["blocked@example.test"]\n'
        f'send_to = ["{BLOCKED_RECIPIENT}"]\n'
    )
    config.write_text(f"[credentials]\nkey_file = {json.dumps(str(key))}\n" + policy, encoding="utf-8")
    env = {
        "PATH": os.defpath, "HOME": str(home), "AMAIL_HOME": str(home),
        "AMAIL_API_BASE": origin, "AMAIL_ISSUER": origin, "AMAIL_CLIENT_ID": TOKEN,
        "AMAIL_TELEMETRY": "off", "AMAIL_TERMINAL_ID": "headless-fixture",
        "SSL_CERT_FILE": str(certificate),
    }

    def request(*args: str, status: int = 0, terminal: str = "headless-fixture",
                overrides: dict[str, str] | None = None) -> list[Any]:
        selected = env | {"AMAIL_TERMINAL_ID": terminal} | (overrides or {})
        result = subprocess.run([binary, *args], cwd=home, env=selected, timeout=30,
                                capture_output=True, text=True, encoding="utf-8")
        assert result.returncode == status, (args, result.stderr, result.stdout)
        assert "/authorize/" not in result.stderr, "lease mode unexpectedly asked for local approval"
        return [json.loads(line) for line in (result.stdout if status == 0 else result.stderr).splitlines()]

    def rejected(code: str, *args: str, terminal: str = "headless-fixture") -> dict[str, Any]:
        records = request("--machine", *args, status=1, terminal=terminal)
        error = records[-1]["data"]
        assert error["code"] == code, records
        return error

    def evidence() -> dict[str, Any]:
        with local.open(origin + "/fixture/evidence", timeout=15) as result:
            return json.load(result)

    def draft(name: str, recipients: tuple[str, ...], *, sender_name: str | None = None) -> Path:
        source = home / Path(name).stem
        source.mkdir()
        target = home / name
        to, cc, bcc = recipients
        explicit_name = "" if sender_name is None else f"from_name = {json.dumps(sender_name, ensure_ascii=False)}\n"
        manifest = (
            f"version=1\nfrom='{MAILBOX}'\n{explicit_name}to=['{to}']\ncc=['{cc}']\nbcc=['{bcc}']\n"
            f"subject='{HEADLESS_SUBJECT}'\n"
        )
        (source / "manifest.toml").write_text(manifest, encoding="utf-8")
        (source / "body.txt").write_text("Synthetic envelope policy journey.\n", encoding="utf-8")
        assert request("pack", str(source), "-o", str(target), terminal=writer)[0]["packed"]
        with ZipFile(target) as archive:
            snapshot = tomllib.loads(archive.read("manifest.toml").decode("utf-8"))
        assert snapshot["from"] == MAILBOX
        assert snapshot["from_name"] == (HEADLESS_FROM_NAME if sender_name is None else sender_name)
        assert (source / "manifest.toml").read_text(encoding="utf-8") == manifest
        return target

    try:
        initial = digest(config)
        assert request("config", "path") == [{"path": str(config)}]
        assert request("config", "check") == [{"path": str(config), "valid": True, "bypass": False}]
        shown = request("config", "show")[0]
        assert shown["policy"]["default"] == "forbid" and shown["credential_backend"] == "file"
        assert not shown["bypass"] and not shown["legacy_profiles"]
        rules = {rule["address"]: rule for rule in shown["policy"]["mailboxes"]}
        assert rules[MAILBOX] == {
            "address": MAILBOX, "default": "forbid", "actions": ["mark", "export"],
            "read_from": ["origin@example.test"], "send_to": sorted(HEADLESS_RECIPIENTS),
            "max_daily_deliveries": 3, "from_name": HEADLESS_FROM_NAME,
        }, rules
        assert rules[BLOCKLIST_MAILBOX] == {
            "address": BLOCKLIST_MAILBOX, "default": "allow", "actions": ["delete", "export"],
            "read_from": ["blocked@example.test"], "send_to": [BLOCKED_RECIPIENT],
        }, rules
        assert request("--yolo", "config", "show")[0]["bypass"]
        assert digest(config) == initial and not (home / "auth.sqlite3").exists()
        assert not request("daemon", "status")[0]["running"]

        with running([str(binary), "login", "--device-code", "--no-browser"], env, cwd=home) as cli:
            prompt = json.loads(wait_line(cli, 25))
            assert prompt["verification_uri"] == origin + "/fixture/device-review"
            assert prompt["user_code"] == "TEST-1234"
            with local.open(Request(prompt["verification_uri"], data=b"user_code=TEST-1234"), timeout=15) as result:
                assert json.load(result) == {"approved": True}
            stdout, stderr = cli.communicate(timeout=20)
            assert cli.returncode == 0 and json.loads(stdout)["authenticated"], stderr

        vault = home / "auth.sqlite3"
        assert vault.stat().st_mode & 0o777 == 0o600
        persisted = digest(vault)
        assert request("daemon", "stop")[0]["stopped"]
        key.write_bytes(bytes(value ^ 0xff for value in vault_key))
        rejected("credential_key_mismatch", "auth", "status")
        assert digest(vault) == persisted, "wrong vault key changed the original OAuth session"
        assert request("daemon", "stop")[0]["stopped"]
        key.write_bytes(vault_key)
        env["CREDENTIALS_DIRECTORY"] = str(credentials)
        config.write_text('[credentials]\nbackend = "file"\n' + policy, encoding="utf-8")
        assert request("auth", "status")[0]["authenticated"]
        assert not (home / "profiles.sqlite3").exists()

        reader = "headless-second-reader"
        writer = "headless-writer"
        acquired = request("mailbox", "acquire", MAILBOX, "--mode", "read")[0]
        assert acquired["address"] == MAILBOX and acquired["mode"] == "read"
        assert "lease_token" not in acquired
        # The daemon's configured origin wins over the launcher IPC context.
        results = request("search", "--title", "Runtime parity",
                          overrides={"AMAIL_API_BASE": "https://127.0.0.1:1"})
        assert [row["id"] for row in results] == [OWN_ID], results
        assert evidence()["leaseRenewals"] >= 1, "search did not renew its approaching read lease"
        assert [row["id"] for row in request("sync")] == [OWN_ID]
        sync_out = home / "sync-archives"
        assert [row["id"] for row in request("sync", "--out-dir", str(sync_out))] == [OWN_ID]
        assert sorted(path.name for path in sync_out.iterdir()) == [f"{OWN_ID}.zip"]
        with ZipFile(sync_out / f"{OWN_ID}.zip") as fetched:
            assert fetched.read("body.txt") == TEXT
        assert request("get", OWN_ID)[0]["id"] == OWN_ID
        rejected("not_found", "get", BLOCKED_ID)
        archive = home / "forbidden.zip"
        rejected("not_found", "read", BLOCKED_ID, "--out", str(archive))
        assert not archive.exists(), "read wrote an archive from a blocked sender"

        assert request("mailbox", "acquire", BLOCKLIST_MAILBOX)[0]["mode"] == "read"
        assert {row["id"] for row in request("sync")} == {OWN_ID, BLOCKLIST_OWN_ID}
        assert request("get", BLOCKLIST_OWN_ID)[0]["id"] == BLOCKLIST_OWN_ID
        rejected("not_found", "get", BLOCKLIST_HIDDEN_ID)
        rejected("not_found", "read", BLOCKLIST_OWN_ID, "--out", str(archive))
        assert not archive.exists(), "read wrote an archive without export authority"
        assert request("mailbox", "release", BLOCKLIST_MAILBOX)[0]["released"]
        rejected("mailbox_policy_forbidden", "mailbox", "acquire", "foreign@mail-staging.moesegfault.dev")

        saved = digest(config)
        rejected("not_found", "--yolo", "get", OWN_ID, terminal=writer)
        rejected("mailbox_in_use", "--yolo", "mailbox", "acquire", MAILBOX, "--mode", "write", terminal=writer)
        assert request("--yolo", "get", BLOCKED_ID)[0]["id"] == BLOCKED_ID
        rejected("not_found", "get", BLOCKED_ID)
        assert digest(config) == saved and not request("config", "show")[0]["bypass"]

        assert request("mailbox", "acquire", MAILBOX, terminal=reader)[0]["mode"] == "read"
        rejected("mailbox_in_use", "mailbox", "acquire", MAILBOX, "--mode", "write", terminal=writer)
        assert request("mailbox", "release", MAILBOX)[0]["released"]
        rejected("mailbox_in_use", "mailbox", "acquire", MAILBOX, "--mode", "write", terminal=writer)
        assert request("mailbox", "release", MAILBOX, terminal=reader)[0]["released"]
        assert request("mailbox", "acquire", MAILBOX, "--mode", "write", terminal=writer)[0]["mode"] == "write"
        rejected("mailbox_in_use", "mailbox", "acquire", MAILBOX, terminal=reader)
        assert request("mark", OWN_ID, "--read", terminal=writer)[0]["read"]
        rejected("not_found", "delete", OWN_ID, terminal=writer)
        assert request("get", OWN_ID, terminal=writer)[0]["id"] == OWN_ID
        assert not request("mark", OWN_ID, "--unread", terminal=writer)[0]["read"]

        for index, field in enumerate(("to", "cc", "bcc")):
            envelope = list(HEADLESS_RECIPIENTS)
            envelope[index] = BLOCKED_RECIPIENT
            payload = draft(f"forbidden-{field}.zip", tuple(envelope))
            error = rejected("mailbox_policy_forbidden", "send", str(payload), terminal=writer)
            assert error["details"]["recipient"] == BLOCKED_RECIPIENT, error
        assert evidence()["sendAttempts"] == 0, "denied envelope reached the Mail API"
        payload = draft("accepted-envelope.zip", HEADLESS_RECIPIENTS)
        override = draft("override-sender.zip", HEADLESS_RECIPIENTS, sender_name=HEADLESS_OVERRIDE_NAME)
        draft("address-only.zip", HEADLESS_RECIPIENTS, sender_name="")
        if outbound:
            key_one = "b0000000-0000-4000-8000-000000000001"
            key_two = "b0000000-0000-4000-8000-000000000002"
            key_three = "b0000000-0000-4000-8000-000000000003"

            def send(*flags: str, key: str, bundle: Path = payload) -> dict[str, Any]:
                return request(*flags, "send", str(bundle), "--idempotency-key", key, terminal=writer)[0]

            def cap(key: str, used: int) -> None:
                error = rejected("mailbox_policy_daily_limit", "send", str(payload),
                                 "--idempotency-key", key, terminal=writer)
                details = error["details"]
                assert details["scope"] == "mailbox" and details["limit"] == 3 and details["used"] == used, error

            accepted = send(key=key_one)
            assert accepted["state"] == "accepted", accepted
            detail = request("get", accepted["id"], terminal=writer)[0]
            assert detail["from"] == MAILBOX and detail["metadata"]["from_name"] == HEADLESS_FROM_NAME, detail
            replay = send(key=key_one)
            assert replay["state"] == "accepted" and replay["id"] == accepted["id"], (accepted, replay)
            cap(key_two, used=3)
            bypassed = send("--yolo", key=key_two, bundle=override)
            assert bypassed["state"] == "accepted" and bypassed["id"] != accepted["id"], bypassed
            cap(key_three, used=6)
            calls = evidence()["send"]["calls"]
            assert len(calls) == 2, calls
            for call, name in zip(calls, (HEADLESS_FROM_NAME, HEADLESS_OVERRIDE_NAME), strict=True):
                assert call["subject"] == HEADLESS_SUBJECT and call["from"] == {"email": MAILBOX, "name": name}, calls
                for field, destination in zip(("to", "cc", "bcc"), HEADLESS_RECIPIENTS, strict=True):
                    assert call[field] == [destination], calls
            assert evidence()["sendAttempts"] == 3
        else:
            rejected("send_held", "send", str(payload), terminal=writer)
            assert evidence()["sendAttempts"] == 1
        assert request("mailbox", "release", MAILBOX, terminal=writer)[0]["released"]

        assert not request("auth", "logout")[0]["authenticated"]
        assert not request("auth", "status")[0]["authenticated"]
        final = evidence()
        assert final["deviceExchanges"] == final["deviceRevoked"] == 1 and final["egress"] == 0, final
        assert final["leaseAcquisitions"] == 4 and final["leaseRenewals"] >= 1, final
        assert final["row"] == {"is_read": 0, "deleted_at": None}, final
        return [
            "config path, check and resolved mailbox rules work offline before login",
            "headless device login supports file and service key provisioning; wrong key preserves the session",
            "two readers share and renew a mailbox lease; a writer waits and then excludes readers",
            "allowlist and blocklist sender scopes cover sync, search, details and archives",
            "daemon origin is fixed; a one-shot YOLO leaves config intact and still needs a compatible lease",
            "forbidden mutations stay unapplied and each To/Cc/Bcc recipient is checked before submission",
            "pack snapshots a configured display name; per-draft name and address-only overrides win",
            ("the full envelope reaches the synthetic provider; retries reuse the daily charge and YOLO still records usage"
             if outbound else "permitted To, Cc and Bcc reach the independent Worker send hold"),
            *(["the synthetic Email binding receives exact display text and the same bare envelope address"]
              if outbound else []),
        ]
    finally:
        subprocess.run([binary, "daemon", "stop"], cwd=home, env=env, timeout=15, capture_output=True)


def native_journey(binary: Path, origin: str, certificate: Path, home: Path,
                   archive: Path, keyring: dict[str, str], *, outbound: bool, rollback: Path | None) -> list[str]:
    tls = ssl.create_default_context(cafile=str(certificate))
    local = build_opener(ProxyHandler({}), HTTPSHandler(context=tls))
    (home / "config.toml").write_text("yolo = true\n[compat]\nprofiles = true\n", encoding="utf-8")
    # Exercise the legacy configured spelling at the real Mail HTTPS boundary;
    # the fixture's published Identity issuer remains canonical for OIDC binding.
    api_base = origin.replace("https://localhost:", "https:loc%61lhost:", 1)
    env = keyring | {
        "AMAIL_HOME": str(home), "AMAIL_API_BASE": api_base, "AMAIL_ISSUER": origin,
        "AMAIL_CLIENT_ID": TOKEN, "AMAIL_REDIRECT_URI": "http:127.0.0.1/callback",
        "AMAIL_TELEMETRY": "off", "AMAIL_TERMINAL_ID": "two-candidate", "SSL_CERT_FILE": str(certificate),
    }
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        env.pop(name, None)
        env.pop(name.upper(), None)
    outcomes: list[str] = []

    def command(*args: str, using: Path = binary) -> subprocess.CompletedProcess[str]:
        return subprocess.run([using, *args], cwd=home, env=env, timeout=30,
                              capture_output=True, text=True, encoding="utf-8")

    def request(*args: str, status: int = 0, using: Path = binary) -> list[Any]:
        result = command(*args, using=using)
        assert result.returncode == status, (args, result.returncode, result.stderr, result.stdout)
        payload = result.stdout if status == 0 else result.stderr
        return [json.loads(line) for line in payload.splitlines()]

    def evidence() -> dict[str, Any]:
        with local.open(origin + "/fixture/evidence", timeout=20) as response:
            return json.load(response)

    def outbound_checks() -> list[str]:
        def draft(name: str, title: str) -> Path:
            source = home / name
            (source / "assets").mkdir(parents=True)
            (source / "manifest.toml").write_text(
                f"version=1\nfrom='{MAILBOX}'\nto=['{SEND_RECIPIENT}']\nsubject='{title}'\n"
                "[[assets]]\npath='assets/vector.bin'\nfilename='vector.bin'\n"
                "content_type='application/octet-stream'\ndisposition='attachment'\n",
                encoding="utf-8",
            )
            (source / "body.txt").write_text("Synthetic outbound boundary.\n", encoding="utf-8")
            (source / "assets" / "vector.bin").write_bytes(BINARY_BYTES)
            target = home / (name + ".zip")
            assert request("pack", str(source), "-o", str(target))[0]["packed"]
            return target

        def failure(payload: Path, code: str, next_action: str, *args: str) -> str:
            records = request("--machine", "send", str(payload), *args, status=1)
            fields = {row["event"]: row["data"] for row in records}
            assert fields["error"]["code"] == code and fields["error"]["next_action"] == next_action, fields
            return str(fields["send_intent"]["idempotency_key"])

        def arm(mode: str) -> None:
            with local.open(Request(origin + "/fixture/arm-send", data=mode.encode("ascii")), timeout=20) as response:
                assert json.load(response) == {"ready": True}

        accepted = draft("first-send", "Runtime outbound accepted")
        uncertain = draft("second-send", "Runtime outbound ambiguous")
        key = failure(accepted, "send_held", "stop")
        assert evidence()["send"] == {"calls": [], "dropped": 0, "journals": []}
        arm("drop-accepted")
        assert failure(accepted, "response_incomplete", "query_send_status") == key
        assert request("--machine", "send-status", key, "--local", status=1)[-1]["data"]["code"] == "local_error"

        assert request("daemon", "stop")[0]["stopped"]
        recovery_binary = rollback or binary
        receipt = request("send-status", key, using=recovery_binary)[0]
        assert receipt["state"] == "accepted" and receipt["projection_state"] == "archived"
        assert receipt["interpretation"] == "provider_acceptance_not_delivery_confirmation"
        target = receipt["id"]
        replay = request("send", str(accepted), using=recovery_binary)[0]
        assert replay["id"] == target and replay["state"] == "accepted"
        if rollback is not None:
            assert request("daemon", "stop", using=rollback)[0]["stopped"]
        local_receipt = request("send-status", key, "--local")[0]
        assert local_receipt["id"] == target and local_receipt["source"] == "local"
        assert local_receipt["idempotency_key"] == key
        assert request("get", target)[0]["metadata"]["provider_id"] == "fixture-provider-id"
        retained = home / "retained-send.zip"
        assert request("read", target, "-o", str(retained))[0]["path"] == str(retained)
        assert retained.read_bytes() == accepted.read_bytes()
        assert failure(uncertain, "idempotency_payload_mismatch", "fix_input", "--idempotency-key", key) == key

        arm("ambiguous")
        unknown_key = failure(uncertain, "send_outcome_unknown", "query_send_status")
        unknown = request("send-status", unknown_key)[0]
        assert unknown["state"] == "unknown" and unknown["projection_state"] == "not_applicable"
        assert failure(uncertain, "send_outcome_unknown", "query_send_status") == unknown_key
        assert request("--machine", "send-status", unknown_key, "--local", status=1)[-1]["data"]["code"] == "local_error"

        observed = evidence()["send"]
        assert observed["dropped"] == 1
        assert [call["subject"] for call in observed["calls"]] == ["Runtime outbound accepted", "Runtime outbound ambiguous"]
        for call in observed["calls"]:
            assert call["from"] == MAILBOX and call["to"] == [SEND_RECIPIENT]
            assert call["text"].rstrip("\r\n") == "Synthetic outbound boundary."
            assert call["attachment"] == {"filename": "vector.bin", "type": "application/octet-stream",
                                          "bytes": list(BINARY_BYTES)}
        assert {row["idem_key"]: (row["state"], row["provider_id"]) for row in observed["journals"]} == {
            key: ("sent", "fixture-provider-id"), unknown_key: ("unknown", None),
        }
        verified = [
            "held outbound sends do not reach the provider; an armed intent preserves exact draft bytes",
            "lost acceptance response survives daemon restart, same-key recovery, durable receipt and projection",
            "changed payload and ambiguous provider responses never cause a second provider submission",
        ]
        if rollback is not None:
            verified.append("Rust rollback recovers the C#-created pending intent and C# reads the Rust-written receipt")
        return verified

    try:
        with running([str(binary), "auth", "login", "--no-browser"], env, cwd=home) as cli:
            authorization = wait_line(cli, 25)
            assert authorization.startswith(origin + "/authorize?")
            with local.open(authorization, timeout=25) as response:
                assert response.status == 200 and response.headers["referrer-policy"] == "no-referrer"
            stdout, error = cli.communicate(timeout=20)
            assert cli.returncode == 0 and json.loads(stdout)["authenticated"], (cli.returncode, error)

        assert request("auth", "status")[0]["authenticated"]
        outcomes.append("local HTTPS OIDC PKCE persists protected native credentials")

        owned = request("mailbox", "acquire", MAILBOX, "--mode", "write")[0]
        assert owned["address"] == MAILBOX and owned["mode"] == "write" and "lease_token" not in owned, owned
        assert request("address", "list")[0]["address"] == MAILBOX
        outcomes.append("Worker validates signed access token and authorizes scoped write lease; no secret displayed")

        hits = request("search", "--title", "Runtime parity")
        assert [hit["id"] for hit in hits] == [OWN_ID], hits
        item = request("get", OWN_ID)[0]
        assert item["subject"] == SUBJECT and item["read"] is False and "body_text" not in item, item
        denied = request("--machine", "get", FOREIGN_ID, status=1)
        assert denied[-1]["data"]["code"] == "not_found", denied
        outcomes.append("search and details preserve ownership, metadata and typed error envelope")

        zip = home / "retrieved.zip"
        assert request("read", OWN_ID, "-o", str(zip))[0]["path"] == str(zip)
        assert zip.read_bytes() == archive.read_bytes()
        assert evidence()["row"]["is_read"] == 0
        extracted = home / "contents"
        assert request("unpack", str(zip), "-o", str(extracted))[0]["unpacked"]
        assert (extracted / "body.txt").read_bytes() == TEXT
        assert (extracted / "assets/octet.bin").read_bytes() == BINARY_BYTES
        outcomes.append("R2 archive returns byte-for-byte, unpacks in Native AOT and does not mark read")

        def committed_without_json(*args: str) -> None:
            result = command(*args)
            assert result.returncode == 1 and not result.stdout
            assert result.stderr == "amail: daemon operation failed unexpectedly; mutation outcome may be unknown\n"

        raw_dir = home / os.fsdecode(b"archives-\xff")
        literal_dir = home / "archives-\ufffd"
        literal_dir.mkdir()
        assert [row["id"] for row in request("sync", "--out-dir", str(raw_dir))] == [OWN_ID]
        assert (raw_dir / f"{OWN_ID}.zip").read_bytes() == archive.read_bytes()
        assert not list(literal_dir.iterdir())
        raw_read = raw_dir / os.fsdecode(b"one-\xfe.zip")
        committed_without_json("--machine", "read", OWN_ID, "--out", str(raw_read))
        assert raw_read.read_bytes() == archive.read_bytes()
        raw_export = raw_dir / os.fsdecode(b"mailbox-\xfd.zip")
        committed_without_json("--machine", "mailbox", "export", MAILBOX, "--out", str(raw_export))
        with ZipFile(raw_export) as export:
            assert export.read(f"messages/{OWN_ID}.zip") == archive.read_bytes()
        assert evidence()["row"]["is_read"] == 0
        outcomes.append("sync, direct read and mailbox export use original Unix path bytes")

        assert request("mark", OWN_ID, "--read")[0]["read"]
        assert evidence()["row"]["is_read"] == 1
        assert request("delete", OWN_ID) == [{"ok": True}]
        assert isinstance(evidence()["row"]["deleted_at"], int)
        assert request("--machine", "get", OWN_ID, status=1)[-1]["data"]["code"] == "not_found"
        outcomes.append("explicit mark and delete mutate D1, tombstone remains invisible")

        if outbound:
            outcomes.extend(outbound_checks())

        assert not request("auth", "logout")[0]["authenticated"]
        assert not request("auth", "status")[0]["authenticated"]
        final = evidence()
        assert final["egress"] == 0 and final["exchanges"] == 1 and final["revoked"] == 1, final
        outcomes.append("revoke and clear credentials; no nonfixture provider egress")
    finally:
        subprocess.run([binary, "daemon", "stop"], cwd=home, env=env, timeout=15, capture_output=True)
    return outcomes


@contextmanager
def running(command: list[str], env: dict[str, str], *, cwd: Path = ROOT,
            stderr: int | TextIO = subprocess.PIPE,
            password: str | None = None) -> Iterator[subprocess.Popen[str]]:
    with subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=stderr,
                          stdin=subprocess.PIPE if password is not None else subprocess.DEVNULL,
                          text=True, encoding="utf-8") as process:
        try:
            if password is not None:
                assert process.stdin is not None
                process.stdin.write(password)
                process.stdin.close()
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


@contextmanager
def secret_service(root: Path, daemon: str, log: TextIO) -> Iterator[dict[str, str]]:
    # Never attach to the caller's desktop credential service.
    env = dict(os.environ)
    for name in ("DBUS_SESSION_BUS_ADDRESS", "GNOME_KEYRING_CONTROL", "GNOME_KEYRING_PID"):
        env.pop(name, None)
    for name, part in {"XDG_RUNTIME_DIR": "run", "XDG_CACHE_HOME": "cache",
                       "XDG_DATA_HOME": "data", "XDG_CONFIG_HOME": "config"}.items():
        directory = root / part
        directory.mkdir(mode=0o700)
        env[name] = str(directory)
    socket = quote(str(root / "run" / "bus"), safe="/")
    with running(["dbus-daemon", "--session", "--nofork", "--nopidfile", "--print-address=1",
                  f"--address=unix:path={socket}"], env, stderr=log) as bus:
        env["DBUS_SESSION_BUS_ADDRESS"] = wait_line(bus, 10)
        unlock = [daemon, "--foreground", "--unlock", "--components=secrets",
                  f"--control-directory={env['XDG_RUNTIME_DIR']}"]
        with running(unlock, env, password="synthetic-only-keyring", stderr=log) as keyring:
            wait_line(keyring, 10)
            yield env


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--daemon", type=Path, help="attest the installed Native AOT companion")
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--migrations", type=Path, default=ROOT / "workers/deployment/mail-migrations")
    parser.add_argument("--receipt", type=Path, default=SCRATCH / "combined-result.json")
    parser.add_argument("--outbound", action="store_true", help="exercise native send recovery with the checked TypeScript API")
    parser.add_argument("--headless", action="store_true", help="exercise the provisioned vault and lease mode without a user bus")
    parser.add_argument("--headless-only", action="store_true", help="run only the headless device-and-lease journey")
    parser.add_argument("--rollback-binary", type=Path, help="recover the outbound intent with the published Rust release")
    parser.add_argument("--keyring-daemon", default=shutil.which("gnome-keyring-daemon"))
    args = parser.parse_args()
    if not args.headless_only and not args.keyring_daemon:
        parser.error("install gnome-keyring (for the isolated Linux Secret Service fixture)")
    if args.headless_only and args.rollback_binary:
        parser.error("--headless-only selects the device-and-lease journey instead of the legacy rollback journey")
    if args.rollback_binary and not args.outbound:
        parser.error("--rollback-binary requires --outbound")
    if not args.receipt.resolve().is_relative_to(ROOT / ".temp"):
        parser.error("the receipt must stay within the repository .temp directory")
    binary: Path = args.binary.resolve(strict=True)
    daemon: Path | None = args.daemon.resolve(strict=True) if args.daemon else None
    if daemon is not None and daemon != binary.with_name("amaild" + binary.suffix):
        parser.error("--daemon must be the installed companion beside --binary")
    daemon_hash = digest(daemon) if daemon is not None else None
    rollback: Path | None = args.rollback_binary.resolve(strict=True) if args.rollback_binary else None
    rollback_hash = digest(rollback) if rollback is not None else None
    worker: Path = args.worker.resolve(strict=True)
    migrations: Path = args.migrations.resolve(strict=True)
    native_hash, worker_hash = digest(binary), digest(worker)
    compat: str = tomllib.loads((ROOT / "workers/deployment/api.toml").read_text())["compatibility_date"]
    SCRATCH.mkdir(parents=True, exist_ok=True)
    # D-Bus and Secret Service use Unix sockets with a short platform path limit.
    with tempfile.TemporaryDirectory(prefix="rt-", dir=ROOT / ".temp") as folder:
        root = Path(folder)
        tls = root / "tls"
        generate(tls)
        archive = root / "synthetic.zip"
        make_archive(archive)
        home = root / "home"
        home.mkdir()
        env = os.environ | {
            "FIXTURE_ROOT": str(ROOT), "FIXTURE_CERT": str(tls), "FIXTURE_WORKER": str(worker),
            "FIXTURE_ARCHIVE": str(archive), "FIXTURE_COMPAT_DATE": compat,
            "FIXTURE_MIGRATIONS": str(migrations),
            "FIXTURE_OUTBOUND": "1" if args.outbound else "0", "FIXTURE_PROVIDER_ADAPTER": PROVIDER_ADAPTER,
        }
        entry = "data:text/javascript;base64," + b64encode(BRIDGE.encode()).decode()
        with (SCRATCH / "combined-fixture.log").open("w", encoding="utf-8") as log:
            outcomes: list[str] = []
            if args.headless or args.headless_only:
                headless_home = root / "headless"
                headless_home.mkdir(mode=0o700)
                with running(["node", "--eval", f"import('{entry}')"],
                             env | {"FIXTURE_HEADLESS": "1"}, stderr=log) as process:
                    origin = wait_line(process, 30)
                    assert origin.startswith("https://localhost:"), origin
                    outcomes.extend(headless_journey(binary, origin, tls / "ca.pem", headless_home,
                                                     outbound=args.outbound))
            if not args.headless_only:
                with running(["node", "--eval", f"import('{entry}')"],
                             env | {"FIXTURE_HEADLESS": "0"}, stderr=log) as process:
                    origin = wait_line(process, 30)
                    assert origin.startswith("https://localhost:"), origin
                    with secret_service(root, args.keyring_daemon, log) as keyring:
                        outcomes.extend(native_journey(binary, origin, tls / "ca.pem", home, archive, keyring,
                                                       outbound=args.outbound, rollback=rollback))

    if (native_hash, worker_hash) != (digest(binary), digest(worker)):
        raise RuntimeError("candidate bytes changed during the journey")
    receipt = {"native_sha256": native_hash,
               "worker_sha256": worker_hash,
               "compatibility_date": compat, "outcomes": outcomes}
    if daemon is not None:
        if digest(daemon) != daemon_hash:
            raise RuntimeError("companion bytes changed during the journey")
        receipt["daemon_sha256"] = daemon_hash
    if rollback is not None:
        if rollback_hash != digest(rollback):
            raise RuntimeError("rollback bytes changed during the journey")
        receipt["rollback_sha256"] = rollback_hash
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    for row in outcomes:
        print("PASS", row)


if __name__ == "__main__":
    main()
