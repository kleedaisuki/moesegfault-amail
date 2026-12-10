import { AppError, type Env, type MailDatabase, type Principal } from "./common";
import { ownerSession } from "./profiles";
import { temporaryMessageFilter } from "./tmpaddr";
import { stringifySearch, utf8Length, utf8Prefix, VECTOR_DIMENSIONS } from "./vector";

const MODEL = "voyageai/voyage-4";
const POLICY_ID = "voyage4_no_training_retention_v1";
const INPUT_BYTES = 12_000;
const RESPONSE_BYTES = 64 * 1024;
const MINUTE = 60_000;
const LEASE_MS = 20 * MINUTE;

export async function requireEnabled(database: MailDatabase, user: Principal): Promise<number> {
  const row = await database.prepare(
    "SELECT generation FROM semantic_preferences WHERE owner_iss=?1 AND owner_sub=?2 AND enabled=1",
  ).bind(user.iss, user.sub).first<{ generation: number }>();
  if (!row) throw AppError.conflict("semantic_disabled");
  return row.generation;
}

export function isSemanticRoute(method: string, path: string): boolean {
  return path === "/v1/semantic" && (method === "GET" || method === "POST");
}

const UPDATE = `INSERT INTO semantic_preferences(owner_iss,owner_sub,enabled,generation)
 SELECT ?1,?2,?3,?3 WHERE EXISTS(SELECT 1 FROM mail_profiles p
     WHERE p.id=?5 AND p.owner_iss=?1 AND p.owner_sub=?2 AND (p.is_user=1 OR p.kind='lease')
     AND p.session_token=?6 AND p.session_expires_at>?7)
 AND (EXISTS(SELECT 1 FROM semantic_preferences s WHERE s.owner_iss=?1 AND s.owner_sub=?2
     AND (s.generation=?4 OR s.enabled=?3))
     OR (?4=0 AND NOT EXISTS(SELECT 1 FROM semantic_preferences s
         WHERE s.owner_iss=?1 AND s.owner_sub=?2)))
 ON CONFLICT(owner_iss,owner_sub) DO UPDATE SET enabled=excluded.enabled,
     generation=semantic_preferences.generation+(semantic_preferences.enabled!=excluded.enabled)
 RETURNING enabled,generation`;

async function update(request: Request, database: MailDatabase, user: Principal): Promise<void> {
  const profile = user.profile;
  if (!profile || !ownerSession(user)) throw new AppError(403, "user_profile_required");
  let input: Record<string, unknown>;
  try {
    const body: unknown = await request.json();
    if (body === null || typeof body !== "object" || Array.isArray(body)) throw new Error("invalid");
    input = body as Record<string, unknown>;
  } catch {
    throw AppError.bad("invalid_semantic_preference");
  }
  const { enabled, expected_generation: generation, policy_id: policy } = input;
  if (typeof enabled !== "boolean"
    || typeof generation !== "number" || !Number.isSafeInteger(generation) || typeof policy !== "string") {
    throw AppError.bad("invalid_semantic_preference");
  }
  if (policy !== POLICY_ID) throw AppError.conflict("semantic_policy_changed");
  if (generation < 0) throw AppError.bad("invalid_semantic_preference");
  const changed = await database.prepare(UPDATE)
    .bind(user.iss, user.sub, Number(enabled), generation, profile.profile_id, profile.session_token, Date.now()).first();
  if (!changed) throw AppError.conflict("semantic_state_changed");
}

export async function dispatchSemantic(request: Request, database: MailDatabase, user: Principal): Promise<Response> {
  if (request.method === "POST") await update(request, database, user);
  const filter = temporaryMessageFilter("m");
  const row = await database.prepare(`SELECT COALESCE(p.enabled,0) AS enabled,COALESCE(p.generation,0) AS generation,
   (SELECT COUNT(*) FROM embedding_work w JOIN messages m ON m.id=w.message_id
    WHERE w.owner_iss=?1 AND w.owner_sub=?2 AND m.deleted_at IS NULL
    AND NOT EXISTS(SELECT 1 FROM semantic_compatible_embeddings c WHERE c.message_id=m.id)
    AND ${filter}) AS pending_messages,
   (SELECT COUNT(*) FROM messages m JOIN semantic_compatible_embeddings c ON c.message_id=m.id
    WHERE m.owner_iss=?1 AND m.owner_sub=?2 AND m.deleted_at IS NULL
    AND ${filter}) AS indexed_messages
   FROM (SELECT 1) seed LEFT JOIN semantic_preferences p ON p.owner_iss=?1 AND p.owner_sub=?2`)
    .bind(user.iss, user.sub)
    .first<{ enabled: number; generation: number; pending_messages: number; indexed_messages: number }>();
  if (!row) throw AppError.conflict("semantic_state_changed");
  return Response.json({ ...row, enabled: row.enabled === 1, model: MODEL, dimensions: VECTOR_DIMENSIONS, policy_id: POLICY_ID });
}

