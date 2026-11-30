import type { Env, MailDatabase } from "./common";
import { RESERVED_LOCAL_PARTS, validRoutingAddress } from "./address-format";

const MAX_BODY_BYTES = 256 * 1024;
const PAGE_SIZE = 50;
const MAX_PAGES = 10;
const ROUTING_ROOT = "https://api.cloudflare.com/client/v4/zones";
type Json = Record<string, unknown>;
type DiagnosticKind = "request" | "http" | "provider" | "decode" | "state";

function object(value: unknown): Json | null {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as Json : null;
}

export class RoutingFailure extends Error {
  constructor(readonly kind: DiagnosticKind, readonly status?: number, readonly providerCode?: number,
    readonly capacity = false, readonly boundary = "routing_list_failed") {
    super(boundary);
  }

  get deferred(): boolean { return this.boundary === "maintenance_deferred"; }
  get timeout(): boolean { return this.boundary === "routing_exchange_timeout"; }
}

export class RoutingBudget {
  private remaining = 20;
  constructor(readonly deadline?: number) {}
  get submitted(): number { return 20 - this.remaining; }
  canInventory(): boolean { return this.remaining >= MAX_PAGES; }
  canDelete(): boolean { return this.remaining >= 2; }
  take(): void {
    if (this.remaining === 0) throw new RoutingFailure("state", undefined, undefined, false, "routing_budget_exhausted");
    this.remaining--;
  }
}

interface ProviderRule {
  id: string;
  source?: string | null;
  enabled?: boolean | null;
  name?: string | null;
  actions: { type: string; value?: string[] | null }[];
  matchers: { type: string; field?: string | null; value?: string | null }[];
}

function validId(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.length <= 128 && !/[^a-zA-Z0-9_-]/.test(value);
}

function optionalString(value: unknown): boolean {
  return value == null || typeof value === "string";
}

function parseRule(value: unknown): ProviderRule | null {
  const rule = object(value);
  if (!rule || !validId(rule.id) || !optionalString(rule.source) || !optionalString(rule.name) ||
      (rule.enabled != null && typeof rule.enabled !== "boolean") ||
      !Array.isArray(rule.actions) || !Array.isArray(rule.matchers)) return null;
  if (!rule.actions.every((item: unknown) => {
    const action = object(item);
    return action && typeof action.type === "string" && (action.value == null ||
      (Array.isArray(action.value) && action.value.every((target: unknown) => typeof target === "string")));
  })) return null;
  if (!rule.matchers.every((item: unknown) => {
    const matcher = object(item);
    return matcher && typeof matcher.type === "string" && optionalString(matcher.field) && optionalString(matcher.value);
  })) return null;
  return rule as unknown as ProviderRule;
}

function owns(rule: ProviderRule, address: string, ingress: string): boolean {
  const [matcher] = rule.matchers;
  const [action] = rule.actions;
  return rule.source === "api" && rule.name === `amail ${address}` &&
    rule.matchers.length === 1 && matcher?.type === "literal" && matcher.field === "to" &&
    matcher.value === address && rule.actions.length === 1 && action?.type === "worker" &&
    action.value?.length === 1 && action.value[0] === ingress;
}

export class CompleteRuleInventory {
  constructor(private readonly rules: ProviderRule[]) {}

  forAddress(address: string, ingress: string, saved: string | null = null): ProviderRule[] {
    return this.rules.filter((rule) => {
      if (rule.id !== saved && rule.name !== `amail ${address}` &&
          !rule.matchers.some((matcher) => matcher.field === "to" && matcher.value === address)) return false;
      if (!owns(rule, address, ingress)) {
        throw new RoutingFailure("decode", 200, undefined, false, "routing_scope_conflict");
      }
      return true;
    });
  }

  retiredCandidates(domain: string): string[] {
    const suffix = `@${domain}`;
    const candidates = new Set<string>();
    for (const { name } of this.rules) {
      if (!name?.startsWith("amail ")) continue;
      const address = name.slice("amail ".length);
      if (address.endsWith(suffix) && validRoutingAddress(address) &&
          !RESERVED_LOCAL_PARTS.has(address.slice(0, -suffix.length))) candidates.add(address);
    }
    return [...candidates].sort();
  }
}

export function ingressWorker(env: Env): string {
  if (typeof env.EMAIL_INGRESS_WORKER_NAME !== "string") throw new RoutingFailure("request");
  return env.EMAIL_INGRESS_WORKER_NAME;
}

function ruleUrl(env: Env): string {
  if (typeof env.CF_ZONE_ID !== "string") throw new RoutingFailure("request");
  return `${ROUTING_ROOT}/${env.CF_ZONE_ID}/email/routing/rules`;
}

