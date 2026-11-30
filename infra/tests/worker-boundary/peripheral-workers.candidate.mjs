/** Candidate-only workerd journeys for Email adapters and durable Queue/Cron effects. */
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import path from "node:path";
import test from "node:test";
import { Miniflare } from "miniflare";
import { applyMigrations, seedResourceAccount } from "./migration-fixture.mjs";
import { accepted, issuer, sender } from "./outbound-recovery-fixture.mjs";

const artifact = process.env.AMAIL_WORKER_CANDIDATE;
if (!artifact) throw new Error("Set AMAIL_WORKER_CANDIDATE to the checked bundle directory.");
const compatibilityDate = "2026-08-06";
const failEgress = (request) => { throw new Error(`unexpected fixture egress: ${request.method}`); };
const modules = (source, ...roles) => [
  { type: "ESModule", path: path.join(artifact, "test-fixture.mjs"), contents: source },
  ...roles.map((role) => ({ type: "ESModule", path: path.join(artifact, `${role}.mjs`) })),
];

test("workerd dispatches Email to the fetchless ingress and test inbox entrypoints", async () => {
  const envelope = { from: "sender@example.test", to: "target@example.test" };
  const mime = `From: ${envelope.from}\r\nTo: ${envelope.to}\r\nMessage-ID: <synthetic@example.test>\r\nSubject: synthetic\r\n\r\nEmail event body.\r\n`;
  let forwarded;
  const mf = new Miniflare({ cf: false, unsafeTriggerHandlers: true, workers: [
    { name: "inbound", routes: ["inbound.example.test/*"], compatibilityDate, modules: true, modulesRoot: artifact,
      scriptPath: path.join(artifact, "ingress.mjs"), outboundService: failEgress,
      bindings: { MAIL_API_ORIGIN: "https://private.example.test", INGRESS_SECRET: "synthetic-fixture" },
      serviceBindings: { MAIL_API: async (request) => {
        forwarded = { mime: await request.text(), to: request.headers.get("x-amail-envelope-to"), url: request.url };
        return new Response(null, { status: 202 });
      } } },
    { name: "identity", routes: ["identity.example.test/*"], compatibilityDate, modules: true, modulesRoot: artifact,
      scriptPath: path.join(artifact, "identity-test-inbox.mjs"), outboundService: failEgress,
      bindings: { TEST_RECIPIENTS: envelope.to }, r2Buckets: ["PRIVATE_INBOX"] },
  ] });
  try {
    for (const name of ["inbound", "identity"]) {
      const response = await mf.dispatchFetch(`http://${name}.example.test/cdn-cgi/handler/email?${new URLSearchParams(envelope)}`,
        { method: "POST", body: mime });
      assert.equal(response.status, 200, await response.text());
    }
    assert.deepEqual(forwarded, { mime, to: envelope.to, url: "https://private.example.test/internal/inbound" });
    const bucket = await mf.getR2Bucket("PRIVATE_INBOX", "identity");
    const { objects } = await bucket.list();
    assert.equal(objects.length, 1);
    assert.equal(await (await bucket.get(objects[0].key)).text(), mime);
  } finally {
    await mf.dispose();
  }
});

