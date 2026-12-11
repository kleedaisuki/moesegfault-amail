/** Actual Email → private API → D1/R2 → authenticated archive journey. */
import assert from "node:assert/strict";
import { createHash, generateKeyPairSync, randomUUID, sign } from "node:crypto";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import test from "node:test";
import { apiVersionHeaders } from "./api-version.mjs";
import { applyMigrations, seedResourceAccount } from "./migration-fixture.mjs";
import { migrationSource, runtimeEntry } from "./runtime-entry.mjs";
import { draftZip } from "./accepted-race-zip.mjs";

const workerDependencies = createRequire(new URL("../../../workers/ts/package.json", import.meta.url));
const { unzipSync } = workerDependencies("fflate");
// The inherited Rust fixture runtime predates the deployed compatibility date.
const wranglerDependencies = createRequire(workerDependencies.resolve("wrangler/package.json"));
const { Miniflare, convertV4MiniflareOptions } = wranglerDependencies("miniflare");
const artifact = process.env.AMAIL_WORKER_CANDIDATE;
if (!artifact) throw new Error("Set AMAIL_WORKER_CANDIDATE to the checked bundle directory.");

const owner = "synthetic-ingress-owner";
const issuer = "https://identity-staging.moesegfault.dev";
const mailDomain = "mail-staging.moesegfault.dev";
const recipient = `fixture@${mailDomain}`;
const origin = "https://private.example.test";
const ingressOrigin = "https://ingress.example.test";
const ingressSecret = "synthetic-ingress-fixture-secret-32B";
function compatibilityDate(role) {
  const config = JSON.parse(readFileSync(path.join(artifact, `${role}.json`), "utf8"));
  return config.env?.staging?.compatibility_date ?? config.compatibility_date;
}

