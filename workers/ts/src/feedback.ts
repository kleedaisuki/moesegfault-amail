import { AppError, fromBase64Url, hex, iso, parseDate, utf8, validUuid, type Env, type MailDatabase, type Principal } from "./common";
import { messageLinks, messageVisibility } from "./messages";
import { messageFilter, profileScope, sendScope } from "./profiles";
import { accountSendingAllowance, GLOBAL_OUTBOUND_RECIPIENTS_PER_DAY, resourceStatus, SENDS_PER_MINUTE } from "./resource";

const kinds = new Set(["deferred", "delivered", "bounced", "failed", "rejected", "complained"]);
const cursorLifetimeMs = 3_600_000;
const retentionDays = 90;

export function storedRejection(code: string | null): AppError | null {
  switch (code) {
    case "recipient_suppressed":
    case "recipient_not_allowed":
      return new AppError(403, code);
    case "provider_rate_limited":
    case "provider_daily_limit":
      return new AppError(429, code);
    default:
      return null;
  }
}

async function outboundVisible(database: MailDatabase, user: Principal, id: string): Promise<boolean> {
  const witness = await database.prepare(`SELECT 1 AS visible FROM messages m
    WHERE m.id=?1 AND m.owner_iss=?2 AND m.owner_sub=?3 AND m.direction='outbound'
      AND ${messageVisibility("m")} AND ${messageFilter(user, "m")}`)
    .bind(id, user.iss, user.sub).first<{ visible: number }>();
  return witness?.visible === 1;
}

async function outboundOwned(database: MailDatabase, user: Principal, id: string) {
  if (!await outboundVisible(database, user, id)) throw AppError.notFound();
}

interface SendRow {
  message_id: string | null;
  state: string;
  created_at: number;
  rejection_code: string | null;
}

export async function sendReceipt(env: Env, user: Principal, key: string, requestId: string): Promise<Response> {
  if (!validUuid(key)) throw AppError.bad("invalid_idempotency_key");
  const db = env.MAIL_DB;
  const row = await db.prepare(`SELECT message_id,state,created_at,rejection_code FROM send_requests
    WHERE owner_iss=?1 AND owner_sub=?2 AND idem_key=?3 AND content_purged_at IS NULL
      AND (profile_scope=?4 OR (?5=1 AND profile_scope=''))`)
    .bind(user.iss, user.sub, key, await sendScope(user), Number(user.profile?.is_user ?? false))
    .first<SendRow>();
  if (!row) throw AppError.notFound();
  const code = storedRejection(row.rejection_code)?.code;
  const id = row.message_id;
  // Deleted content is never re-exposed through a durable, non-content receipt.
  const visible = id !== null && await outboundVisible(db, user, id);
  return Response.json({
    idempotency_key: key,
    id,
    state: row.state === "sent" ? "accepted" : row.state,
    projection_state: row.state === "sent" ? "archived" : row.state === "accepted" ? "pending" : "not_applicable",
    created_at: iso(row.created_at),
    request_id: requestId,
    interpretation: "provider_acceptance_not_delivery_confirmation",
    ...(code === undefined ? {} : { rejection_code: code }),
    ...(visible ? { links: { ...messageLinks(id, true), message: `/v1/messages/${id}` } } : {}),
  });
}

interface OutcomeRow {
  recipient: string;
  kind: string;
  occurred_at: number;
  event_id: string;
}

export async function outcomes(env: Env, user: Principal, id: string, requestId: string): Promise<Response> {
  const db = env.MAIL_DB;
  await outboundOwned(db, user, id);
  const { results } = await db.prepare(`SELECT recipient,kind,occurred_at,event_id FROM recipient_outcomes
    WHERE local_message_id=?1 AND owner_iss=?2 AND owner_sub=?3
      AND EXISTS (SELECT 1 FROM messages m WHERE m.id=recipient_outcomes.local_message_id
        AND ${messageFilter(user, "m")}) ORDER BY recipient LIMIT 50`)
    .bind(id, user.iss, user.sub).all<OutcomeRow>();
  return Response.json({
    id,
    outcomes: results.map((row) => ({ ...row, occurred_at: iso(row.occurred_at * 1000) })),
    retention_days: retentionDays,
    interpretation: "risk_precedence_provider_feedback_not_read_confirmation",
    links: { events: `/v1/messages/${id}/events` },
    request_id: requestId,
  });
}

