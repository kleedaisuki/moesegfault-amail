import { AppError, hex, utf8, type Env, type MailDatabase, type Principal, type Trace } from "./common";
import type { PhaseDatabase } from "./maintenance-budget";
import {
  accountTemporaryLimit, accrue, applySnapshot, resourceStatus, type Plan,
} from "./resource";

type Owner = Pick<Principal, "iss" | "sub">;
type JsonRecord = Record<string, unknown>;
type Method = "GET" | "POST";
type BillingBindings = Pick<Env, "IDENTITY_ISSUER" | "BILLING_BASE_URL"
  | "BILLING_SUBSCRIBE_ORIGIN" | "BILLING_RETURN_URL" | "BILLING_SERVICE_KEY">;

const ASCII_CODE = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
const MAX_SERVICE_BYTES = 64 * 1024;
const SERVICE_TIMEOUT_MS = 15_000;
const CREATE_PATH = "/v1/service/amail/authorizations";
const ACCOUNT_PATH = "/v1/service/amail/accounts";

function unavailable(): AppError {
  return new AppError(503, "billing_unavailable");
}

function serviceUnavailable(): AppError {
  return new AppError(503, "service_unavailable");
}

function object(value: unknown): JsonRecord | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as JsonRecord
    : null;
}

function integer(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value);
}

function seconds(): number {
  return Math.floor(Date.now() / 1000);
}

// Billing receives an opaque pairwise identity key, never a raw Identity subject.
export async function billingOwnerId(user: Owner): Promise<string> {
  const prefix = utf8.encode("amail-owner-v020\0");
  const issuer = utf8.encode(user.iss);
  const subject = utf8.encode(user.sub);
  const input = new Uint8Array(prefix.length + 16 + issuer.length + subject.length);
  const view = new DataView(input.buffer);
  input.set(prefix);
  view.setBigUint64(prefix.length, BigInt(issuer.length));
  input.set(issuer, prefix.length + 8);
  const next = prefix.length + 8 + issuer.length;
  view.setBigUint64(next, BigInt(subject.length));
  input.set(subject, next + 8);
  return hex(new Uint8Array(await crypto.subtle.digest("SHA-256", input)));
}

interface Realm {
  base: string;
  subscribe: string;
  returnUrl: string;
  verificationUri: string;
}

const PROD = {
  base: "https://billing.moesegfault.dev",
  subscribe: "https://subscribe.moesegfault.dev",
  returnUrl: "https://amail.moesegfault.dev/billing/return",
  verificationUri: "https://mail.moesegfault.dev/billing/device",
};
const STAGING = {
  base: "https://billing-staging.moesegfault.dev",
  subscribe: "https://subscribe-staging.moesegfault.dev",
  returnUrl: "https://amail-staging.moesegfault.dev/billing/return",
  verificationUri: "https://mail-staging.moesegfault.dev/billing/device",
};

function realm(env: BillingBindings): Realm {
  switch (env.IDENTITY_ISSUER) {
    case "https://identity.moesegfault.dev": return PROD;
    case "https://identity-staging.moesegfault.dev": return STAGING;
    case undefined: throw serviceUnavailable();
    default: throw unavailable();
  }
}

// Only fixed realm-local origins may receive the Billing service credential.
function configuration(env: BillingBindings): Realm {
  const current = realm(env);
  const { BILLING_BASE_URL, BILLING_SUBSCRIBE_ORIGIN, BILLING_RETURN_URL } = env;
  if (BILLING_BASE_URL === undefined || BILLING_SUBSCRIBE_ORIGIN === undefined
      || BILLING_RETURN_URL === undefined) throw serviceUnavailable();
  if (current.base !== BILLING_BASE_URL || current.subscribe !== BILLING_SUBSCRIBE_ORIGIN
      || current.returnUrl !== BILLING_RETURN_URL) throw unavailable();
  return current;
}

function validAuthorizationUrl(config: Realm, raw: string): boolean {
  if (utf8.encode(raw).length > 512) return false;
  try {
    const url = new URL(raw);
    return url.origin === config.subscribe && !url.username && !url.password
      && !raw.includes("?") && !raw.includes("#") && url.pathname.startsWith("/amail/authorize/");
  } catch {
    return false;
  }
}

