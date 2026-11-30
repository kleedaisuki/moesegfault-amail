import { WorkerEntrypoint } from "cloudflare:workers";
import { asciiLower, requiredString } from "./email-envelope";
import { decodeRoleTraceRecord } from "./trace-record";
import type { RoleKind, RolePhase, RoleRoot, RoleTraceRecord } from "./trace-record";

interface Env {
  ROLE_REALM: string;
  ROLE_MONITOR: D1Database;
  ROLE_FORWARD_DESTINATION: string;
  ROLE_ALERT: SendEmail;
  ROLE_TRACE_EVENTS?: Queue<RoleTraceRecord>;
  ROLE_TEST_FAULT?: string;
  CF_ACCOUNT_ID: string;
  CF_ZONE_ID: string;
  CF_EMAIL_ROUTING_TOKEN: string;
}

interface Role {
  address: string;
  label: RoleKind;
}

const realms = {
  production: [
    { address: "abuse@moesegfault.dev", label: "apex_abuse" },
    { address: "postmaster@moesegfault.dev", label: "apex_postmaster" },
    { address: "abuse@mail.moesegfault.dev", label: "mail_abuse" },
    { address: "postmaster@mail.moesegfault.dev", label: "mail_postmaster" },
  ],
  staging: [{ address: "amail-role-e2e@moesegfault.dev", label: "staging_probe" }],
} satisfies Record<string, Role[]>;
const cfApi = "https://api.cloudflare.com/client/v4";
const leaseMs = 30 * 60 * 1000;
const maxUnalertedMs = 15 * 60 * 1000;
const retentionMs = 90 * 24 * 60 * 60 * 1000;
const officialFrom = "mail@moesegfault.dev";

function realm(env: Env): keyof typeof realms | undefined {
  const configured = requiredString(env.ROLE_REALM);
  if (configured === "production" || configured === "staging") return configured;
}

function destination(env: Env): string {
  const value = requiredString(env.ROLE_FORWARD_DESTINATION);
  if (value.length > 254 || /[^!-~]|[<>]/.test(value)) throw new Error("role destination invalid");
  const [local, domain, ...tail] = value.split("@");
  if (!local || tail.length || !domain?.includes(".") || domain.startsWith(".") || domain.endsWith(".")) {
    throw new Error("role destination invalid");
  }
  return value;
}

function stagingFault(env: Env, at: string): void {
  if (realm(env) === "staging" && env.ROLE_TEST_FAULT === at) throw new Error("staging role fault injected");
}

const span = () => crypto.randomUUID().replace(/-/g, "").slice(16);
const countBucket = (count: number) =>
  count === 0 ? 0 : 2 ** Math.ceil(Math.log2(Math.min(2 ** 32, count)));
const maxEvents = 8;

class Diagnostics {
  private readonly trace = crypto.randomUUID().replace(/-/g, "");
  private readonly root = span();
  private readonly events: RoleTraceRecord[] = [];

  phase(code: RolePhase, count?: number): void {
    if (this.events.length >= maxEvents - 1) return;
    let child = span();
    while (child === this.root) child = span();
    this.record(code, child, this.root, undefined, count);
  }

  finish(code: RoleRoot, role?: RoleKind, count?: number): RoleTraceRecord[] {
    this.record(code, this.root, undefined, role, count);
    return this.events;
  }

  private record(code: RolePhase | RoleRoot, spanId: string, parent?: string, role?: RoleKind, count?: number): void {
    const event: RoleTraceRecord = {
      schema_version: 1,
      service: "role_monitor",
      event_id: crypto.randomUUID(),
      trace_id: this.trace,
      span_id: spanId,
      ...(parent === undefined ? {} : { parent_span_id: parent }),
      code,
      ...(role === undefined ? {} : { role }),
      ...(count === undefined ? {} : { count_bucket: countBucket(count) }),
    };
    if (decodeRoleTraceRecord(event)) this.events.push(event);
  }
}

async function flushDiagnostics(queue: Queue<RoleTraceRecord> | undefined, records: RoleTraceRecord[]): Promise<void> {
  if (!queue || !records.length) return;
  try {
    await queue.sendBatch(records.map((body) => ({ body, contentType: "json" })));
  } catch {
    // Original Email/Cron invocation context is never used as a logging fallback.
  }
}