interface EventFilters {
  kind: string | null;
  since: number | null;
  message_id: string | null;
}

interface EventQuery {
  filters: EventFilters;
  limit: number;
  cursor: string | null;
}

function eventQuery(request: Request, messageId: string | null): EventQuery {
  const filters: EventFilters = { kind: null, since: null, message_id: messageId };
  const query: EventQuery = { filters, limit: 20, cursor: null };
  const seen = new Set<string>();
  const bad = () => AppError.bad("invalid_events_query");
  for (const [name, value] of new URL(request.url).searchParams) {
    if (seen.has(name) || utf8.encode(value).length > 2048) throw bad();
    seen.add(name);
    switch (name) {
      case "kind":
        if (!kinds.has(value)) throw bad();
        filters.kind = value;
        break;
      case "since": {
        if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$(?![\s\S])/.test(value)) {
          throw bad();
        }
        const at = parseDate(value);
        if (at === undefined || at < 0) throw bad();
        filters.since = Math.ceil(at / 1000);
        break;
      }
      case "message_id":
        if (messageId !== null || !validUuid(value)) throw bad();
        filters.message_id = value;
        break;
      case "limit": {
        if (!/^\+?[0-9]+$(?![\s\S])/.test(value)) throw bad();
        const limit = Number(value);
        if (limit < 1 || limit > 100) throw bad();
        query.limit = limit;
        break;
      }
      case "cursor":
        if (!value) throw bad();
        query.cursor = value;
        break;
      default:
        throw bad();
    }
  }
  return query;
}

interface EventCursor {
  version: 1;
  scope: string;
  high_water: number;
  expires_at: number;
  received_at: number;
  event_id: string;
}

async function eventScope(filters: EventFilters, user: Principal): Promise<string> {
  // Preserve the serialized Rust struct field order; the scope continues across runtimes.
  const fields = [filters, user.iss, user.sub];
  if (user.profile) fields.push(await profileScope(user));
  return hex(new Uint8Array(await crypto.subtle.digest("SHA-256", utf8.encode(JSON.stringify(fields)))));
}

function base64Url(bytes: Uint8Array): string {
  return btoa(Array.from(bytes, (byte) => String.fromCharCode(byte)).join(""))
    .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function cursorFields(raw: string): Map<string, string | bigint> {
  // The cursor is a flat record. Keep integer tokens and duplicate keys visible as serde does.
  const stringToken = String.raw`"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"`;
  const ws = String.raw`[ \t\r\n]*`;
  const start = new RegExp(`^${ws}\\{`).exec(raw);
  if (!start) throw new TypeError("cursor object");
  const field = new RegExp(`${ws}(${stringToken})${ws}:${ws}(${stringToken}|-?(?:0|[1-9][0-9]*))${ws}([,}])`, "y");
  field.lastIndex = start[0].length;
  const entries = new Map<string, string | bigint>();
  for (let hit = field.exec(raw); hit; hit = field.exec(raw)) {
    const name = JSON.parse(hit[1]!) as string;
    const literal = hit[2]!;
    const value = literal.startsWith('"') ? JSON.parse(literal) as string : BigInt(literal);
    if (entries.has(name) || /[\uD800-\uDFFF]/u.test(name) ||
        (typeof value === "string" && /[\uD800-\uDFFF]/u.test(value))) {
      throw new TypeError("cursor field");
    }
    entries.set(name, value);
    if (hit[3] === "}" && /^[ \t\r\n]*$(?![\s\S])/.test(raw.slice(field.lastIndex))) return entries;
    if (hit[3] !== "," || entries.size >= 6) break;
  }
  throw new TypeError("cursor fields");
}

function decodeCursor(raw: string, expected: string, at: number): EventCursor {
  const bad = () => AppError.bad("invalid_events_cursor");
  let values: Map<string, string | bigint>;
  try {
    const bytes = fromBase64Url(raw);
    if (base64Url(bytes) !== raw) throw bad();
    values = cursorFields(new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes));
  } catch {
    throw bad();
  }
  const high = values.get("high_water");
  const expiry = values.get("expires_at");
  const receipt = values.get("received_at");
  const id = values.get("event_id");
  const max = 0x7fff_ffff_ffff_ffffn;
  if (values.size !== 6 || values.get("version") !== 1n || values.get("scope") !== expected ||
      typeof high !== "bigint" || high < 1n || high > max ||
      typeof expiry !== "bigint" || expiry < -max - 1n || expiry > BigInt(at + cursorLifetimeMs) ||
      typeof receipt !== "bigint" || receipt < 0n || receipt > max ||
      typeof id !== "string" || id.length === 0 || utf8.encode(id).length > 512) {
    throw bad();
  }
  if (expiry <= BigInt(at)) throw new AppError(410, "events_cursor_expired");
  return { version: 1, scope: expected, high_water: Number(high), expires_at: Number(expiry),
    received_at: Number(receipt), event_id: id };
}