async function readBounded(body: ReadableStream<Uint8Array> | null, limit: number, overflow: () => AppError): Promise<Uint8Array> {
  if (body === null) throw serviceUnavailable();
  const reader = body.getReader();
  let bytes = new Uint8Array(0);
  let length = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) return bytes.subarray(0, length);
      if (value.length > limit - length) {
        void reader.cancel().catch(() => {});
        throw overflow();
      }
      if (length + value.length > bytes.length) {
        const expanded = new Uint8Array(Math.min(limit, Math.max(length + value.length, bytes.length * 2)));
        expanded.set(bytes.subarray(0, length));
        bytes = expanded;
      }
      bytes.set(value, length);
      length += value.length;
    }
  } finally {
    reader.releaseLock();
  }
}

function decodeJson(bytes: Uint8Array, invalid: () => AppError): string {
  try {
    return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
  } catch {
    throw invalid();
  }
}

function parseJson(source: string, invalid: () => AppError): unknown {
  try {
    return JSON.parse(source);
  } catch {
    throw invalid();
  }
}

async function billingRequest(
  env: BillingBindings, trace: Trace, requestId: string, method: Method, path: string,
  body?: string, key?: string, origin?: string | null,
): Promise<JsonRecord> {
  const config = configuration(env);
  const span = trace.dependency(requestId, "billing_http").continueFrom(origin ?? undefined);
  if (env.BILLING_SERVICE_KEY === undefined) throw serviceUnavailable();
  const headers = new Headers({
    "Authorization": `Bearer ${env.BILLING_SERVICE_KEY}`,
    "Content-Type": "application/json",
    "traceparent": span.traceparent(),
  });
  if (key !== undefined) headers.set("Idempotency-Key", key);

  const abort = new AbortController();
  let status: number | undefined;
  let timeout: ReturnType<typeof setTimeout> | null = null;
  const deadline = new Promise<never>((_, reject) => {
    timeout = setTimeout(() => {
      abort.abort();
      reject(unavailable());
    }, SERVICE_TIMEOUT_MS);
  });
  const exchange = (async () => {
    const response = await fetch(config.base + path, {
      method, headers, body, redirect: "manual", signal: abort.signal,
    });
    status = response.status;
    if (!response.ok) {
      void response.body?.cancel().catch(() => {});
      throw unavailable();
    }
    // Only callers that need fields interpret the response shape. A valid
    // non-object reply cannot supply any trusted field or acknowledge usage.
    const bytes = await readBounded(response.body, MAX_SERVICE_BYTES, unavailable);
    return object(parseJson(decodeJson(bytes, unavailable), unavailable)) ?? {};
  })();

  let success = false;
  try {
    const result = await Promise.race([exchange, deadline]);
    success = true;
    return result;
  } catch (error) {
    if (abort.signal.aborted) throw unavailable();
    if (error instanceof AppError) throw error;
    throw serviceUnavailable();
  } finally {
    clearTimeout(timeout);
    span.finishHttp(success, status);
  }
}

function plan(raw: unknown): Plan {
  switch (raw) {
    case "free": case "amail-free": return "free";
    case "lite": case "amail-lite": return "lite";
    case "plus": case "amail-plus": return "plus";
    default: throw AppError.bad("invalid_billing_plan");
  }
}

function canonicalUuid(raw: string): string {
  // The canonical Rust formatter requires lower-case, hyphenated text.
  if (raw.length !== 36 || !/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(raw)) {
    throw AppError.bad("invalid_idempotency_key");
  }
  return raw;
}

function validRemoteId(raw: unknown): raw is string {
  return typeof raw === "string" && raw.length >= 32 && raw.length <= 128 && !/[^A-Za-z0-9_-]/.test(raw);
}

interface Creation {
  action: "subscribe" | "manage";
  plan: string | null;
  deviceCode: boolean;
}

function objectFields(source: string): number {
  let depth = 0;
  let members = 0;
  // JSON has already been validated. Quoted strings are consumed whole so
  // punctuation inside values cannot hide a duplicate top-level field.
  for (const [token] of source.matchAll(/"(?:[^"\\]|\\[\s\S])*"|[\[\]{}:]/g)) {
    if (token === "{" || token === "[") depth++;
    if (token === "}" || token === "]") depth--;
    if (depth === 1 && token === ":") members++;
  }
  return members;
}