function ruleHeaders(env: Env): HeadersInit {
  if (typeof env.CF_EMAIL_ROUTING_TOKEN !== "string") throw new RoutingFailure("request");
  return { Authorization: `Bearer ${env.CF_EMAIL_ROUTING_TOKEN}`, "Content-Type": "application/json" };
}

async function boundedText(response: Response): Promise<string> {
  if (!response.body) return "";
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });
  const chunks: string[] = [];
  let bytes = 0;
  try {
    while (true) {
      const item = await reader.read();
      if (item.done) break;
      bytes += item.value.byteLength;
      if (bytes > MAX_BODY_BYTES) throw new Error("routing_body_limit");
      chunks.push(decoder.decode(item.value, { stream: true }));
    }
    return chunks.join("") + decoder.decode();
  } catch (error) {
    void reader.cancel().catch(() => {});
    throw error;
  } finally {
    reader.releaseLock();
  }
}

function parseJson(text: string | undefined): Json | null {
  if (text === undefined) return null;
  try { return object(JSON.parse(text)); } catch { return null; }
}

async function exchange(env: Env, url: string, method: "GET" | "DELETE", budget: RoutingBudget, deadline = budget.deadline): Promise<{ status: number; text?: string }> {
  const headers = ruleHeaders(env);
  const controller = new AbortController();
  const duration = deadline === undefined ? undefined : Math.min(10_000, deadline - Date.now());
  if (duration !== undefined && duration <= 0) {
    throw new RoutingFailure("state", undefined, undefined, false, "maintenance_deferred");
  }
  const request = new Request(url, { method, headers, redirect: "manual", signal: controller.signal });
  budget.take();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const operation = async () => {
    const response = await fetch(request);
    if (response.status !== 200) {
      void response.body?.cancel().catch(() => {});
      return { status: response.status };
    }
    try {
      return { status: response.status, text: await boundedText(response) };
    } catch {
      return { status: response.status };
    }
  };
  try {
    if (duration === undefined) return await operation();
    return await Promise.race([
      operation(),
      new Promise<never>((_, reject) => {
        timer = setTimeout(() => {
          reject(new RoutingFailure("request", undefined, undefined, false, "routing_exchange_timeout"));
          controller.abort();
        }, duration);
      }),
    ]);
  } catch (error) {
    controller.abort();
    if (error instanceof RoutingFailure) throw error;
    throw new RoutingFailure("request");
  } finally {
    if (timer !== undefined) clearTimeout(timer);
  }
}

function countField(value: unknown): value is number | null | undefined {
  return value == null || (typeof value === "number" && Number.isSafeInteger(value) && value >= 0);
}

export async function ruleInventory(env: Env, budget: RoutingBudget): Promise<CompleteRuleInventory> {
  const root = ruleUrl(env);
  const ids = new Set<string>();
  const rules: ProviderRule[] = [];
  let pages: number | undefined;
  let expectedCount: number | undefined;
  const deadline = budget.deadline === undefined ? undefined : Math.min(budget.deadline, Date.now() + 30_000);
  for (let page = 1; page <= MAX_PAGES; page++) {
    const { status, text } = await exchange(env, `${root}?per_page=${PAGE_SIZE}&page=${page}`, "GET", budget, deadline);
    if (status !== 200) throw new RoutingFailure("http", status);
    const data = parseJson(text);
    if (!data || typeof data.success !== "boolean") throw new RoutingFailure("decode", status);
    if (!data.success) throw new RoutingFailure("provider", status);
    if (!Array.isArray(data.result) || data.result.length > PAGE_SIZE) throw new RoutingFailure("decode", status);
    const count = data.result.length;
    const info = data.result_info == null ? {} : object(data.result_info);
    if (!info) throw new RoutingFailure("decode", status);
    const { total_pages, total_count } = info;
    if (!countField(info.page) || !countField(info.per_page) || !countField(info.count) ||
        !countField(total_pages) || !countField(total_count) ||
        (info.page != null && info.page !== page) ||
        (info.per_page != null && info.per_page !== PAGE_SIZE) ||
        (info.count != null && info.count !== count) ||
        (total_count != null && total_count > PAGE_SIZE * MAX_PAGES)) throw new RoutingFailure("decode", status);

    const empty = total_pages === 0 && page === 1 && count === 0;
    if (total_pages != null) {
      if (total_pages > MAX_PAGES || (total_pages < page && !empty) ||
          (pages !== undefined && total_pages !== pages)) throw new RoutingFailure("decode", status);
      pages = total_pages;
    }
    if (total_count != null) {
      if (expectedCount !== undefined && total_count !== expectedCount) throw new RoutingFailure("decode", status);
      expectedCount = total_count;
    }
    const terminal = pages === undefined ? count < PAGE_SIZE : page === pages || empty;
    if (!terminal && count !== PAGE_SIZE) throw new RoutingFailure("decode", status);
    for (const value of data.result) {
      const rule = parseRule(value);
      if (!rule || ids.has(rule.id)) throw new RoutingFailure("decode", status);
      ids.add(rule.id);
      rules.push(rule);
    }
    if (terminal) {
      if (expectedCount !== undefined && expectedCount !== rules.length) throw new RoutingFailure("decode", status);
      return new CompleteRuleInventory(rules);
    }
  }
  throw new RoutingFailure("decode", 200);
}