test("Email adapters preserve private envelope bytes, limits, and permanent failure classification", async () => {
  const mf = new Miniflare({ compatibilityDate, modulesRoot: artifact, cf: false,
    r2Buckets: ["PRIVATE_INBOX"], outboundService: failEgress,
    modules: modules(`
import MailIngress from "./ingress.mjs";
import IdentityTestInbox from "./identity-test-inbox.mjs";
const allowed = "amail-e2e@example.test";
const encoder = new TextEncoder();
export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const reject = [];
    const calls = [];
    const recipient = url.searchParams.get("to") ?? allowed;
    const raw = url.searchParams.has("overflow")
      ? new Uint8Array((url.pathname === "/ingress" ? 25 * 1024 * 1024 : 64 * 1024) + 1)
      : encoder.encode("Subject: synthetic\\r\\n\\r\\nOpaque payload.");
    const message = {
      to: recipient,
      rawSize: url.searchParams.has("infinite") ? Infinity : 1,
      raw: new ReadableStream({ start(controller) { controller.enqueue(raw); controller.close(); } }),
      setReject(reason) { reject.push(reason); },
    };
    try {
      if (url.pathname === "/ingress") {
        const target = {
          MAIL_API_ORIGIN: "https://private.example.test",
          INGRESS_SECRET: "synthetic-fixture",
          MAIL_API: { async fetch(url, init) {
            calls.push({ url, method: init.method, headers: init.headers, raw: new TextDecoder().decode(init.body) });
            return new Response(null, { status: Number(new URL(request.url).searchParams.get("status") ?? 202) });
          } },
        };
        await new MailIngress(ctx, target).email(message);
      } else {
        await new IdentityTestInbox(ctx, { PRIVATE_INBOX: env.PRIVATE_INBOX, TEST_RECIPIENTS: allowed }).email(message);
      }
      return Response.json({ reject, calls });
    } catch (error) {
      return Response.json({ reject, calls, error: error.message });
    }
  },
};`, "ingress", "identity-test-inbox"),
  });
  const call = async (url) => (await mf.dispatchFetch(`http://fixture.test/${url}`)).json();
  try {
    const accepted = await call("ingress?to=Alias%40example.test");
    const [result] = accepted.calls;
    assert.deepEqual(accepted.reject, []);
    assert.equal(accepted.calls.length, 1);
    assert.equal(result.url, "https://private.example.test/internal/inbound");
    assert.equal(result.method, "POST");
    assert.equal(result.headers["content-type"], "message/rfc822");
    assert.equal(result.headers["x-amail-ingress-secret"], "synthetic-fixture");
    assert.equal(result.headers["x-amail-envelope-to"], "Alias@example.test");
    assert.match(result.headers.traceparent, /^00-[0-9a-f]{32}-[0-9a-f]{16}-01$/);
    assert.equal(result.raw, "Subject: synthetic\r\n\r\nOpaque payload.");
    assert.deepEqual((await call("ingress?status=429")).reject, ["Recipient unavailable or message invalid"]);
    assert.equal((await call("ingress?status=503")).error, "amail ingress transport failed");
    for (const reason of ["overflow", "infinite"]) {
      const invalid = await call(`ingress?${reason}=1`);
      assert.deepEqual(invalid.calls, []);
      assert.deepEqual(invalid.reject, ["Message exceeds the amail 25 MiB limit"]);
    }

    assert.deepEqual((await call("inbox?to=AMAIL-E2E%40EXAMPLE.TEST")).reject, []);
    assert.deepEqual((await call("inbox?to=stranger%40example.test")).reject, ["Recipient unavailable"]);
    assert.deepEqual((await call("inbox?overflow=1")).reject, ["Message exceeds test inbox limit"]);
    assert.deepEqual((await call("inbox?infinite=1")).reject, ["Message exceeds test inbox limit"]);
    const bucket = await mf.getR2Bucket("PRIVATE_INBOX");
    const listing = await bucket.list();
    assert.equal(listing.objects.length, 1);
    assert.match(listing.objects[0].key, /^verification\/[0-9a-f-]{36}\.eml$/);
    assert.equal(await (await bucket.get(listing.objects[0].key)).text(), result.raw);
  } finally {
    await mf.dispose();
  }
});

