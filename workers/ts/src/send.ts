import {lifetime, publish} from "./accepted";
import {MAX_ZIP, parseDraft, type Draft} from "./archive";
import {AppError, validUuid, type Env, type MailDatabase, type Principal, type Trace} from "./common";
import {sendingPolicy, storedRejection} from "./feedback";
import {envelope, sendProvider, sha256, validateDraft} from "./mail-format";
import {addressFilter, sendScopes} from "./profiles";
import {GLOBAL_OUTBOUND_RECIPIENTS_PER_DAY, releaseSend, reserveSend, SENDS_PER_MINUTE} from "./resource";
import {reserveStorage, reserveWindowQuota} from "./send-storage";
import {trackReservation} from "./tmpaddr";
import {encoder} from "./zip";

interface SendRow {
  payload_hash: string;
  message_id: string | null;
  state: string;
  quota_reserved: number;
  rejection_code: string | null;
  created_at: number;
  mailbox_address: string | null;
}

interface Attempt {
  id: string;
  createdAt: number;
  newIntent: boolean;
  charged: boolean;
}
interface SendInput {
  marker: string;
  hash: string;
  draft: Draft;
  generation: string;
}

const held = () => new AppError(403, "send_held");
const unknown = () => AppError.conflict("send_outcome_unknown");
const accepted = (id: string | null, requestId: string) =>
  Response.json({id, state: "accepted", request_id: requestId}, {status: 202});

async function policy(db: MailDatabase, user: Principal, draft: Draft, idem: string): Promise<void> {
  const gates = await sendingPolicy(db, user);
  if (!gates.global_state || !gates.account_allowed) throw held();
  const destinations = envelope(draft);
  if (!gates.public_allowed) {
    if (gates.global_state !== "held") throw held();
    const grant = await db.prepare(`SELECT canary_recipient_sha256,canary_used_by FROM send_release_gates
      WHERE id=1 AND canary_owner_iss=?1 AND canary_owner_sub=?2 AND canary_expires_at>unixepoch()
        AND canary_recipient_sha256 IS NOT NULL`).bind(user.iss, user.sub)
      .first<{canary_recipient_sha256: string; canary_used_by: string | null}>();
    if (!grant || draft.manifest.to.length !== 1 || destinations.length !== 1 ||
        (grant.canary_used_by !== null && grant.canary_used_by !== idem) ||
        await sha256(encoder.encode(destinations[0])) !== grant.canary_recipient_sha256) throw held();
  }
  const blocked = await db.prepare(`SELECT 1 AS blocked FROM recipient_blocks
    WHERE owner_iss=?1 AND owner_sub=?2 AND recipient IN (SELECT value FROM json_each(?3)) LIMIT 1`)
    .bind(user.iss, user.sub, JSON.stringify(destinations)).first();
  if (blocked) throw new AppError(403, "recipient_blocked");
}

async function senderMailbox(db: MailDatabase, user: Principal, address: string) {
  return db.prepare(`SELECT generation, (${addressFilter(user, "addresses", true)}) AS writable FROM addresses
    WHERE address=?1 AND owner_iss=?2 AND owner_sub=?3 AND state='active'`)
    .bind(address, user.iss, user.sub).first<{generation: string; writable: number}>();
}

async function verifyHoldAfterRace(db: MailDatabase, user: Principal, input: SendInput): Promise<void> {
  if (user.profile?.kind !== "lease") return;
  const owned = await senderMailbox(db, user, input.draft.manifest.from);
  if (owned?.generation === input.generation && !owned.writable) throw AppError.conflict("mailbox_lease_required");
}

async function adoptLegacy(db: MailDatabase, user: Principal, input: SendInput, id: string): Promise<void> {
  const update = await db.prepare(`UPDATE send_requests SET mailbox_address=?1,mailbox_generation=?2
    WHERE owner_iss=?3 AND owner_sub=?4 AND idem_key=?5 AND payload_hash=?6 AND message_id=?7 AND state='preparing'
      AND mailbox_address IS NULL AND mailbox_generation='' AND profile_scope='' AND provider_id IS NULL
      AND content_purged_at IS NULL AND ?2='' AND EXISTS(SELECT 1 FROM addresses
        WHERE address=?1 AND generation=?2 AND kind='mail' AND state='active' AND owner_iss=?3 AND owner_sub=?4
          AND ${addressFilter(user, "addresses", true)}) RETURNING message_id`)
    .bind(input.draft.manifest.from, input.generation, user.iss, user.sub, input.marker, input.hash, id).first();
  if (!update) throw unknown();
}