async function handleEmail(message: ForwardableEmailMessage, env: Env): Promise<RoleKind | undefined> {
  const selected = realm(env);
  const recipient = asciiLower(message.to);
  const role = selected ? (realms[selected] as readonly Role[]).find((item) => item.address === recipient) : undefined;
  if (!role) {
    message.setReject("Recipient unavailable");
    return;
  }
  const target = destination(env);
  const id = crypto.randomUUID();
  const receivedAt = Date.now();
  stagingFault(env, "before_insert");
  await env.ROLE_MONITOR.prepare("INSERT INTO role_arrivals(id,role,received_at) VALUES(?1,?2,?3)")
    .bind(id, role.label, receivedAt).run();

  // A failed forward or update leaves the arrival in the existing unknown state.
  stagingFault(env, "before_forward");
  await message.forward(target, new Headers({ "X-Amail-Role-Ref": id }));
  stagingFault(env, "after_forward");
  await env.ROLE_MONITOR.prepare("UPDATE role_arrivals SET forward_state='accepted',forward_updated_at=?2 WHERE id=?1 AND forward_state='unknown'")
    .bind(id, Date.now()).run();
  return role.label;
}

interface AlertGroup { role: string; forward_state: string; count: number; oldest: number }
interface ArrivalRef { id: string; role: string }
const simpleUuid = /^[0-9a-fA-F]{32}$/;
const hyphenatedUuid = /^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$/;

function validUuid(value: string): boolean {
  if (value.length === 45 && value.startsWith("urn:uuid:")) return hyphenatedUuid.test(value.slice(9));
  if (value.length === 38 && value.startsWith("{") && value.endsWith("}")) return hyphenatedUuid.test(value.slice(1, -1));
  return value.length === 32 && simpleUuid.test(value) || value.length === 36 && hyphenatedUuid.test(value);
}

function alertBody(groups: AlertGroup[], refs: ArrivalRef[], expected: readonly Role[], currentMs: number): string {
  let body = "Reserved-role mail arrived. Inspect the original in Inbox and Junk. Do not reply directly from this private mailbox; respond separately as mail@moesegfault.dev after review.\n\n";
  const known = (label: string) => expected.some((role) => role.label === label);
  for (const group of groups) {
    if (!known(group.role) || (group.forward_state !== "unknown" && group.forward_state !== "accepted")
        || !Number.isSafeInteger(group.count) || group.count < 1 || !Number.isSafeInteger(group.oldest)) {
      throw new Error("role alert group invalid");
    }
    const age = Math.trunc(Math.max(0, currentMs - group.oldest) / 60_000);
    body += `${group.role}: ${group.count} arrival(s), forward ${group.forward_state}, oldest age ${age} min\n`;
  }
  if (refs.length) body += "\nFirst opaque references (search X-Amail-Role-Ref in the original):\n";
  for (const ref of refs) {
    if (!known(ref.role) || typeof ref.id !== "string" || !validUuid(ref.id)) {
      throw new Error("role alert reference invalid");
    }
    body += `${ref.role} ${ref.id}\n`;
  }
  if (body.length > 4096) throw new Error("role alert too large");
  return body;
}

const unalerted = "alerted_at IS NULL AND received_at<?1";

async function flushAlerts(env: Env, expected: readonly Role[], target: string, diagnostics: Diagnostics): Promise<void> {
  const db = env.ROLE_MONITOR;
  const cutoff = Date.now() - 1000;
  // Old arrivals committed after the snapshot must not be marked by this digest.
  const snapshot = await db.prepare(`SELECT MAX(arrival_seq) AS max_seq FROM role_arrivals WHERE ${unalerted}`)
    .bind(cutoff).first<{ max_seq: number | null }>();
  if (!snapshot) throw new Error("role alert snapshot unavailable");
  const seq = snapshot.max_seq ?? 0;
  const groups = await db.prepare(`SELECT role,forward_state,COUNT(*) AS count,MIN(received_at) AS oldest
    FROM role_arrivals WHERE ${unalerted} AND arrival_seq<=?2 GROUP BY role,forward_state`)
    .bind(cutoff, seq).all<AlertGroup>();
  if (!groups.results.length) return;
  const refs = await db.prepare(`SELECT id,role FROM role_arrivals WHERE ${unalerted}
    AND arrival_seq<=?2 ORDER BY received_at,id LIMIT 16`).bind(cutoff, seq).all<ArrivalRef>();
  const body = alertBody(groups.results, refs.results, expected, Date.now());
  stagingFault(env, "before_alert");
  await env.ROLE_ALERT.send({ from: officialFrom, to: [target], subject: "amail reserved-role mail notice", text: body });
  stagingFault(env, "after_alert");
  await db.prepare("UPDATE role_arrivals SET alerted_at=?1 WHERE alerted_at IS NULL AND received_at<?2 AND arrival_seq<=?3")
    .bind(Date.now(), cutoff, seq).run();
  diagnostics.phase("digest_accepted", groups.results.length);
}