async function creation(request: Request): Promise<Creation> {
  const bytes = await readBounded(request.body, 2048, () => new AppError(413, "request_too_large"));
  const invalid = () => AppError.bad("invalid_json");
  const source = decodeJson(bytes, invalid);
  const value = parseJson(source, invalid);
  let action: unknown, selected: unknown, device: unknown;
  if (Array.isArray(value)) {
    // Serde's existing struct decoder also accepts positional fields.
    if (value.length < 2 || value.length > 3) throw invalid();
    [action, selected, device = false] = value;
  } else {
    const record = object(value);
    if (record === null) throw invalid();
    const keys = Object.keys(record);
    if (keys.length !== objectFields(source) || keys.some((key) => !["action", "plan", "device_code"].includes(key))) {
      throw invalid();
    }
    ({ action, plan: selected, device_code: device = false } = record);
  }
  if (typeof action !== "string" || (selected != null && typeof selected !== "string") || typeof device !== "boolean") {
    throw invalid();
  }
  if ((action !== "subscribe" && action !== "manage") || (action === "manage" && selected != null)) {
    throw AppError.bad("invalid_billing_action");
  }
  return { action, plan: selected ?? null, deviceCode: device };
}

interface BillingSession {
  id: string;
  action: "subscribe" | "manage";
  requested_plan: Plan;
  remote_id: string | null;
  authorization_url: string | null;
  state: string;
  expires_at: number;
  user_code: string | null;
}

async function session(database: MailDatabase, user: Owner, id: string): Promise<BillingSession> {
  const row = await database.prepare(`SELECT id,action,requested_plan,remote_id,authorization_url,state,expires_at,user_code
    FROM billing_sessions WHERE owner_iss=?1 AND owner_sub=?2 AND id=?3`)
    .bind(user.iss, user.sub, id).first<BillingSession>();
  if (row === null) throw AppError.notFound();
  return row;
}

function sessionResponse(row: BillingSession, env: Env): Response {
  const base = {
    session_id: row.id,
    state: row.state,
    authorization_url: row.authorization_url,
    expires_at: row.expires_at,
    retry_after_ms: row.user_code === null ? 1500 : 2000,
  };
  if (row.user_code === null) return Response.json(base);
  const verificationUri = realm(env).verificationUri;
  return Response.json({
    ...base,
    user_code: row.user_code,
    verification_uri: verificationUri,
    verification_uri_complete: `${verificationUri}?user_code=${row.user_code}`,
    expires_in: Math.max(0, row.expires_at - seconds()),
    interval: 2,
  });
}

async function expire(env: Env, database: MailDatabase, user: Owner, id: string): Promise<Response> {
  await database.prepare(`UPDATE billing_sessions SET state='expired'
    WHERE owner_iss=?1 AND owner_sub=?2 AND id=?3 AND state='pending'`).bind(user.iss, user.sub, id).run();
  return sessionResponse(await session(database, user, id), env);
}

function newCode(): string {
  const random = crypto.getRandomValues(new Uint8Array(10));
  const code = Array.from(random, (byte) => ASCII_CODE[byte & 31]).join("");
  return `${code.slice(0, 5)}-${code.slice(5)}`;
}

function normalizeCode(raw: string): string | null {
  const code = raw.replace(/[ \t\n\r\f-]/g, "").replace(/[a-z]/g, (ch) => ch.toUpperCase());
  if (code.length !== 10 || Array.from(code).some((character) => !ASCII_CODE.includes(character))) return null;
  return `${code.slice(0, 5)}-${code.slice(5)}`;
}