interface EventRow {
  event_id: string;
  local_message_id: string;
  recipient: string;
  kind: string;
  occurred_at: number;
  received_at: number;
}

function eventsStatement(db: MailDatabase, user: Principal, query: EventQuery, cursor: EventCursor | null, high: number) {
  const { filters, limit } = query;
  const terms = [
    "e.owner_iss=?1 AND e.owner_sub=?2 AND e.rowid<=?3",
    `EXISTS (SELECT 1 FROM messages m WHERE m.id=e.local_message_id
      AND m.owner_iss=e.owner_iss AND m.owner_sub=e.owner_sub AND m.direction='outbound'
      AND ${messageVisibility("m")} AND ${messageFilter(user, "m")})`,
  ];
  const values: Array<string | number> = [user.iss, user.sub, high];
  const bind = (value: string | number) => `?${values.push(value)}`;
  if (filters.kind !== null) terms.push(`e.kind=${bind(filters.kind)}`);
  if (filters.message_id !== null) terms.push(`e.local_message_id=${bind(filters.message_id)}`);
  if (filters.since !== null) terms.push(`e.received_at>=${bind(filters.since)}`);
  if (cursor) {
    const time = bind(cursor.received_at);
    terms.push(`(e.received_at<${time} OR (e.received_at=${time} AND e.event_id<${bind(cursor.event_id)}))`);
  }
  return db.prepare(`SELECT e.event_id,e.local_message_id,e.recipient,e.kind,e.occurred_at,e.received_at
    FROM provider_events e WHERE ${terms.join(" AND ")}
    ORDER BY e.received_at DESC,e.event_id DESC LIMIT ${bind(limit + 1)}`).bind(...values);
}

export async function events(
  request: Request,
  env: Env,
  user: Principal,
  messageId: string | null,
  requestId: string,
): Promise<Response> {
  const query = eventQuery(request, messageId);
  const db = env.MAIL_DB;
  if (query.filters.message_id !== null) await outboundOwned(db, user, query.filters.message_id);
  const scope = await eventScope(query.filters, user);
  const at = Date.now();
  const cursor = query.cursor === null ? null : decodeCursor(query.cursor, scope, at);
  const high = cursor?.high_water ?? (await db.prepare(`SELECT COALESCE(MAX(rowid),0) AS high_water
    FROM provider_events WHERE owner_iss=?1 AND owner_sub=?2`)
    .bind(user.iss, user.sub).first<{ high_water: number }>())?.high_water ?? 0;
  const { results } = await eventsStatement(db, user, query, cursor, high).all<EventRow>();
  const page = results.slice(0, query.limit);
  const last = results.length > query.limit ? page.at(-1) : undefined;
  // Match the released Rust cursor field order and preserve its original fences.
  const next: EventCursor | null = last ? {
    version: 1,
    scope,
    high_water: high,
    expires_at: cursor?.expires_at ?? at + cursorLifetimeMs,
    received_at: last.received_at,
    event_id: last.event_id,
  } : null;
  return Response.json({
    events: page.map((row) => ({
      event_id: row.event_id, message_id: row.local_message_id, recipient: row.recipient,
      kind: row.kind, occurred_at: iso(row.occurred_at * 1000), received_at: iso(row.received_at * 1000),
    })),
    next_cursor: next ? base64Url(utf8.encode(JSON.stringify(next))) : null,
    retention_days: retentionDays,
    request_id: requestId,
  });
}