async function checkAndRenew(db: D1Database): Promise<number> {
  const state = await db.prepare("SELECT COUNT(*) AS unknown, MIN(received_at) AS oldest FROM role_arrivals WHERE forward_state='unknown'")
    .first<{ unknown: number; oldest: number | null }>();
  if (!state) throw new Error("role state unavailable");
  const pending = await db.prepare("SELECT COUNT(*) AS pending, MIN(received_at) AS oldest FROM role_arrivals WHERE alerted_at IS NULL")
    .first<{ pending: number; oldest: number | null }>();
  if (!pending) throw new Error("role outbox unavailable");
  if (state.unknown !== 0 || pending.oldest !== null && pending.oldest < Date.now() - maxUnalertedMs) {
    throw new Error("role delivery or alert unresolved");
  }
  await db.prepare("DELETE FROM role_arrivals WHERE forward_state='accepted' AND alerted_at IS NOT NULL AND received_at<?1")
    .bind(Date.now() - retentionMs).run();
  const checked = Date.now();
  await db.prepare("UPDATE role_monitor_health SET lease_until=?1,checked_at=?2 WHERE singleton=1")
    .bind(checked + leaseMs, checked).run();
  const lease = await db.prepare("SELECT lease_until FROM role_monitor_health WHERE singleton=1").first<number>("lease_until");
  if (lease !== checked + leaseMs) throw new Error("role lease not renewed");
  return pending.pending;
}

type Data = Record<string, unknown>;
interface Matcher { type: string; field: string; value: string }
interface Action { type: string; value: string[] }
interface Rule { enabled: boolean; source: string; matchers: Matcher[]; actions: Action[] }

function object(value: unknown): Data {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("invalid provider object");
  return value as Data;
}

function stringProperty(data: Data, name: string): string {
  const value = data[name];
  if (typeof value !== "string") throw new Error("invalid provider string");
  return value;
}

function arrayProperty(data: Data, name: string): unknown[] {
  const value = data[name];
  if (!Array.isArray(value)) throw new Error("invalid provider array");
  return value;
}

function parseRule(value: unknown): Rule {
  const raw = object(value);
  if (typeof raw.enabled !== "boolean") throw new Error("invalid provider rule");
  return {
    enabled: raw.enabled,
    source: stringProperty(raw, "source"),
    matchers: arrayProperty(raw, "matchers").map((value) => {
      const matcher = object(value);
      return { type: stringProperty(matcher, "type"), field: stringProperty(matcher, "field"), value: stringProperty(matcher, "value") };
    }),
    actions: arrayProperty(raw, "actions").map((value) => {
      const action = object(value);
      const values = arrayProperty(action, "value");
      if (!values.every((entry) => typeof entry === "string")) throw new Error("invalid provider action");
      return { type: stringProperty(action, "type"), value: values };
    }),
  };
}

function parseAddress(value: unknown): { email: string; verified: string | null } {
  const raw = object(value);
  return {
    email: stringProperty(raw, "email"),
    verified: raw.verified == null ? null : stringProperty(raw, "verified"),
  };
}

function exactRule(rule: Rule, address: string, worker: string): boolean {
  const [matcher, ...matchers] = rule.matchers;
  const [action, ...actions] = rule.actions;
  return rule.enabled && rule.source === "api" && !matchers.length && !actions.length
    && matcher?.type === "literal" && matcher.field === "to" && matcher.value === address
    && action?.type === "worker" && action.value.length === 1 && action.value[0] === worker;
}

function validatePage(data: Data, page: number, count: number, prior?: number): { total: number; pages: number } {
  const info = object(data.result_info);
  const total = info.total_count;
  if (typeof total !== "number" || !Number.isSafeInteger(total) || total < 0) throw new Error("role pagination invalid");
  const pages = Math.max(1, Math.ceil(total / 50));
  if (data.success !== true || info.page !== page || info.per_page !== 50 || info.count !== count
      || (info.total_pages != null && info.total_pages !== pages && !(total === 0 && info.total_pages === 0))
      || pages > 100 || page > pages || prior !== undefined && prior !== total
      || count !== Math.min(50, Math.max(0, total - (page - 1) * 50))) {
    throw new Error("role pagination drift");
  }
  return { total, pages };
}