test("Lifecycle Queue attributes only private-envelope recipients and suppresses duplicate and purged events", async () => {
  const mf = new Miniflare({ compatibilityDate, cf: false, modules: true, modulesRoot: artifact,
    scriptPath: path.join(artifact, "events.mjs"), d1Databases: ["MAIL_DB"],
    bindings: { CF_ACCOUNT_ID: "fixture-account", CF_ZONE_ID: "fixture-zone",
      MAIL_DOMAIN: "mail.example.test", MAIL_TMP_DOMAIN: "tmp.example.test" },
    outboundService: failEgress,
  });
  const id = "synthetic-feedback-candidate";
  const recipient = "bcc@example.test";
  const event = {
    type: "cf.email.sending.message.delivered",
    source: { type: "email.sending", zoneId: "fixture-zone", domain: "tmp.example.test" },
    payload: { eventId: "candidate-delivered", messageId: `synthetic-provider-${id}`, sender: sender.toUpperCase(),
      recipient: recipient.toUpperCase() },
    metadata: { accountId: "fixture-account", eventSchemaVersion: 1, eventTimestamp: "2026-09-28t01:02:03.132z" },
  };
  try {
    const db = await mf.getD1Database("MAIL_DB");
    await applyMigrations(db, path.join(artifact, "mail-migrations"));
    await seedResourceAccount(db, issuer, "synthetic-recovery-owner");
    await accepted(db, undefined, id, "bounded synthetic body", false);
    await db.prepare("UPDATE send_requests SET sender=?1,envelope_json=?2 WHERE idem_key=?3")
      .bind(sender, JSON.stringify(["to@example.test", recipient]), id).run();
    const worker = await mf.getWorker();
    const deliver = async (...bodies) => worker.queue("candidate-lifecycle", bodies.map((body, index) =>
      ({ id: `fixture-${index}`, timestamp: new Date(1_790_000_000_999), attempts: 1, body })));
    const wrongRecipient = { ...event, payload: { ...event.payload, eventId: "candidate-wrong", recipient: "stranger@example.test" } };
    const wrongDate = { ...event, metadata: { ...event.metadata, eventTimestamp: "2026-09-31T01:02:03.132Z" } };
    const result = await deliver(event, wrongRecipient, wrongDate, event);
    assert.equal(result.outcome, "ok");
    assert.deepEqual(result.explicitAcks.sort(), ["fixture-0", "fixture-3"]);
    assert.deepEqual(result.retryMessages.map((entry) => entry.msgId).sort(), ["fixture-1", "fixture-2"]);

    const { results } = await db.prepare("SELECT event_id,local_message_id,recipient,kind,occurred_at FROM provider_events").all();
    assert.deepEqual(results, [{ event_id: "candidate-delivered", local_message_id: id, recipient,
      kind: "delivered", occurred_at: 1_790_557_323 }]);
    await db.prepare("UPDATE send_requests SET sender=NULL,envelope_json=NULL,content_purged_at=1 WHERE idem_key=?1")
      .bind(id).run();
    const purged = await deliver({ ...event, payload: { ...event.payload, eventId: "candidate-purged" } });
    assert.deepEqual(purged.explicitAcks, ["fixture-0"]);
    assert.equal(await db.prepare("SELECT COUNT(*) AS n FROM provider_events WHERE event_id='candidate-purged'").first("n"), 0);

    // Non-JSON structured-clone data fails before any lifecycle entry is processed.
    const binary = await deliver(event, new Uint8Array([1]));
    assert.equal(binary.retryBatch.retry, true);
    assert.deepEqual(binary.explicitAcks, []);
  } finally {
    await mf.dispose();
  }
});