interface GateRow {
  global_state: string | null;
  account_allowed: number;
  gates_verified: number;
  canary_active: number;
  canary_unused: number;
}

export interface SendingPolicy {
  global_state: string | null;
  account_allowed: boolean;
  public_allowed: boolean;
  canary_active: boolean;
  canary_unused: boolean;
}

export async function directRoleContactReady(db: MailDatabase): Promise<boolean> {
  try {
    return await db.prepare("SELECT contract_id FROM direct_role_contact_ready LIMIT 1").first() !== null;
  } catch {
    return false;
  }
}

export async function sendingPolicy(db: MailDatabase, user: Principal): Promise<SendingPolicy> {
  const row = await db.prepare(`SELECT
    (SELECT state FROM send_policy WHERE scope='global' AND owner_iss='*' AND owner_sub='*') AS global_state,
    NOT EXISTS(SELECT 1 FROM send_policy WHERE scope='account' AND owner_iss=?1 AND owner_sub=?2 AND state!='allowed') AS account_allowed,
    EXISTS(SELECT 1 FROM send_release_gates WHERE id=1 AND feedback_verified=1 AND abuse_contact_verified=1
      AND delivery_canary_verified=1 AND preview_reviewed=1) AS gates_verified,
    EXISTS(SELECT 1 FROM send_release_gates WHERE id=1 AND canary_owner_iss=?1 AND canary_owner_sub=?2
      AND canary_expires_at>unixepoch() AND canary_recipient_sha256 IS NOT NULL) AS canary_active,
    EXISTS(SELECT 1 FROM send_release_gates WHERE id=1 AND canary_owner_iss=?1 AND canary_owner_sub=?2
      AND canary_expires_at>unixepoch() AND canary_recipient_sha256 IS NOT NULL AND canary_used_by IS NULL) AS canary_unused`)
    .bind(user.iss, user.sub).first<GateRow>();
  if (!row) throw AppError.bad("invalid_policy_state");
  const accountAllowed = row.account_allowed !== 0;
  const canaryPermitted = accountAllowed && row.global_state === "held";
  return {
    global_state: row.global_state,
    account_allowed: accountAllowed,
    public_allowed: accountAllowed && row.global_state === "allowed" &&
      row.gates_verified !== 0 && await directRoleContactReady(db),
    canary_active: canaryPermitted && row.canary_active !== 0,
    canary_unused: canaryPermitted && row.canary_unused !== 0,
  };
}

export async function sendingStatus(env: Env, user: Principal, requestId: string): Promise<Response> {
  const db = env.MAIL_DB;
  const policy = await sendingPolicy(db, user);
  const account = await resourceStatus(db, user);
  const at = Date.now();
  const minute = 60_000;
  const day = 86_400_000;
  const { results } = await db.prepare(`SELECT kind,used FROM daily_usage
    WHERE (kind='send_minute' AND owner_iss=?1 AND owner_sub=?2 AND day=?3)
       OR (kind='send_global' AND owner_iss='_global' AND owner_sub='_global' AND day=?4)`)
    .bind(user.iss, user.sub, Math.floor(at / minute), Math.floor(at / day)).all<{ kind: string; used: number }>();
  const quota = (kind: string, limit: number, window: number, scope: string, units: string) => {
    const used = results.find((row) => row.kind === kind)?.used ?? 0;
    return { kind, scope, units, used, limit, remaining: Math.max(0, limit - used),
      reset_at: iso((Math.floor(at / window) + 1) * window) };
  };
  return Response.json({
    policy: { state: policy.public_allowed ? "allowed" : "held", code: policy.public_allowed ? null : "send_held" },
    canary: { active: policy.canary_active, new_intent_available: policy.canary_unused, scope: "single_recipient_single_intent" },
    billing: accountSendingAllowance(account),
    quotas: [
      quota("send_minute", SENDS_PER_MINUTE, minute, "account", "submissions"),
      quota("send_global", GLOBAL_OUTBOUND_RECIPIENTS_PER_DAY, day, "service", "recipients"),
    ],
    limits: { recipients_per_message: 50, attachments_per_message: 32 },
    interpretation: "advisory_not_reservation_or_recipient_authorization",
    links: { events: "/v1/events", send_receipt: "/v1/sends/{idempotency_key}", billing: "/v1/billing" },
    request_id: requestId,
  });
}