async function getAttempt(db: MailDatabase, user: Principal, input: SendInput, requestId: string): Promise<Attempt | Response> {
  const [scope, previousScope] = await sendScopes(db, user);
  const row = await db.prepare(`SELECT payload_hash,message_id,state,quota_reserved,rejection_code,created_at,mailbox_address
    FROM send_requests WHERE owner_iss=?1 AND owner_sub=?2 AND idem_key=?3
      AND profile_scope IN (?4,?5) AND content_purged_at IS NULL`)
    .bind(user.iss, user.sub, input.marker, scope, previousScope).first<SendRow>();
  if (row) {
    if (row.payload_hash !== input.hash) throw AppError.conflict("idempotency_payload_mismatch");
    if (row.state === "sent" || row.state === "accepted") return accepted(row.message_id, requestId);
    if (row.state === "rejected") throw storedRejection(row.rejection_code) ?? unknown();
    if (row.state !== "preparing") throw unknown();
    await policy(db, user, input.draft, input.marker);
    if (!row.message_id) throw unknown();
    if (row.mailbox_address === null) await adoptLegacy(db, user, input, row.message_id);
    return {id: row.message_id, newIntent: false, charged: row.quota_reserved !== 0, createdAt: row.created_at};
  }

  await policy(db, user, input.draft, input.marker);
  const id = crypto.randomUUID(), createdAt = Date.now();
  let inserted: number;
  try {
    const result = await db.prepare(`INSERT INTO send_requests(owner_iss,owner_sub,idem_key,payload_hash,message_id,state,created_at,
      profile_scope,mailbox_generation,mailbox_address)
      SELECT ?1,?2,?3,?4,?5,'preparing',?6,?7,?8,?9 WHERE EXISTS(SELECT 1 FROM addresses
        WHERE address=?9 AND generation=?8 AND ${addressFilter(user, "addresses", true)})`)
      .bind(user.iss, user.sub, input.marker, input.hash, id, createdAt, scope, input.generation, input.draft.manifest.from).run();
    inserted = result.meta.changes;
  } catch {
    // The trigger may observe an operator hold that arrived after the first policy check.
    await policy(db, user, input.draft, input.marker);
    throw AppError.conflict("send_in_progress");
  }
  if (inserted === 0) {
    await verifyHoldAfterRace(db, user, input);
    throw AppError.conflict("send_in_progress");
  }
  return {id, newIntent: true, charged: false, createdAt};
}

async function reserveBudget(db: MailDatabase, user: Principal, input: SendInput, attempt: Attempt, trace: Trace): Promise<void> {
  const units = new Set(envelope(input.draft)).size;
  if (attempt.charged) {
    await reserveSend(db, user, input.marker, units, trace.traceparent());
    return;
  }
  const key = [user.iss, user.sub, input.marker];
  const claim = await db.prepare(`UPDATE send_requests SET state='reserving',reservation_started_at=?4
    WHERE owner_iss=?1 AND owner_sub=?2 AND idem_key=?3 AND state='preparing' AND quota_reserved=0`)
    .bind(...key, Date.now()).run();
  if (claim.meta.changes !== 1) throw AppError.conflict("send_in_progress");
  try {
    await reserveWindowQuota(db, "send_global", "_global", "_global", units, GLOBAL_OUTBOUND_RECIPIENTS_PER_DAY, 86_400_000);
    await reserveWindowQuota(db, "send_minute", user.iss, user.sub, 1, SENDS_PER_MINUTE, 60_000);
    await reserveSend(db, user, input.marker, units, trace.traceparent());
  } catch (error) {
    await db.prepare(`UPDATE send_requests SET state='preparing',reservation_started_at=NULL
      WHERE owner_iss=?1 AND owner_sub=?2 AND idem_key=?3 AND state='reserving'`).bind(...key).run().catch(() => undefined);
    if (attempt.newIntent) {
      await db.prepare(`DELETE FROM send_requests WHERE owner_iss=?1 AND owner_sub=?2 AND idem_key=?3
        AND state='preparing' AND quota_reserved=0`).bind(...key).run().catch(() => undefined);
    }
    throw error;
  }
  await db.prepare(`UPDATE send_requests SET quota_reserved=1,state='preparing',reservation_started_at=NULL
    WHERE owner_iss=?1 AND owner_sub=?2 AND idem_key=?3 AND state='reserving'`).bind(...key).run();
}