test("Role Cron renews only a complete audited lease; uncertain forwarding is never treated as accepted", async () => {
  const probe = "amail-role-e2e@moesegfault.dev";
  const movedTo = "ops@example.test";
  const providerId = "0".repeat(32);
  let inventoryDrift = false;
  const providerCalls = [];
  const mf = new Miniflare({ compatibilityDate, modulesRoot: artifact, cf: false,
    d1Databases: ["ROLE_MONITOR"],
    bindings: { ROLE_REALM: "staging", ROLE_FORWARD_DESTINATION: movedTo,
      CF_ZONE_ID: providerId, CF_ACCOUNT_ID: providerId, CF_EMAIL_ROUTING_TOKEN: "fixture-token" },
    outboundService(request) {
      const url = new URL(request.url);
      assert.equal(url.origin, "https://api.cloudflare.com");
      assert.equal(request.headers.get("authorization"), "Bearer fixture-token");
      assert.equal(url.search, "?per_page=50&page=1");
      providerCalls.push(url.pathname);
      const destination = url.pathname.endsWith("/addresses");
      const result = destination ? [{ email: movedTo, verified: "fixture" }] : [{
        enabled: true, source: "api", matchers: [{ type: "literal", field: "to", value: probe }],
        actions: [{ type: "worker", value: ["amail-role-monitor-staging"] }],
      }];
      return Response.json({ success: true, result,
        result_info: { page: 1, per_page: 50, count: 1, total_count: inventoryDrift ? 2 : 1 },
      });
    },
    modules: modules(`
import RoleMonitor from "./role-monitor.mjs";
async function record(db, kind, body) {
  await db.prepare("INSERT INTO fixture_effects(kind,body) VALUES(?1,?2)").bind(kind, JSON.stringify(body)).run();
}
function fixture(env) {
  return { ...env,
    ROLE_ALERT: { send(data) { return record(env.ROLE_MONITOR, "alert", data); } },
    ROLE_TRACE_EVENTS: { async sendBatch(batch) {
      for (const { body } of batch) await record(env.ROLE_MONITOR, "trace", body);
    } },
  };
}
export default {
  async scheduled(_event, env, ctx) {
    await new RoleMonitor(ctx, fixture(env)).scheduled();
  },
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const target = fixture(env);
    target.ROLE_TEST_FAULT = url.searchParams.get("fault");
    const rejects = [];
    const message = {
      to: url.searchParams.get("to"),
      setReject(reason) { rejects.push(reason); },
      async forward(address, headers) {
        await record(env.ROLE_MONITOR, "forward", { address, headers: Object.fromEntries(headers.entries()) });
      },
    };
    try { await new RoleMonitor(ctx, target).email(message); }
    catch (error) { return Response.json({ error: error.message }); }
    return Response.json({ rejects });
  },
};`, "role-monitor"),
  });
  try {
    const db = await mf.getD1Database("ROLE_MONITOR");
    await db.batch((await readFile(path.join(artifact, "role-monitor-migrations/0001_role_monitor.sql"), "utf8"))
      .replace(/^--.*$/gm, "").split(";").map((stmt) => stmt.trim()).filter(Boolean).map((stmt) => db.prepare(stmt)));
    await db.exec("CREATE TABLE fixture_effects(seq INTEGER PRIMARY KEY,kind TEXT,body TEXT)");
    const query = (name) => db.prepare("SELECT body FROM fixture_effects WHERE kind=?1 ORDER BY seq").bind(name).all();
    const send = (to, fault) => mf.dispatchFetch(`http://fixture.test/?${new URLSearchParams({ to, ...(fault ? { fault } : {}) })}`);
    assert.deepEqual(await (await send("abuse@moesegfault.dev")).json(), { rejects: ["Recipient unavailable"] });
    assert.deepEqual(await (await send(probe.toUpperCase())).json(), { rejects: [] });
    const { results: [forward] } = await query("forward");
    const forwarded = JSON.parse(forward.body);
    assert.equal(forwarded.address, movedTo);
    const ref = forwarded.headers["x-amail-role-ref"];
    assert.match(ref, /^[0-9a-f-]{36}$/);
    assert.equal(await db.prepare("SELECT forward_state FROM role_arrivals WHERE id=?1").bind(ref).first("forward_state"), "accepted");
    await db.exec("UPDATE role_arrivals SET received_at=received_at-2000");

    const scheduled = async () => (await mf.getWorker()).scheduled();
    assert.equal((await scheduled()).outcome, "ok");
    const { results: [alert] } = await query("alert");
    const digest = JSON.parse(alert.body);
    assert.equal(digest.from, "mail@moesegfault.dev");
    assert.deepEqual(digest.to, [movedTo]);
    assert.match(digest.text, /staging_probe: 1 arrival\(s\), forward accepted/);
    assert.ok(digest.text.includes(ref));
    const readLease = () => db.prepare("SELECT lease_until FROM role_monitor_health WHERE singleton=1").first("lease_until");
    const lease = await readLease();
    assert.ok(lease > Date.now());
    assert.equal(providerCalls.length, 2);

    inventoryDrift = true;
    assert.notEqual((await scheduled()).outcome, "ok");
    assert.equal(await readLease(), lease);
    inventoryDrift = false;
    assert.deepEqual(await (await send(probe, "after_forward")).json(), { error: "role mail handling unavailable" });
    assert.equal(await db.prepare("SELECT COUNT(*) AS n FROM role_arrivals WHERE forward_state='unknown'").first("n"), 1);
    assert.notEqual((await scheduled()).outcome, "ok");
    assert.equal(await readLease(), lease);

    const { results } = await query("trace");
    const traces = results.map(({ body }) => JSON.parse(body));
    for (const code of ["email_accepted", "digest_accepted", "monitor_healthy", "destination_failed", "email_failed", "lease_failed"]) {
      assert.ok(traces.some((entry) => entry.code === code), code);
    }
    assert.ok(traces.every((entry) => entry.service === "role_monitor"));
    assert.ok(results.every(({ body }) => !body.includes(movedTo) && !body.includes(ref)));
  } finally {
    await mf.dispose();
  }
});