function navigationPage(env: Env, message: string): Response {
  const { subscribe } = configuration(env);
  return new Response(`<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>amail billing</title><main><h1>Open your amail billing request</h1><p>Enter the code from your own amail terminal. Continue only if you requested this billing session. This step does not approve a subscription or spending limit; review and confirm those on Subscribe.</p><p>${message}</p><form method=post action=/billing/device><label>Code <input name=user_code autocomplete=off required maxlength=32></label><button type=submit>Continue to Subscribe</button></form></main></html>`, {
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "Referrer-Policy": "no-referrer",
      "X-Content-Type-Options": "nosniff",
      "Content-Security-Policy": `default-src 'none'; form-action 'self' ${subscribe}; frame-ancestors 'none'; base-uri 'none'`,
    },
  });
}

// Navigation can locate an existing session; only authenticated Subscribe can grant consent.
export async function billingDeviceNavigation(request: Request, env: Env): Promise<Response> {
  const input = request.method === "GET"
    ? new URL(request.url).search.slice(1)
    : new TextDecoder("utf-8", { fatal: false, ignoreBOM: true }).decode(
      await readBounded(request.body, 256, () => AppError.bad("invalid_billing_user_code")),
    );
  // Prepending '?' lets URLSearchParams preserve an actual '?' at the start of a POST field.
  const fields = new URLSearchParams("?" + input);
  if (fields.entries().next().done) return navigationPage(env, "");
  const raw = fields.get("user_code");
  const code = raw === null ? null : normalizeCode(raw);
  if (code === null) return navigationPage(env, "Check the code shown by your terminal.");

  const navigation = await env.MAIL_DB.prepare(`SELECT authorization_url FROM billing_sessions
    WHERE user_code=?1 AND state='pending' AND expires_at>?2 AND authorization_url IS NOT NULL`)
    .bind(code, seconds()).first<{ authorization_url: string }>();
  if (navigation === null) {
    return navigationPage(env, "This code is unavailable or expired. Check the original terminal session.");
  }
  if (!validAuthorizationUrl(configuration(env), navigation.authorization_url)) throw unavailable();
  return new Response(null, {
    status: 303,
    headers: {
      "Location": navigation.authorization_url,
      "Referrer-Policy": "no-referrer",
      "Cache-Control": "no-store",
    },
  });
}

export async function createBillingSession(
  request: Request, env: Env, user: Principal, requestId: string, trace: Trace,
): Promise<Response> {
  const header = request.headers.get("Idempotency-Key");
  if (header === null) throw AppError.bad("idempotency_key_required");
  const key = canonicalUuid(header);
  const body = await creation(request);
  const database = env.MAIL_DB;
  const account = await resourceStatus(database, user);
  const requested = plan(body.action === "subscribe" ? body.plan : account.plan);
  const now = seconds();
  await database.prepare(`INSERT INTO billing_sessions
    (id,owner_iss,owner_sub,action,requested_plan,created_at,expires_at,origin_traceparent,user_code)
    VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9) ON CONFLICT(owner_iss,owner_sub,id) DO NOTHING`)
    .bind(key, user.iss, user.sub, body.action, requested, now, now + 1800,
      trace.traceparent(), body.deviceCode ? newCode() : null).run();
  const row = await session(database, user, key);
  if ((row.user_code !== null) !== body.deviceCode || row.action !== body.action
      || (body.action === "subscribe" && row.requested_plan !== requested)) {
    throw AppError.conflict("idempotency_conflict");
  }
  if (row.state !== "pending" || row.remote_id !== null) return sessionResponse(row, env);
  if (row.expires_at <= now) return expire(env, database, user, key);

  const config = configuration(env);
  const receipt = await billingRequest(env, trace, requestId, "POST", CREATE_PATH, JSON.stringify({
    currency: "USD",
    overage_budget_micros: 0,
    owner_id: await billingOwnerId(user),
    plan_id: `amail-${row.requested_plan}`,
    return_url: config.returnUrl,
  }), key);
  const { authorization_id: id, authorization_url: url, expires_at: expires } = receipt;
  if (!validRemoteId(id) || typeof url !== "string" || !validAuthorizationUrl(config, url)
      || !integer(expires) || expires <= now || expires > now + 3600) throw unavailable();

  await database.prepare(`UPDATE billing_sessions SET remote_id=?1,authorization_url=?2,expires_at=?3
    WHERE owner_iss=?4 AND owner_sub=?5 AND id=?6 AND state='pending' AND remote_id IS NULL`)
    .bind(id, url, expires, user.iss, user.sub, key).run();
  return sessionResponse(await session(database, user, key), env);
}

