import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { readFile, readdir } from "node:fs/promises";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";
import { build } from "esbuild";

const { outputFiles } = await build({
  entryPoints: ["src/profiles.ts", "src/search-jobs.ts"], outdir: ".",
  bundle: true, write: false, format: "esm",
});
const modules = await Promise.all(outputFiles.map(({ contents }) =>
  import(`data:text/javascript;base64,${Buffer.from(contents).toString("base64")}`)));
const [{ addressFilter, dispatchProfile, resolveProfile, sendScopes, narrowLeases, profileScope },
  { pollSearch }] = modules;
const migrations = new URL("../../deployment/mail-migrations/", import.meta.url);
const history = await Promise.all((await readdir(migrations)).sort()
  .filter((name) => /^\d{4}_.+\.sql$/.test(name)).map((name) => readFile(new URL(name, migrations), "utf8")));

const owner = { iss: "https://identity.example.test", sub: "owner", enrollment_fence: true };
const firstAddress = "first@mail.example.test";
const otherAddress = "second@tmpaddr.example.test";

function fixture(t) {
  const sqlite = new DatabaseSync(":memory:");
  t.after(() => sqlite.close());
  for (const migration of history) sqlite.exec(migration);
  sqlite.prepare("INSERT INTO resource_accounts(owner_iss,owner_sub) VALUES(?,?)").run(owner.iss, owner.sub);
  sqlite.prepare(`INSERT INTO resource_periods(owner_iss,owner_sub,period_start,period_end,accounted_at)
    VALUES(?,?,unixepoch('now','start of month'),unixepoch('now','start of month','+1 month'),unixepoch())`)
    .run(owner.iss, owner.sub);
  const seed = sqlite.prepare(`INSERT INTO addresses(address,local_part,owner_iss,owner_sub,slot,state,created_at,kind,generation,expires_at)
    VALUES(?,?,?,?,0,'active',?,?,?,?)`);
  seed.run(firstAddress, "first", owner.iss, owner.sub, Date.now(), "mail", "", null);
  seed.run(otherAddress, "second", owner.iss, owner.sub, Date.now(), "tmpaddr", randomUUID(), Date.now() + 600_000);

  const prepare = (sql, params = []) => {
    const statement = sqlite.prepare(sql);
    return {
      bind: (...values) => prepare(sql, values),
      first: () => statement.get(...params) ?? null,
      all: () => ({ results: statement.all(...params) }),
      run: () => ({ meta: statement.run(...params) }),
    };
  };
  const db = {
    prepare,
    batch(statements) {
      sqlite.exec("BEGIN");
      try {
        const results = statements.map((statement) => statement.run());
        sqlite.exec("COMMIT");
        return results;
      } catch (error) {
        sqlite.exec("ROLLBACK");
        throw error;
      }
    },
  };
  const makeRequest = (path, method, headers, body) => new Request(`https://mail.example.test${path}`, {
    method, headers, body: body === undefined ? undefined : JSON.stringify(body),
  });
  const api = async (path, headers = {}, body, method = "POST", principal = owner) =>
    (await dispatchProfile(makeRequest(path, method, headers, body), { MAIL_DB: db }, principal, path)).json();
  const start = async (holder_id = randomUUID()) => {
    const { lease_session } = await api("/v1/lease-sessions", {}, { holder_id });
    return { "X-Amail-Lease-Session": lease_session };
  };
  const acquire = (headers, address, mode) => api("/v1/leases/acquire", headers, { address, mode });
  const leaseAction = (action, headers, { address, lease_token: token }) =>
    api(`/v1/leases/${action}`, headers, { address, token });
  const principal = async (headers, user = owner) =>
    ({ ...user, profile: await resolveProfile(makeRequest("/v1/messages", "GET", headers), db, user) });
  const permitted = (user, address, write) =>
    !!sqlite.prepare(`SELECT 1 FROM addresses a WHERE a.address=? AND ${addressFilter(user, "a", write)}`).get(address);
  return { sqlite, db, api, start, acquire, leaseAction, principal, permitted };
}

test("legacy profiles and lease sessions contend on the same mailbox", async (t) => {
  const { db, api, start, acquire, leaseAction, principal, permitted } = fixture(t);
  const holder = randomUUID();
  const reader = await start(holder);
  assert.deepEqual(await start(holder), reader, "the same holder can retry startup");
  await assert.rejects(principal(reader, { ...owner, sub: "another-account" }), { code: "lease_session_expired" });
  await assert.rejects(principal({ "X-Amail-Profile-Session": reader["X-Amail-Lease-Session"] }),
    { code: "profile_session_expired" });

  const { session_token } = await api("/v1/profiles/activate", {}, { name: "user", terminal_id: randomUUID() });
  const legacy = { "X-Amail-Profile-Session": session_token };
  assert.deepEqual((await api("/v1/profiles", legacy, undefined, "GET")).profiles.map(({ name }) => name), ["user"]);
  await assert.rejects(api("/v1/profiles", reader, { name: "agent" }), { code: "profile_session_required" });
  await assert.rejects(principal({ ...reader, ...legacy }), { code: "ambiguous_lease_session" });

  const a = await acquire(reader, firstAddress, "read");
  const old = await acquire(legacy, firstAddress, "read");
  assert.equal(permitted(await principal(reader), firstAddress, false), true);
  assert.equal(permitted(await principal(reader), firstAddress, true), false);
  await assert.rejects(acquire(reader, firstAddress, "write"), { code: "mailbox_in_use" });
  await leaseAction("release", legacy, old);
  const writer = await acquire(reader, firstAddress, "write");
  assert.notEqual(a.lease_token, writer.lease_token, "upgrading rotates the lease");
  await assert.rejects(acquire(legacy, firstAddress, "read"), { code: "mailbox_in_use" });
  await leaseAction("release", reader, writer);
  const lock = await acquire(legacy, firstAddress, "write");
  await assert.rejects(acquire(reader, firstAddress, "read"), { code: "mailbox_in_use" });
  await leaseAction("release", legacy, lock);

  const [, legacyOwnerScope] = await sendScopes(db, await principal(reader));
  assert.deepEqual(await sendScopes(db, await principal(legacy)), [legacyOwnerScope, ""]);
});