async function retainArchive(env: Env, user: Principal, input: SendInput, attempt: Attempt, bytes: Uint8Array<ArrayBuffer>, requestId: string, trace: Trace): Promise<void> {
  const db = env.MAIL_DB;
  const id = attempt.id, address = input.draft.manifest.from;
  try {
    await reserveStorage(db, id, user, bytes.byteLength);
  } catch (error) {
    await releaseSend(db, user, input.marker);
    if (attempt.newIntent && error instanceof AppError && error.code === "mailbox_full") {
      await db.prepare(`DELETE FROM send_requests WHERE owner_iss=?1 AND owner_sub=?2 AND idem_key=?3 AND state='preparing'`)
        .bind(user.iss, user.sub, input.marker).run().catch(() => undefined);
    }
    throw error;
  }
  await trackReservation(db, id, address, input.generation);
  const key = `messages/${id}.zip`;
  const started = Date.now();
  try {
    await env.MAIL_BODIES.put(key, bytes);
    trace.phase(requestId, "r2_write", true, Date.now() - started);
  } catch (error) {
    trace.phase(requestId, "r2_write", false, Date.now() - started);
    await releaseSend(db, user, input.marker);
    throw error;
  }
  try {
    await trackReservation(db, id, address, input.generation);
  } catch (error) {
    await env.MAIL_BODIES.delete(key);
    throw error;
  }
}

function definitiveRejection(error: unknown): AppError | null {
  if (!(error instanceof Error)) return null;
  const code = (error as Error & {code?: unknown}).code;
  switch (code) {
    case "E_RECIPIENT_SUPPRESSED": return storedRejection("recipient_suppressed");
    case "RCPT_NOT_ALLOWED": return storedRejection("recipient_not_allowed");
    case "E_RATE_LIMIT_EXCEEDED": return storedRejection("provider_rate_limited");
    case "E_DAILY_LIMIT_EXCEEDED": return storedRejection("provider_daily_limit");
    default: return null;
  }
}

async function claimSubmission(db: MailDatabase, user: Principal, input: SendInput): Promise<void> {
  const key = [user.iss, user.sub, input.marker];
  const transition = await db.prepare(`UPDATE send_requests SET state='submitting'
    WHERE owner_iss=?1 AND owner_sub=?2 AND idem_key=?3 AND state='preparing'
      AND quota_reserved=1 AND content_purged_at IS NULL AND EXISTS(SELECT 1 FROM addresses
        WHERE address=send_requests.mailbox_address AND generation=send_requests.mailbox_generation
          AND ${addressFilter(user, "addresses", true)})`).bind(...key).run();
  if (transition.meta.changes !== 1) {
    await verifyHoldAfterRace(db, user, input);
    throw AppError.conflict("send_in_progress");
  }
  try {
    await policy(db, user, input.draft, input.marker);
    const owned = await senderMailbox(db, user, input.draft.manifest.from);
    if (owned?.generation !== input.generation || !owned.writable) throw AppError.conflict("mailbox_lease_required");
  } catch (error) {
    // Both checks precede the provider call. The same intent can safely resume.
    await db.prepare(`UPDATE send_requests SET state='preparing'
      WHERE owner_iss=?1 AND owner_sub=?2 AND idem_key=?3 AND state='submitting'`).bind(...key).run();
    if (!(error instanceof AppError && error.code === "mailbox_lease_required"))
      await releaseSend(db, user, input.marker);
    throw error;
  }
}