type FailureCode = "invalid_input" | "invalid_request" | "dependency_unavailable" | "provider_rate_limited"
  | "provider_transient" | "provider_malformed";

class ProviderFailure extends Error {
  constructor(readonly code: FailureCode) {
    super(code);
  }
}

export class EmbeddingDeferred extends Error {
  constructor() {
    super("maintenance_deferred");
  }
}

function providerField(source: unknown, name: string): unknown {
  // Serde's JSON struct decoder also supports its positional form.
  if (Array.isArray(source)) return source.length === 1 ? source[0] : undefined;
  if (source && typeof source === "object" && Object.hasOwn(source, name)) return (source as Record<string, unknown>)[name];
  return undefined;
}

function normalize(body: unknown): number[] {
  const data = providerField(body, "data");
  if (!Array.isArray(data) || data.length === 0) throw new ProviderFailure("provider_malformed");
  let values: number[] = [];
  for (const [index, current] of data.entries()) {
    const embedding = providerField(current, "embedding");
    if (!Array.isArray(embedding) || !embedding.every(value => typeof value === "number" && Number.isFinite(value))) {
      throw new ProviderFailure("provider_malformed");
    }
    if (index === 0) values = embedding as number[];
  }
  if (values.length !== VECTOR_DIMENSIONS) throw new ProviderFailure("provider_malformed");
  let squares = 0;
  for (const value of values) squares += value * value;
  const norm = Math.sqrt(squares);
  if (!Number.isFinite(norm) || norm <= 1e-12) throw new ProviderFailure("provider_malformed");
  return values.map(value => Math.fround(value / norm));
}

function failure(status: number): FailureCode {
  if ([400, 413, 422].includes(status)) return "invalid_request";
  if ([401, 403].includes(status)) return "dependency_unavailable";
  if (status === 429) return "provider_rate_limited";
  return "provider_transient";
}

async function readResponse(reader: ReadableStreamDefaultReader<Uint8Array>): Promise<number[]> {
  const bytes = new Uint8Array(RESPONSE_BYTES);
  let offset = 0;
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      if (value.length > bytes.length - offset) throw new ProviderFailure("provider_malformed");
      bytes.set(value, offset);
      offset += value.length;
    }
    return normalize(JSON.parse(new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes.subarray(0, offset))));
  } catch {
    throw new ProviderFailure("provider_malformed");
  }
}

export async function embed(env: Env, input: string, kind: "query" | "document", cronMs?: number): Promise<number[]> {
  if (input.length === 0 || utf8Length(input) > INPUT_BYTES) throw new ProviderFailure("invalid_input");
  if (env.OPENROUTER_EMBEDDING_MODEL !== MODEL || typeof env.OPENROUTER_API_KEY !== "string") {
    throw new ProviderFailure("dependency_unavailable");
  }
  const controller = new AbortController();
  let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let complete = false;
  const exchange = async (): Promise<number[]> => {
    let response: Response;
    try {
      response = await fetch("https://openrouter.ai/api/v1/embeddings", {
        method: "POST",
        redirect: "manual",
        headers: {
          "Authorization": `Bearer ${env.OPENROUTER_API_KEY}`,
          "Content-Type": "application/json",
          "HTTP-Referer": "https://amail.moesegfault.dev",
          "X-Title": "amail",
          "X-OpenRouter-Cache": "false",
        },
        body: JSON.stringify({
          model: MODEL,
          dimensions: VECTOR_DIMENSIONS,
          encoding_format: "float",
          input,
          input_type: kind,
          provider: { only: ["voyageai"], allow_fallbacks: false, data_collection: "deny" },
        }),
        signal: controller.signal,
      });
    } catch {
      throw new ProviderFailure("provider_transient");
    }
    if (controller.signal.aborted) {
      void response.body?.cancel().catch(() => undefined);
      throw new ProviderFailure("provider_transient");
    }
    if (response.status !== 200) {
      if (cronMs !== undefined) void response.body?.cancel().catch(() => undefined);
      throw new ProviderFailure(failure(response.status));
    }
    reader = response.body?.getReader();
    if (!reader) throw new ProviderFailure("provider_malformed");
    const result = await readResponse(reader);
    complete = true;
    return result;
  };
  try {
    const deadline = new Promise<never>((_resolve, reject) => {
      timer = setTimeout(() => {
        reject(cronMs === undefined ? new ProviderFailure("provider_transient") : new EmbeddingDeferred());
        controller.abort();
      }, cronMs ?? 30_000);
    });
    return await Promise.race([exchange(), deadline]);
  } finally {
    if (timer !== undefined) clearTimeout(timer);
    if (reader) {
      if (complete) reader.releaseLock();
      else {
        const failed = reader;
        void failed.cancel().catch(() => undefined).finally(() => failed.releaseLock());
      }
    }
  }
}