test("renewal and request selection bind to individual lease generations", async (t) => {
  const { sqlite, start, acquire, leaseAction, principal, permitted } = fixture(t);
  const headers = await start();
  const competitor = await start();
  const old = await acquire(headers, firstAddress, "write");
  const other = await acquire(headers, otherAddress, "read");
  const narrowed = await principal({ ...headers, "X-Amail-Lease-Mailboxes": firstAddress });
  assert.equal(permitted(narrowed, firstAddress, true), true);
  assert.equal(permitted(narrowed, otherAddress, false), false);
  assert.equal(permitted(await principal({ ...headers, "X-Amail-Lease-Mailboxes": "" }), firstAddress, true), false);
  assert.equal((await leaseAction("renew", headers, other)).lease_token, other.lease_token);

  // Age just the writer, to model an unresponsive holder while other work continues.
  sqlite.prepare("UPDATE mailbox_leases SET lease_expires_at=0 WHERE address=?").run(firstAddress);
  assert.equal(permitted(narrowed, firstAddress, true), false, "an admitted request still checks expiry at the resource");
  await assert.rejects(leaseAction("renew", headers, old), { code: "mailbox_lease_expired" });
  const successor = await acquire(competitor, firstAddress, "write");
  assert.equal(permitted(await principal(headers), otherAddress, false), true);
  await leaseAction("release", competitor, successor);
  const replacement = await acquire(headers, firstAddress, "write");
  assert.notEqual(replacement.lease_token, old.lease_token);
  const existingHolds = { ...headers, "X-Amail-Lease-Holds": JSON.stringify({ [firstAddress]: old.lease_token }) };
  assert.equal(permitted(await principal(existingHolds), firstAddress, true), false);
  existingHolds["X-Amail-Lease-Holds"] = JSON.stringify({ [firstAddress]: replacement.lease_token });
  assert.equal(permitted(await principal(existingHolds), firstAddress, true), true);
  await leaseAction("release", headers, old);
  await assert.rejects(acquire(competitor, firstAddress, "write"), { code: "mailbox_in_use" });
});


test("pre-profile clients retain access except during an incompatible new lease", async (t) => {
  const { start, acquire, principal, permitted } = fixture(t);
  const old = await principal({});
  const session = await start();
  assert.equal((await principal({})).profile, null);
  const reader = await acquire(session, firstAddress, "read");
  assert.equal(permitted(old, firstAddress, false), true);
  assert.equal(permitted(old, firstAddress, true), false);
  assert.equal(permitted(old, otherAddress, true), true);

  const writer = await acquire(session, firstAddress, "write");
  assert.notEqual(writer.lease_token, reader.lease_token);
  assert.equal(permitted(old, firstAddress, false), false);
  assert.equal(permitted(old, firstAddress, true), false);
});

test("resuming a named search tolerates unrelated leases and a renewed holder", async (t) => {
  const { sqlite, db, start, acquire, leaseAction, principal } = fixture(t);
  const headers = await start();
  const original = await acquire(headers, firstAddress, "read");
  const user = await principal(headers);
  const id = randomUUID();
  const now = Date.now();
  sqlite.prepare(`INSERT INTO search_jobs(id,owner_iss,owner_sub,request_json,state_json,state,
    created_at,expires_at,profile_scope,lease_mailboxes) VALUES(?,?,?,?,?,'done',?,?,?,?)`).run(
    id, owner.iss, owner.sub, JSON.stringify({ mailbox: firstAddress }),
    JSON.stringify({ high_water: now, generation: 0, marker: null, hits: [] }), now, now + 60_000,
    await profileScope(narrowLeases(user, [firstAddress])), JSON.stringify([firstAddress]));
  await acquire(headers, otherAddress, "read");
  await leaseAction("release", headers, original);
  await assert.rejects(pollSearch({ MAIL_DB: db }, await principal(headers), id, "without-required-lease"), { status: 404 });

  const replacement = await acquire(headers, firstAddress, "read");
  assert.notEqual(replacement.lease_token, original.lease_token);
  const resumed = await pollSearch({ MAIL_DB: db }, await principal(headers), id, "resumed");
  assert.equal(resumed.status, 200);
  assert.deepEqual((await resumed.json()).messages, []);
});