function validCurrency(currency: unknown, contract: unknown): boolean {
  return (currency === "USD" && contract === "amail-v0.2.0-usd-v1")
    || (currency === "CNY" && contract === "amail-v0.2.0");
}

async function applyBinding(database: MailDatabase, user: Owner, expectedOwner: string, value: unknown): Promise<void> {
  const binding = object(value);
  if (binding === null) throw unavailable();
  const now = seconds();
  const { owner_id: owner, product_id: product, currency, contract_version: contract,
    overage_budget_micros: budget, updated_at: updated, authorization_id: authorization,
    valid_until: validity } = binding;
  let selected: Plan;
  try {
    selected = plan(binding.plan_id);
  } catch {
    throw unavailable();
  }
  if (owner !== expectedOwner || product !== "amail" || !validCurrency(currency, contract)
      || !integer(budget) || budget < 0 || budget > 1_000_000_000_000
      || !integer(updated) || updated < 0 || updated > now + 30 || !validRemoteId(authorization)
      || (validity == null ? selected !== "free" : !integer(validity))) {
    throw unavailable();
  }

  const until = validity == null ? null : validity as number;
  const expired = until !== null && until <= now;
  // Causal context belongs to the actual authority receipt, not the most recent poll.
  const origin = await database.prepare(`SELECT origin_traceparent FROM billing_sessions
    WHERE owner_iss=?1 AND owner_sub=?2 AND remote_id=?3 LIMIT 1`)
    .bind(user.iss, user.sub, authorization).first<{ origin_traceparent: string | null }>();
  await applySnapshot(database, user, {
    plan: expired ? "free" : selected,
    billing_owner_id: expectedOwner,
    overage_budget_micros: expired || currency !== "USD" ? 0 : budget,
    valid_until: expired ? null : until,
    authority_updated_at: updated,
    authorization_id: authorization,
    origin_traceparent: origin?.origin_traceparent ?? null,
  });
}

export async function pollBillingSession(
  env: Env, user: Principal, id: string, requestId: string, trace: Trace,
): Promise<Response> {
  const key = canonicalUuid(id);
  const database = env.MAIL_DB;
  const row = await session(database, user, key);
  if (row.state !== "pending") return sessionResponse(row, env);
  if (row.remote_id === null) {
    return row.expires_at <= seconds() ? expire(env, database, user, key) : sessionResponse(row, env);
  }
  const owner = await billingOwnerId(user);
  const receipt = await billingRequest(env, trace, requestId, "GET", `${CREATE_PATH}/${row.remote_id}`);
  const authorization = object(receipt.authorization);
  if (authorization?.id !== row.remote_id || authorization.owner_id !== owner) throw unavailable();

  let state: string;
  switch (authorization.status) {
    case "approved":
    case "completed": {
      // When a newer authorization superseded this one, project only current authority.
      const binding = receipt.binding ?? (await billingRequest(env, trace, requestId, "GET", `${ACCOUNT_PATH}/${owner}`)).binding;
      await applyBinding(database, user, owner, binding);
      state = "completed";
      break;
    }
    case "cancelled": case "denied": state = "cancelled"; break;
    case "pending": case "expired": case "failed": state = authorization.status; break;
    default: throw unavailable();
  }
  await database.prepare(`UPDATE billing_sessions SET state=?1
    WHERE owner_iss=?2 AND owner_sub=?3 AND id=?4 AND state='pending'`)
    .bind(state, user.iss, user.sub, key).run();
  return sessionResponse(await session(database, user, key), env);
}

export async function refreshBilling(env: Env, user: Principal, requestId: string, trace: Trace): Promise<void> {
  const database = env.MAIL_DB;
  const account = await resourceStatus(database, user);
  if (account.billing_owner_id === null) return;
  const owner = await billingOwnerId(user);
  const receipt = await billingRequest(env, trace, requestId, "GET", `${ACCOUNT_PATH}/${owner}`);
  await applyBinding(database, user, owner, receipt.binding);
}