const DUE = `SELECT message_id FROM (
  SELECT w.message_id,w.next_attempt_at,w.received_at,COALESCE(o.last_served_at,0) AS last_served_at,
    ROW_NUMBER() OVER (PARTITION BY w.owner_iss,w.owner_sub ORDER BY w.next_attempt_at,w.received_at,w.message_id) AS owner_rank
  FROM embedding_work w
  JOIN semantic_preferences p ON p.owner_iss=w.owner_iss AND p.owner_sub=w.owner_sub
    AND p.enabled=1 AND p.generation=w.consent_generation
  LEFT JOIN embedding_owner_schedule o ON o.owner_iss=w.owner_iss AND o.owner_sub=w.owner_sub
  WHERE w.state='pending' AND w.next_attempt_at<=?1 AND w.lease_until<=?1
    AND NOT EXISTS(SELECT 1 FROM semantic_compatible_embeddings c WHERE c.message_id=w.message_id)
    AND NOT EXISTS(SELECT 1 FROM send_requests s WHERE s.message_id=w.message_id
      AND s.owner_iss=w.owner_iss AND s.owner_sub=w.owner_sub AND s.state='accepted')
) WHERE owner_rank<=4 ORDER BY owner_rank,last_served_at,next_attempt_at,received_at,message_id LIMIT 20`;

const activeMessage = (alias: string): string => `${alias}.deleted_at IS NULL
  AND NOT EXISTS (SELECT 1 FROM semantic_compatible_embeddings c WHERE c.message_id=${alias}.id)
  AND NOT EXISTS (SELECT 1 FROM send_requests s WHERE s.message_id=${alias}.id
    AND s.owner_iss=${alias}.owner_iss AND s.owner_sub=${alias}.owner_sub AND s.state='accepted')
  AND ${temporaryMessageFilter(alias)}`;

const liveConsent = (alias: string): string =>
  `EXISTS (SELECT 1 FROM semantic_preferences p WHERE p.owner_iss=${alias}.owner_iss AND p.owner_sub=${alias}.owner_sub
    AND p.enabled=1 AND p.generation=${alias}.consent_generation)`;

interface Lease { id: string; token: string }

async function claim(database: MailDatabase, id: string): Promise<Lease | null> {
  const now = Date.now();
  const token = crypto.randomUUID();
  const result = await database.prepare(`UPDATE embedding_work SET lease_until=?1,lease_token=?2,consent_lease_token=?2
    WHERE message_id=?3 AND state='pending' AND next_attempt_at<=?4 AND lease_until<=?4
      AND ${liveConsent("embedding_work")}
      AND EXISTS (SELECT 1 FROM messages WHERE id=?3 AND ${activeMessage("messages")})`)
    .bind(now + LEASE_MS, token, id, now).run();
  if (result.meta.changes !== 1) return null;
  await database.prepare(`UPDATE embedding_owner_schedule SET last_served_at=?1
    WHERE EXISTS (SELECT 1 FROM embedding_work w WHERE w.message_id=?2 AND w.lease_token=?3
      AND w.owner_iss=embedding_owner_schedule.owner_iss AND w.owner_sub=embedding_owner_schedule.owner_sub)`)
    .bind(now, id, token).run();
  return { id, token };
}

interface Pending { subject: string; body_text: string; attempts: number }

async function readLeased(database: MailDatabase, { id, token }: Lease): Promise<Pending | null> {
  return database.prepare(`SELECT m.subject,m.body_text,w.attempts FROM messages m JOIN embedding_work w ON w.message_id=m.id
    WHERE m.id=?1 AND ${activeMessage("m")} AND ${liveConsent("w")}
      AND w.lease_token=?2 AND w.consent_lease_token=?2 AND w.lease_until>?3`)
    .bind(id, token, Date.now()).first<Pending>();
}

