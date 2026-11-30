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
from urllib.request import build_opener, HTTPSHandler, ProxyHandler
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
  name: "native-two-runtime-fixture", modules: true, scriptPath: process.env.FIXTURE_WORKER,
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
const address = db.prepare("INSERT INTO addresses(address,local_part,owner_iss,owner_sub,slot,state,created_at) VALUES (?, ?, ?, ?, 0, 'active', 1)");
await address.bind(mailbox, "runtime-parity", workerIssuer, user).run();
await seedResourceAccount(db, workerIssuer, "foreign");
await address.bind("foreign@mail-staging.moesegfault.dev", "foreign", workerIssuer, "foreign").run();
const zip = readFileSync(process.env.FIXTURE_ARCHIVE);
await bucket.put("messages/archive.zip", zip);
const query = db.prepare("INSERT INTO messages(id,address,owner_iss,owner_sub,direction,sender,recipients_json,subject,body_text,metadata_json,received_at,has_html,has_text,attachment_count,r2_key,size_bytes) VALUES(?,?,?,?,'inbound','origin@example.test','[]',?,'integration text','{}',unixepoch(),0,1,1,'messages/archive.zip',?)");
await query.bind(ownId, mailbox, workerIssuer, user, "Runtime parity 測試", zip.length).run();
await query.bind(foreignId, "foreign@mail-staging.moesegfault.dev", workerIssuer, "foreign", "Invisible subject", zip.length).run();
let grant;
let issuer;
let exchanges = 0;
let revoked = 0;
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
    if (url.pathname === "/token") {
      const values = new URLSearchParams(data.toString());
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
      assert.equal(new URLSearchParams(data.toString()).get("token"), "runtime-fixture-refresh");
      revoked++;
      return respond(res, 200, {});
    }
    if (url.pathname === "/fixture/evidence") {
      const row = await db.prepare("SELECT is_read, deleted_at FROM messages WHERE id=?").bind(ownId).first();
      return respond(res, 200, {egress, exchanges, revoked, row});
    }
    assert.ok(url.pathname.startsWith("/v1/"), url.pathname);
    const headers = new Headers();
    for (const [key, value] of Object.entries(req.headers))
      if (!["host", "connection", "transfer-encoding"].includes(key))
        headers.set(key, String(value));
    const response = await runtime.dispatchFetch(`https://mail.invalid${url.pathname}${url.search}`, {
      method: req.method, headers, ...(data.length > 0 ? {body: data} : {}),
    });
    const reply = Object.fromEntries(response.headers);
    for (const key of ["connection", "transfer-encoding", "content-encoding", "content-length"]) delete reply[key];
    res.writeHead(response.status, reply);
    res.end(Buffer.from(await response.arrayBuffer()));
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


def native_journey(binary: Path, origin: str, certificate: Path, home: Path,
                   archive: Path, keyring: dict[str, str]) -> list[str]:
    tls = ssl.create_default_context(cafile=str(certificate))
    local = build_opener(ProxyHandler({}), HTTPSHandler(context=tls))
    (home / "config.toml").write_text("yolo = true\n", encoding="utf-8")
    env = keyring | {
        "AMAIL_HOME": str(home), "AMAIL_API_BASE": origin, "AMAIL_ISSUER": origin,
        "AMAIL_CLIENT_ID": TOKEN, "AMAIL_REDIRECT_URI": "http://127.0.0.1/callback",
        "AMAIL_TELEMETRY": "off", "AMAIL_TERMINAL_ID": "two-candidate", "SSL_CERT_FILE": str(certificate),
    }
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        env.pop(name, None)
        env.pop(name.upper(), None)
    outcomes: list[str] = []

    def command(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([binary, *args], cwd=home, env=env, timeout=30,
                              capture_output=True, text=True, encoding="utf-8")

    def request(*args: str, status: int = 0) -> list[Any]:
        result = command(*args)
        assert result.returncode == status, (args, result.returncode, result.stderr, result.stdout)
        payload = result.stdout if status == 0 else result.stderr
        return [json.loads(line) for line in payload.splitlines()]

    def evidence() -> dict[str, Any]:
        with local.open(origin + "/fixture/evidence", timeout=20) as response:
            return json.load(response)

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
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--migrations", type=Path, default=ROOT / "workers/deployment/mail-migrations")
    parser.add_argument("--receipt", type=Path, default=SCRATCH / "combined-result.json")
    parser.add_argument("--keyring-daemon", default=shutil.which("gnome-keyring-daemon"))
    args = parser.parse_args()
    if not args.keyring_daemon:
        parser.error("install gnome-keyring (for the isolated Linux Secret Service fixture)")
    if not args.receipt.resolve().is_relative_to(ROOT / ".temp"):
        parser.error("the receipt must stay within the repository .temp directory")
    binary: Path = args.binary.resolve(strict=True)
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
        }
        entry = "data:text/javascript;base64," + b64encode(BRIDGE.encode()).decode()
        with (SCRATCH / "combined-fixture.log").open("w", encoding="utf-8") as log:
            with secret_service(root, args.keyring_daemon, log) as keyring, running(
                ["node", "--eval", f"import('{entry}')"], env, stderr=log,
            ) as process:
                origin = wait_line(process, 30)
                assert origin.startswith("https://localhost:"), origin
                outcomes = native_journey(binary, origin, tls / "ca.pem", home, archive, keyring)
    if (native_hash, worker_hash) != (digest(binary), digest(worker)):
        raise RuntimeError("candidate bytes changed during the journey")
    receipt = {"native_sha256": native_hash,
               "worker_sha256": worker_hash,
               "compatibility_date": compat, "outcomes": outcomes}
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    for row in outcomes:
        print("PASS", row)


if __name__ == "__main__":
    main()