export async function billingStatus(env: Env, user: Principal, requestId: string, trace: Trace): Promise<Response> {
  await refreshBilling(env, user, requestId, trace);
  const current = await resourceStatus(env.MAIL_DB, user);
  const { billing_owner_id, authorization_id, origin_traceparent, ...account } = current;
  return Response.json({
    api_version: "2",
    version: "0.2.0",
    account: { ...account, included_tmpaddr_addresses: accountTemporaryLimit(current) },
    rates: {
      currency: "USD",
      outbound_micros: 1000,
      storage_gb_month_micros: 150_000,
      address_month_micros: 500_000,
    },
    settlement_state: "accrued_unsettled",
    payment_collection_available: false,
  });
}

interface Usage {
  event_id: string;
  billing_owner_id: string;
  period_start: number;
  period_end: number;
  meter: string;
  quantity: string;
  amount_micros: number;
  occurred_at: number;
  authorization_id: string;
  authorized_at: number;
  origin_traceparent: string | null;
  currency: string;
}

function matchesUsage(receipt: JsonRecord, event: Usage): boolean {
  const record = Object.hasOwn(receipt, "event") ? object(receipt.event) : receipt;
  return record?.event_id === event.event_id && record.currency === event.currency
    && record.amount_micros === event.amount_micros;
}

function usagePayload(event: Usage): string {
  // Keep the legacy JSON field ordering on identical idempotent replays.
  const payload = {
    amount_micros: event.amount_micros,
    authorization_id: event.authorization_id,
    authorized_at: event.authorized_at,
    currency: event.currency,
    event_id: event.event_id,
    meter: event.meter,
    occurred_at: event.occurred_at,
    owner_id: event.billing_owner_id,
    period_end: event.period_end,
    period_start: event.period_start,
  };
  // D1 byte-seconds can exceed Number's exact range. Keep the SQL integer's
  // decimal digits while sending the numeric field the service expects.
  if (!/^[0-9]+$/.test(event.quantity)) throw unavailable();
  return JSON.stringify(payload).slice(0, -1) + `,"quantity":${event.quantity}}`;
}

export async function maintainBilling(
  env: BillingBindings, database: PhaseDatabase, trace: Trace, requestId: string,
): Promise<void> {
  const owners = await database.prepare(`SELECT owner_iss,owner_sub FROM resource_accounts
    WHERE billing_owner_id IS NOT NULL ORDER BY accounting_tick,owner_iss,owner_sub LIMIT 2`)
    .all<{ owner_iss: string; owner_sub: string }>();
  for (const { owner_iss: iss, owner_sub: sub } of owners.results) {
    try {
      await accrue(database, { iss, sub });
    } catch {
      throw new Error("billing_reconciliation_failed");
    }
  }

  const events = await database.prepare(`SELECT event_id,billing_owner_id,period_start,period_end,meter,
    CAST(quantity AS TEXT) AS quantity,amount_micros,occurred_at,authorization_id,authorized_at,origin_traceparent,currency
    FROM resource_outbox WHERE delivered_at IS NULL AND next_attempt_at<=unixepoch()
    ORDER BY next_attempt_at,occurred_at,event_id LIMIT 3`).all<Usage>();
  let failed = false;
  for (const event of events.results) {
    database.ensureRemaining(1);
    let valid = false;
    try {
      const receipt = await billingRequest(env, trace, requestId, "POST", "/v1/service/amail/usage",
        usagePayload(event), event.event_id, event.origin_traceparent);
      valid = matchesUsage(receipt, event);
    } catch {
      // Ambiguous ingestion retries the same immutable event; absence of a
      // matching receipt must not be shown as settlement.
    }
    if (valid) {
      await database.prepare(`UPDATE resource_outbox SET delivered_at=unixepoch()
        WHERE event_id=?1 AND delivered_at IS NULL`).bind(event.event_id).run();
    } else {
      failed = true;
      await database.prepare(`UPDATE resource_outbox
        SET attempts=attempts+1,next_attempt_at=unixepoch()+MIN(86400,300*(1<<MIN(attempts,8)))
        WHERE event_id=?1 AND delivered_at IS NULL`).bind(event.event_id).run();
    }
  }
  if (failed) throw new Error("billing_reconciliation_failed");
}