async function persistSuccess(database: MailDatabase, { id, token }: Lease, vector: number[], truncated: boolean): Promise<void> {
  await database.prepare(`UPDATE messages
    SET embedding_json=?1,embedding_model=?2,embedding_dimensions=256,embedding_input_version=1,embedding_truncated=?3,
      embedding_consent_generation=(SELECT consent_generation FROM embedding_work WHERE message_id=?4 AND lease_token=?5)
    WHERE id=?4 AND deleted_at IS NULL
      AND NOT EXISTS (SELECT 1 FROM semantic_compatible_embeddings c WHERE c.message_id=messages.id)
      AND EXISTS (SELECT 1 FROM embedding_work WHERE message_id=?4 AND lease_token=?5 AND consent_lease_token=?5
        AND lease_until>?6 AND ${liveConsent("embedding_work")}) AND ${temporaryMessageFilter("messages")}`)
    .bind(stringifySearch(vector), MODEL, Number(truncated), id, token, Date.now()).run();
}

function retryDelay(attempts: number, id: string): number {
  const base = [5, 5, 15, 60, 360][attempts] ?? 1200;
  const milliseconds = base * MINUTE;
  let hash = 0n;
  for (const byte of new TextEncoder().encode(id)) hash = BigInt.asUintN(64, hash * 16_777_619n) ^ BigInt(byte);
  return milliseconds + Number(hash % BigInt(milliseconds / 5 + 1));
}

type EmbeddingCondition = "document_quarantined" | "provider_cooldown";
type Note = (condition: EmbeddingCondition) => void;
type Turn = { admit(): void | Promise<void>; embeddingExchangeMs(): number };

async function persistFailure(database: MailDatabase, { id, token }: Lease, attempts: number, code: FailureCode,
  invalidRequests: number, note: Note): Promise<boolean> {
  const quarantine = code === "invalid_input" || code === "provider_malformed" && attempts >= 3;
  const cooldown = ({ dependency_unavailable: 60, provider_rate_limited: 15, provider_transient: 5 } as Partial<Record<FailureCode, number>>)[code]
    ?? (code === "invalid_request" && invalidRequests >= 3 ? 60 : 0);
  const changed = await database.prepare(`UPDATE embedding_work
    SET attempts=?1,next_attempt_at=?2,lease_until=0,lease_token=NULL,consent_lease_token=NULL,state=?3,last_error_code=?4
    WHERE message_id=?5 AND lease_token=?6`)
    .bind(attempts, Date.now() + retryDelay(attempts, id), quarantine ? "quarantined" : "pending", code, id, token).run();
  if (changed.meta.changes !== 1) return false;
  if (quarantine) note("document_quarantined");
  if (!cooldown) return false;
  await database.prepare("UPDATE embedding_dependency SET blocked_until=MAX(blocked_until,?1),last_error_code=?2 WHERE id=1")
    .bind(Date.now() + cooldown * MINUTE, code).run();
  note("provider_cooldown");
  return true;
}

export async function reindex(env: Env, database: MailDatabase, turn: Turn, note: Note = () => undefined): Promise<void> {
  const now = Date.now();
  const dependency = await database.prepare("SELECT blocked_until FROM embedding_dependency WHERE id=1")
    .first<{ blocked_until: number }>();
  if (dependency && dependency.blocked_until > now) return;
  const { results } = await database.prepare(DUE).bind(now).all<{ message_id: string }>();
  let invalidRequests = 0;
  for (const { message_id: id } of results) {
    await turn.admit();
    const lease = await claim(database, id);
    if (!lease) continue;
    const row = await readLeased(database, lease);
    if (!row) continue;
    const source = `${row.subject}\n${row.body_text}`;
    const prefix = utf8Prefix(source, INPUT_BYTES);
    let vector: number[];
    try {
      let duration: number;
      try { duration = turn.embeddingExchangeMs(); } catch { throw new EmbeddingDeferred(); }
      if (duration <= 0) throw new EmbeddingDeferred();
      vector = await embed(env, prefix, "document", duration);
    } catch (error) {
      if (error instanceof EmbeddingDeferred) {
        await database.prepare("UPDATE embedding_work SET lease_until=0,lease_token=NULL,consent_lease_token=NULL WHERE message_id=?1 AND lease_token=?2")
          .bind(lease.id, lease.token).run();
        throw error;
      }
      if (!(error instanceof ProviderFailure)) throw error;
      if (error.code === "invalid_request") ++invalidRequests;
      if (await persistFailure(database, lease, row.attempts + 1, error.code, invalidRequests, note)) return;
      continue;
    }
    await persistSuccess(database, lease, vector, prefix.length < source.length);
  }
}