test("multipart Email round-trips through the candidate, and R2 does not bypass a revoked lease", async () => {
  const { privateKey, publicKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
  const jwk = publicKey.export({ format: "jwk" });
  const authorize = (sub) => {
    const header = { alg: "RS256", kid: "fixture" };
    const claims = { iss: issuer, sub, aud: "amail-cli-staging", token_use: "access",
      exp: Math.floor(Date.now() / 1000) + 300 };
    const input = [header, claims].map((part) => Buffer.from(JSON.stringify(part)).toString("base64url")).join(".");
    return `Bearer ${input}.${sign("RSA-SHA256", Buffer.from(input), privateKey).toString("base64url")}`;
  };
  const mf = new Miniflare(convertV4MiniflareOptions({ cf: false, unsafeTriggerHandlers: true, workers: [
    {
      name: "mail-api", routes: ["private.example.test/*"],
      compatibilityDate: compatibilityDate("api"), modulesRoot: artifact,
      d1Databases: ["MAIL_DB"], r2Buckets: ["MAIL_BODIES"],
      bindings: { INGRESS_SECRET: ingressSecret, IDENTITY_ISSUER: issuer,
        OIDC_CLIENT_ID: "amail-cli-staging", MAIL_DOMAIN: mailDomain },
      modules: [
        { type: "ESModule", path: path.join(artifact, "inbound-test-entry.mjs"), contents: `
import MailApi from "./api.mjs";
let sends = 0;
function loseLeaseAfterClaim(db) {
  return new Proxy(db, {get(target, key) {
    if (key === "prepare") return sql => {
      const statement = db.prepare(sql);
      if (!sql.startsWith("UPDATE send_requests SET state='submitting'")) return statement;
      return {bind(...values) {
        return {async run() {
          const result = await statement.bind(...values).run();
          if (result.meta.changes === 1) await db.prepare("DELETE FROM mailbox_leases").run();
          return result;
        }};
      }};
    };
    const value = Reflect.get(target, key, target);
    return typeof value === "function" ? value.bind(target) : value;
  }});
}
export default class Fixture extends MailApi {
  async fetch(request) {
    if (request.headers.has("x-fixture-send")) {
      const MAIL_DB = request.headers.get("x-fixture-send") === "lose-lease" ? loseLeaseAfterClaim(this.env.MAIL_DB) : this.env.MAIL_DB;
      const EMAIL = {async send() { sends++; return {messageId: "synthetic-lease-recovery"}; }};
      const response = await new MailApi(this.ctx, { ...this.env, MAIL_DB, EMAIL }).fetch(request);
      const headers = new Headers(response.headers);
      headers.set("x-fixture-provider-calls", String(sends));
      return new Response(response.body, { status: response.status, headers });
    }
    if (request.headers.get("x-fixture-revoke") !== "yes") return super.fetch(request);
    const env = this.env;
    const binding = {
      async get(key) {
        const object = await env.MAIL_BODIES.get(key);
        await env.MAIL_DB.prepare("DELETE FROM mailbox_leases").run();
        return object;
      },
    };
    return new MailApi(this.ctx, { ...env, MAIL_BODIES: binding }).fetch(request);
  }
}` },
        { type: "ESModule", path: runtimeEntry("api") },
      ],
      outboundService(request) {
        if (request.url === `${issuer}/.well-known/openid-configuration`) {
          return Response.json({ issuer, jwks_uri: `${issuer}/jwks` });
        }
        if (request.url === `${issuer}/jwks`) {
          return Response.json({ keys: [{ ...jwk, kid: "fixture", alg: "RS256", use: "sig" }] });
        }
        throw new Error("unexpected candidate API egress");
      },
    },
    {
      name: "mail-ingress", routes: ["ingress.example.test/*"], modules: true,
      compatibilityDate: compatibilityDate("ingress"), modulesRoot: artifact, scriptPath: path.join(artifact, "ingress.mjs"),
      bindings: { INGRESS_SECRET: ingressSecret, MAIL_API_ORIGIN: origin },
      serviceBindings: { MAIL_API: "mail-api" },
      outboundService() { throw new Error("unexpected candidate ingress egress"); },
    },
  ] }));
  try {
    const db = await mf.getD1Database("MAIL_DB", "mail-api");
    const bucket = await mf.getR2Bucket("MAIL_BODIES", "mail-api");
    await applyMigrations(db, migrationSource());
    await seedResourceAccount(db, issuer, owner);
    await db.prepare(`INSERT INTO addresses(address,local_part,owner_iss,owner_sub,slot,state,created_at)
      VALUES(?1,'fixture',?2,?3,0,'active',0)`).bind(recipient, issuer, owner).run();
    const sender = "fixture-sender@example.test";
    const deliver = (body) => mf.dispatchFetch(`${ingressOrigin}/cdn-cgi/local/email?${new URLSearchParams({
      from: sender, to: recipient.toUpperCase(),
    })}`, { method: "POST", body });
    const displayedRecipient = '"person, family"@example.test';
    const text = "A界🙂".repeat(12_000);
    const attachment = Buffer.from([1, 2, 3, 4, 5]);
    const encodedAttachment = attachment.subarray(0, 2).toString("base64") + attachment.subarray(2).toString("base64");
    const mime = [
      `From:\tFixture <${sender}>`, `To:\t${displayedRecipient}`, "Subject:\tIntegration fixture",
      "Message-ID: <integration-fixture@example.test>", "MIME-Version: 1.0",
      'Content-Type: multipart/mixed; boundary="fixture"', "",
      "--fixture", "Content-Type: text/plain; charset=utf-8",
      "Content-Transfer-Encoding: 8bit", "", text,
      "--fixture", "Content-Type: application/octet-stream",
      'Content-Disposition: attachment; filename="sample.bin"',
      "Content-Transfer-Encoding: base64", "", encodedAttachment, "--fixture--", "",
    ].join("\r\n");

    const delivered = await deliver(mime);
    assert.equal(delivered.status, 200, await delivered.text());
    const row = await db.prepare(`SELECT id,body_text,r2_key,size_bytes,storage_bytes FROM messages
      WHERE owner_iss=?1 AND owner_sub=?2`).bind(issuer, owner).first();
    assert.match(row.id, /^[0-9a-f-]{36}$/);
    const { results: chunks } = await db.prepare(`SELECT body FROM message_text_chunks WHERE message_id=?1
      ORDER BY chunk_index`).bind(row.id).all();
    assert.equal(chunks.length, 1, "96,000 bytes of UTF-8 must cross a storage chunk boundary");
    assert.equal(row.body_text + chunks[0].body, text);
    assert.equal(await (await bucket.get(`raw/${row.id}.eml`)).text(), mime);
    const ledger = await db.prepare("SELECT bytes,state FROM storage_reservations WHERE id=?1").bind(row.id).first();
    assert.deepEqual(ledger, { state: "indexed", bytes: Buffer.byteLength(mime) + row.size_bytes });
    assert.equal(row.storage_bytes, ledger.bytes);

    const access = (route, options = {}) => mf.dispatchFetch(`${origin}${route}`, {
      method: options.method ?? "GET",
      headers: {
        ...apiVersionHeaders, authorization: authorize(options.owner ?? owner),
        ...(options.session ? { "x-amail-profile-session": options.session } : {}),
        ...(options.leaseSession ? { "x-amail-lease-session": options.leaseSession } : {}),
        ...(options.leaseHolds ? { "x-amail-lease-holds": JSON.stringify(options.leaseHolds) } : {}),
        ...(options.inboundPolicy ? { "x-amail-inbound-policy": JSON.stringify(options.inboundPolicy) } : {}),
        ...(options.revoke ? { "x-fixture-revoke": "yes" } : {}),
        ...(options.body ? { "content-type": "application/json" } : {}),
      },
      ...(options.body ? { body: JSON.stringify(options.body) } : {}),
    });
    const route = `/v1/messages/${row.id}`;
    assert.equal((await access(route, { owner: "synthetic-foreign" })).status, 404);
    const login = await access("/v1/profiles/activate", { method: "POST", body: { name: "user", terminal_id: randomUUID() } });
    assert.equal(login.status, 200);
    const session = (await login.json()).session_token;
    const lease = await access("/v1/leases/acquire", { method: "POST", session, body: { address: recipient, mode: "write" } });
    assert.equal(lease.status, 200, await lease.text());
    const details = await access(route, { session });
    assert.equal(details.status, 200);
    const meta = await details.json();
    assert.equal(meta.from, `Fixture <${sender}>`);
    assert.equal(meta.subject, "Integration fixture");
    assert.equal(meta.read, false);
    assert.deepEqual(meta.to, [displayedRecipient]);
    assert.equal(meta.attachments[0].filename, "sample.bin");

    const archive = await access(`${route}/archive`, { session });
    assert.equal(archive.status, 200);
    assert.equal(archive.headers.get("content-type"), "application/zip");
    assert.equal(archive.headers.get("content-disposition"), `attachment; filename="${row.id}.zip"`);
    const zip = unzipSync(new Uint8Array(await archive.arrayBuffer()));
    assert.equal(new TextDecoder().decode(zip["body.txt"]), text);
    assert.deepEqual(Buffer.from(zip["assets/1-sample.bin"]), attachment);

    const deliverMime = (subject, id, type, body) => deliver([
      `From: ${sender}`, `To: ${recipient}`, `Subject: ${subject}`,
      `Message-ID: <${id}@example.test>`, "MIME-Version: 1.0", `Content-Type: ${type}`, "", body,
    ].join("\r\n"));
    const deliverHtml = (subject, id, html) => deliverMime(subject, id, "text/html; charset=utf-8", html);
    const htmlOnly = await deliverHtml("HTML-only linked text", "linked-text",
      '<p>A<a href="https://example.test/"> \r\n </a>B</p>');
    assert.equal(htmlOnly.status, 200, await htmlOnly.text());
    const { id: linkedId, ...projection } = await db.prepare(`SELECT id,body_text,has_text,has_html FROM messages
      WHERE owner_iss=?1 AND owner_sub=?2 AND subject='HTML-only linked text'`).bind(issuer, owner).first();
    assert.deepEqual(projection, { body_text: "AB\n", has_text: 0, has_html: 1 });
    const search = await access("/v1/messages/search", {
      method: "POST", session, body: { mailbox: recipient, body: "AB", case_sensitive: true },
    });
    assert.equal(search.status, 200);
    assert.deepEqual((await search.json()).messages.map((message) => message.id), [linkedId]);
    const htmlArchive = await access(`/v1/messages/${linkedId}/archive`, { session });
    assert.equal(htmlArchive.status, 200);
    const htmlZip = unzipSync(new Uint8Array(await htmlArchive.arrayBuffer()));
    assert.ok(htmlZip["body.html"], "the HTML-only message retains its archive HTML");
    assert.equal(htmlZip["body.txt"], undefined, "search projection is not a synthesized MIME part");

    const nestedTable = await deliverHtml("HTML-only anchor table", "linked-table",
      '<p>A<a href="https://example.test"><table></table></a>B</p>');
    assert.equal(nestedTable.status, 200, await nestedTable.text());
    const tableRow = await db.prepare(`SELECT id,body_text FROM messages
      WHERE owner_iss=?1 AND owner_sub=?2 AND subject='HTML-only anchor table'`).bind(issuer, owner).first();
    assert.equal(tableRow.body_text, "A\n\nB\n");
    const tableArchive = await access(`/v1/messages/${tableRow.id}/archive`, { session });
    assert.equal(tableArchive.status, 200);
    const tableZip = unzipSync(new Uint8Array(await tableArchive.arrayBuffer()));
    assert.equal(new TextDecoder().decode(tableZip["body.html"]),
      '<p>A<a href="https://example.test" rel="noopener noreferrer"></a></p><table></table>B<p></p>');

    const emptyMultipart = await deliverMime("Empty multipart", "empty-multipart", 'multipart/mixed; boundary="empty"',
      "Preamble\r\n--empty--\r\n");
    assert.equal(emptyMultipart.status, 200, await emptyMultipart.text());
    const emptyRow = await db.prepare(`SELECT id,attachment_count FROM messages WHERE owner_iss=?1
      AND owner_sub=?2 AND subject='Empty multipart'`).bind(issuer, owner).first();
    assert.equal(emptyRow.attachment_count, 0);
    const emptyArchive = await access(`/v1/messages/${emptyRow.id}/archive`, { session });
    assert.equal(emptyArchive.status, 200);
    const emptyZip = unzipSync(new Uint8Array(await emptyArchive.arrayBuffer()));
    assert.deepEqual(Object.keys(emptyZip).sort(), ["body.txt", "manifest.toml"]);
    assert.equal(emptyZip["body.txt"].length, 0);

    const generation = () => db.prepare("SELECT generation FROM search_generations WHERE owner_iss=?1 AND owner_sub=?2")
      .bind(issuer, owner).first("generation");
    const before = await generation();
    assert.equal((await access(route, { method: "PATCH", session, body: { read: false } })).status, 200);
    assert.equal(await generation(), before, "retrieval and no-op marks must not invalidate search");
    assert.equal((await access(route, { method: "PATCH", session, body: { read: true } })).status, 200);
    assert.equal(await generation(), before + 1);

    const revoked = await access(`${route}/archive`, { session, revoke: true });
    assert.equal(revoked.status, 404);
    assert.equal((await revoked.json()).code, "not_found");
    assert.ok(await bucket.head(row.r2_key), "revoking a lease must not garbage-collect the stored archive");

    const claim = await access("/v1/lease-sessions", { method: "POST", body: { holder_id: randomUUID() } });
    assert.equal(claim.status, 200);
    const { lease_session: leaseSession, inbound_policy } = await claim.json();
    assert.equal(inbound_policy, 1);
    const searchMailbox = (body, leaseHolds) => access("/v1/messages/search", {
      leaseSession, leaseHolds, method: "POST", body: { mailbox: recipient, ...body },
    });
    const missingLease = await searchMailbox({});
    assert.equal(missingLease.status, 409);
    assert.equal((await missingLease.json()).code, "mailbox_lease_required");
    const write = await access("/v1/leases/acquire", {
      method: "POST", leaseSession, body: { address: recipient, mode: "write" },
    });
    assert.equal(write.status, 200, await write.clone().text());
    const { lease_token: leaseToken } = await write.json();
    const wrongLease = await searchMailbox({}, { [recipient]: randomUUID() });
    assert.equal(wrongLease.status, 409);
    assert.equal((await wrongLease.json()).code, "mailbox_lease_required");
    const emptyWithLease = await searchMailbox({ title: "No matching subject" }, { [recipient]: leaseToken });
    assert.equal(emptyWithLease.status, 200);
    assert.deepEqual((await emptyWithLease.json()).messages, []);

    const differentFrom = await deliver([
      'From: "Different <name>" <OTHER@example.test> (comment)', `To: ${recipient}`, "Subject: Claimed From differs",
      "Message-ID: <different-from@example.test>", "MIME-Version: 1.0", "Content-Type: text/plain", "", "body",
    ].join("\r\n"));
    assert.equal(differentFrom.status, 200, await differentFrom.text());
    const differentId = await db.prepare("SELECT id FROM messages WHERE subject='Claimed From differs'").first("id");
    const scope = {
      leaseSession,
      inboundPolicy: { [recipient]: { default: "forbid", from: [sender] } },
    };
    const filtered = await access("/v1/messages/search", { ...scope, method: "POST", body: { mailbox: recipient } });
    assert.equal(filtered.status, 200);
    const visibleIds = (await filtered.json()).messages.map((message) => message.id);
    assert.ok(visibleIds.includes(row.id));
    assert.ok(!visibleIds.includes(differentId), "the rule follows the claimed From mailbox, not the equal SMTP envelope sender");
    const protectedRoute = `/v1/messages/${differentId}`;
    assert.equal((await access(protectedRoute, scope)).status, 404);
    assert.equal((await access(`${protectedRoute}/archive`, scope)).status, 404);
    assert.equal((await access(protectedRoute, { ...scope, method: "PATCH", body: { read: true } })).status, 404);
    assert.equal((await access(protectedRoute, { ...scope, method: "DELETE" })).status, 404);
    assert.equal((await db.prepare("SELECT is_read FROM messages WHERE id=?1").bind(differentId).first("is_read")), 0);
    const allowedFrom = await access(protectedRoute, {
      leaseSession,
      inboundPolicy: { [recipient]: { default: "forbid", from: ["other@example.test"] } },
    });
    assert.equal(allowedFrom.status, 200, "quoted display syntax and comments preserve the canonical From mailbox");
    const unrestricted = await access(protectedRoute, { leaseSession });
    assert.equal(unrestricted.status, 200);
    assert.ok(!Object.hasOwn((await unrestricted.json()).metadata, "_amail_sender_address"));

    await db.prepare(`UPDATE send_release_gates SET canary_owner_iss=?1,canary_owner_sub=?2,
      canary_recipient_sha256=?3,canary_expires_at=unixepoch()+600,actor='synthetic-fixture',case_ref='synthetic-lease-recovery'
      WHERE id=1`).bind(issuer, owner, createHash("sha256").update("synthetic@example.invalid").digest("hex")).run();
    const intent = randomUUID(), bytes = draftZip("Synthetic lease recovery", recipient);
    const send = (token, fault = "off") => mf.dispatchFetch(`${origin}/v1/messages/send`, {
      method: "POST", headers: { ...apiVersionHeaders, authorization: authorize(owner),
        "content-type": "application/zip", "idempotency-key": intent, "x-amail-lease-session": leaseSession,
        "x-amail-lease-holds": JSON.stringify({ [recipient]: token }), "x-fixture-send": fault }, body: bytes,
    });
    const recoveryState = () => db.prepare("SELECT state,quota_reserved,message_id FROM send_requests WHERE idem_key=?1")
      .bind(intent).first();
    const missingWrite = await send(randomUUID());
    assert.equal(missingWrite.status, 409);
    assert.equal((await missingWrite.json()).code, "mailbox_lease_required");
    assert.equal(await recoveryState(), null, "Missing write hold never reserves a send intent");
    const lostWrite = await send(leaseToken, "lose-lease");
    assert.equal(lostWrite.status, 409);
    assert.equal((await lostWrite.json()).code, "mailbox_lease_required");
    assert.equal(lostWrite.headers.get("x-fixture-provider-calls"), "0");
    const preparing = await recoveryState();
    assert.equal(preparing.state, "preparing");
    assert.equal(preparing.quota_reserved, 1);
    const reacquire = await access("/v1/leases/acquire", {
      method: "POST", leaseSession, body: { address: recipient, mode: "write" },
    });
    assert.equal(reacquire.status, 200, await reacquire.clone().text());
    const { lease_token: nextLease } = await reacquire.json();
    const accepted = await send(nextLease);
    assert.equal(accepted.status, 202, await accepted.clone().text());
    assert.equal((await accepted.json()).id, preparing.message_id);
    const replay = await send(nextLease);
    assert.equal(replay.status, 202);
    assert.equal((await replay.json()).id, preparing.message_id);
    assert.equal(replay.headers.get("x-fixture-provider-calls"), "1", "Only the recovered intent reaches the provider");

  } finally {
    await mf.dispose();
  }
});