async function submit(env: Env, user: Principal, input: SendInput, requestId: string, trace: Trace): Promise<string> {
  const started = Date.now();
  const key = [user.iss, user.sub, input.marker];
  try {
    if (!env.EMAIL) throw new Error("missing_provider_binding");
    const provider = await sendProvider(env.EMAIL, input.draft);
    trace.phase(requestId, "provider_send", true, Date.now() - started);
    return provider;
  } catch (error) {
    trace.phase(requestId, "provider_send", false, Date.now() - started);
    const rejection = definitiveRejection(error);
    if (rejection) {
      await env.MAIL_DB.prepare(`UPDATE send_requests SET state='rejected',rejection_code=?1
        WHERE owner_iss=?2 AND owner_sub=?3 AND idem_key=?4 AND state='submitting'`)
        .bind(rejection.code, ...key).run();
      throw rejection;
    }
    // An unclassified exception can follow acceptance. Bind that uncertainty to the original key.
    await env.MAIL_DB.prepare(`UPDATE send_requests SET state='unknown' WHERE owner_iss=?1 AND owner_sub=?2 AND idem_key=?3`)
      .bind(...key).run().catch(() => undefined);
    throw new AppError(503, "send_outcome_unknown");
  }
}

async function archiveBytes(request: Request): Promise<Uint8Array<ArrayBuffer>> {
  const reader = request.body?.getReader();
  if (!reader) throw AppError.bad("invalid_archive");
  let length = 0;
  const chunks: Uint8Array[] = [];
  try {
    for (;;) {
      const chunk = await reader.read();
      if (chunk.done) break;
      length += chunk.value.byteLength;
      if (length > MAX_ZIP) {
        void reader.cancel().catch(() => undefined);
        throw AppError.bad("invalid_archive");
      }
      chunks.push(chunk.value);
    }
  } finally {
    reader.releaseLock();
  }
  if (chunks.length === 1 && chunks[0].buffer instanceof ArrayBuffer) return chunks[0] as Uint8Array<ArrayBuffer>;
  const bytes = new Uint8Array(length);
  let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.length; }
  return bytes;
}

export async function sendMessage(request: Request, env: Env, user: Principal, requestId: string, trace: Trace): Promise<Response> {
  if (request.headers.get("Content-Type") !== "application/zip") throw AppError.bad("content_type");
  const marker = request.headers.get("Idempotency-Key");
  if (marker === null) throw AppError.bad("idempotency_key_required");
  if (!validUuid(marker)) throw AppError.bad("idempotency_key_invalid");
  const bytes = await archiveBytes(request);
  let draft: Draft;
  try { draft = await parseDraft(bytes); } catch { throw AppError.bad("invalid_archive"); }
  validateDraft(draft);

  const db = env.MAIL_DB;
  const owned = await senderMailbox(db, user, draft.manifest.from);
  if (!owned) throw new AppError(403, "sender_not_owned");
  if (!owned.writable) {
    if (user.profile?.kind === "lease") throw AppError.conflict("mailbox_lease_required");
    throw new AppError(403, "sender_not_owned");
  }
  if (draft.manifest.reply_to !== null && !(await senderMailbox(db, user, draft.manifest.reply_to))?.writable) {
    throw new AppError(403, "reply_to_not_owned");
  }
  const hash = await sha256(bytes);
  const input: SendInput = {marker, draft, generation: owned.generation, hash};
  const attempt = await getAttempt(db, user, input, requestId);
  if (attempt instanceof Response) return attempt;

  await reserveBudget(db, user, input, attempt, trace);
  await retainArchive(env, user, input, attempt, bytes, requestId, trace);
  await claimSubmission(db, user, input);
  const provider = await submit(env, user, input, requestId, trace);
  const live = lifetime("send_requests");
  const receipt = await db.prepare(`UPDATE send_requests SET state='accepted',provider_id=?1,
    sender=CASE WHEN ${live} THEN ?2 ELSE NULL END,envelope_json=CASE WHEN ${live} THEN ?3 ELSE NULL END,request_id=?4
    WHERE owner_iss=?5 AND owner_sub=?6 AND idem_key=?7 AND state='submitting' RETURNING CASE WHEN ${live} THEN 1 ELSE 0 END AS live`)
    .bind(provider, draft.manifest.from, JSON.stringify(envelope(draft)), requestId, user.iss, user.sub, marker).first<{live: number}>();
  if (!receipt) throw unknown();
  if (receipt.live !== 0) {
    try {
      await publish(db, {id: attempt.id, issuer: user.iss, subject: user.sub, idem: marker, hash, provider,
        createdAt: attempt.createdAt, bytes: bytes.length}, draft);
    } catch {
      throw new AppError(503, "send_index_pending");
    }
  }
  return accepted(attempt.id, requestId);
}