async function audit<T>(
  url: string,
  env: Env,
  parse: (row: unknown) => T,
  inspect: (row: T) => void,
): Promise<void> {
  const token = requiredString(env.CF_EMAIL_ROUTING_TOKEN);
  let prior: number | undefined;
  for (let page = 1; page <= 100; page++) {
    const response = await fetch(`${url}?per_page=50&page=${page}`, {
      method: "GET", headers: { Authorization: `Bearer ${token}` },
    });
    if (response.status !== 200) throw new Error("role inventory unavailable");
    const data = object(await response.json());
    const results = arrayProperty(data, "result").map(parse);
    const { total, pages } = validatePage(data, page, results.length, prior);
    prior = total;
    results.forEach(inspect);
    if (page === pages) return;
  }
}

function accountId(value: unknown): string {
  const id = requiredString(value);
  if (id.length !== 32 || !/^[a-fA-F0-9]{32}$/.test(id)) throw new Error("role provider id invalid");
  return id;
}

async function auditDestination(env: Env, target: string): Promise<void> {
  const account = accountId(env.CF_ACCOUNT_ID);
  let found = 0;
  await audit(`${cfApi}/accounts/${account}/email/routing/addresses`, env, parseAddress, ({ email, verified }) => {
    if (asciiLower(email) === asciiLower(target)) {
      found++;
      if (!verified) throw new Error("role destination unverified");
    }
  });
  if (found !== 1) throw new Error("role destination missing or duplicate");
}

async function auditRules(env: Env, selected: keyof typeof realms, expected: readonly Role[]): Promise<void> {
  const zone = accountId(env.CF_ZONE_ID);
  const workerName = selected === "production" ? "amail-role-monitor" : "amail-role-monitor-staging";
  const found = new Map(expected.map((role) => [role, 0]));
  await audit(`${cfApi}/zones/${zone}/email/routing/rules`, env, parseRule, (rule) => {
    for (const role of expected) {
      if (!rule.matchers.some((entry) => entry.type === "literal" && entry.field === "to"
          && asciiLower(entry.value) === role.address)) continue;
      found.set(role, found.get(role)! + 1);
      if (!exactRule(rule, role.address, workerName)) throw new Error("role rule conflict");
    }
  });
  if ([...found.values()].some((count) => count !== 1)) throw new Error("role rule missing or duplicate");
}

async function phase<T>(diagnostics: Diagnostics, code: RolePhase, operation: Promise<T>): Promise<T> {
  try {
    return await operation;
  } catch (error) {
    diagnostics.phase(code);
    throw error;
  }
}

async function monitor(env: Env, diagnostics: Diagnostics): Promise<number> {
  const selected = realm(env);
  if (!selected) throw new Error("role realm invalid");
  const expected = realms[selected];
  const target = destination(env);
  await phase(diagnostics, "digest_failed", flushAlerts(env, expected, target, diagnostics));
  await phase(diagnostics, "destination_failed", auditDestination(env, target));
  await phase(diagnostics, "routes_failed", auditRules(env, selected, expected));
  return phase(diagnostics, "lease_failed", checkAndRenew(env.ROLE_MONITOR));
}

export default class RoleMonitor extends WorkerEntrypoint<Env> {
  async email(message: ForwardableEmailMessage): Promise<void> {
    const { env, ctx } = this;
    const diagnostics = new Diagnostics();
    try {
      const role = await handleEmail(message, env);
      ctx.waitUntil(flushDiagnostics(env.ROLE_TRACE_EVENTS, diagnostics.finish(role ? "email_accepted" : "email_rejected", role)));
    } catch {
      ctx.waitUntil(flushDiagnostics(env.ROLE_TRACE_EVENTS, diagnostics.finish("email_failed")));
      throw new Error("role mail handling unavailable");
    }
  }

  async scheduled(): Promise<void> {
    const env = this.env;
    const diagnostics = new Diagnostics();
    try {
      const pending = await monitor(env, diagnostics);
      await flushDiagnostics(env.ROLE_TRACE_EVENTS, diagnostics.finish("monitor_healthy", undefined, Math.max(0, pending)));
    } catch {
      await flushDiagnostics(env.ROLE_TRACE_EVENTS, diagnostics.finish("monitor_failed"));
      throw new Error("role monitor health check failed");
    }
  }
}