export async function rulesForAddress(env: Env, address: string): Promise<ProviderRule[]> {
  const ingress = ingressWorker(env);
  return (await ruleInventory(env, new RoutingBudget())).forAddress(address, ingress);
}

export async function createRule(env: Env, address: string): Promise<string> {
  const url = ruleUrl(env);
  const worker = ingressWorker(env);
  let response;
  try {
    response = await fetch(url, {
      method: "POST", headers: ruleHeaders(env), redirect: "manual",
      body: JSON.stringify({
        name: `amail ${address}`, enabled: true, source: "api",
        actions: [{ type: "worker", value: [worker] }],
        matchers: [{ type: "literal", field: "to", value: address }],
      }),
    });
  } catch {
    throw new RoutingFailure("request");
  }
  const status = response.status;
  let text;
  try { text = await boundedText(response); } catch { throw new RoutingFailure("decode", status); }
  const provider = parseJson(text);
  if (status === 200 || status === 201) {
    if (!provider || typeof provider.success !== "boolean") throw new RoutingFailure("decode", status);
    const result = object(provider.result);
    if ((provider.result != null && (!result || typeof result.id !== "string" ||
        (result.enabled != null && typeof result.enabled !== "boolean"))) ||
        (provider.success && (!result || !validId(result.id) || result.enabled !== true))) {
      throw new RoutingFailure("decode", status);
    }
    if (provider.success && result) return result.id as string;
  }
  let code: number | undefined;
  if (Array.isArray(provider?.errors)) {
    for (const entry of provider.errors as unknown[]) {
      const item = object(entry);
      const number = item?.code;
      if (!item || (number != null && (!countField(number) || number > 0xffffffff))) {
        code = undefined;
        break;
      }
      if (typeof number === "number" && number >= 1000) code ??= number;
    }
  }
  throw new RoutingFailure("provider", status, code,
    status !== 200 && status !== 201 && /limit|maximum|quota/i.test(text));
}

export async function deleteOwnedRule(env: Env, address: string, ingress: string, id: string,
  budget: RoutingBudget, db: MailDatabase): Promise<void> {
  if (!validId(id) || !budget.canDelete()) {
    throw new RoutingFailure("state", undefined, undefined, false, "routing_delete_unverified");
  }
  const url = `${ruleUrl(env)}/${id}`;
  const current = await exchange(env, url, "GET", budget);
  if (current.status === 404) return;
  if (current.status !== 200) throw new RoutingFailure("http", current.status, undefined, false, "routing_read_failed");
  const envelope = parseJson(current.text);
  const rule = parseRule(envelope?.result);
  if (!envelope || typeof envelope.success !== "boolean" || (envelope.result != null && !rule)) {
    throw new RoutingFailure("decode", current.status, undefined, false, "routing_read_failed");
  }
  if (!envelope.success || !rule || rule.id !== id || !owns(rule, address, ingress)) {
    throw new RoutingFailure("decode", current.status, undefined, false, "routing_scope_conflict");
  }
  // Read current desired state after exact provider revalidation, before any destructive request.
  const state = await db.prepare("SELECT state,cf_rule_id FROM addresses WHERE address=?1").bind(address)
    .first<{ state: string; cf_rule_id: string | null }>();
  if (!state) throw new RoutingFailure("state", undefined, undefined, false, "routing_state_unknown");
  if (state.state !== "deleting" && state.state !== "retired" &&
      !(state.state === "active" && state.cf_rule_id !== null && state.cf_rule_id !== rule.id)) {
    throw new RoutingFailure("state", undefined, undefined, false, "routing_state_changed");
  }
  const result = await exchange(env, url, "DELETE", budget);
  if (result.status === 204 || result.status === 404 ||
      (result.status === 200 && parseJson(result.text)?.success === true)) return;
  throw new RoutingFailure("http", result.status, undefined, false, "routing_delete_failed");
}
