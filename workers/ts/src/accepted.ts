import {MAX_ZIP, parseDraft, type Draft} from "./archive";
import type {Env, MailDatabase} from "./common";
import {envelope, outboundMetadata, sha256, validateDraft} from "./mail-format";
import {MaintenanceDeferred} from "./maintenance-budget";
import {textParts} from "./send-storage";

export interface Projection {
  id: string;
  issuer: string;
  subject: string;
  idem: string;
  hash: string;
  provider: string;
  createdAt: number;
  bytes: number;
}

const LEASE_MS = 20 * 60_000;
const GROUP = 8;
const pending = () => new Error("send_index_pending");

export function lifetime(alias: string): string {
  return `${alias}.content_purged_at IS NULL AND (${alias}.mailbox_generation='' OR EXISTS (
    SELECT 1 FROM addresses lifetime_address WHERE lifetime_address.address=${alias}.mailbox_address
      AND lifetime_address.owner_iss=${alias}.owner_iss AND lifetime_address.owner_sub=${alias}.owner_sub
      AND lifetime_address.generation=${alias}.mailbox_generation AND lifetime_address.state='active'
      AND lifetime_address.released_at IS NULL AND lifetime_address.expires_at>CAST(unixepoch('subsec')*1000 AS INTEGER)))`;
}

const OWNERSHIP = `EXISTS (SELECT 1 FROM storage_reservations r
      WHERE r.id=?1 AND r.owner_iss=?2 AND r.owner_sub=?3 AND r.bytes=?7)
    AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.id=?1 AND (
      m.owner_iss!=?2 OR m.owner_sub!=?3 OR m.direction!='outbound'
      OR m.r2_key!=?8 OR m.storage_bytes!=?7 OR COALESCE(json_extract(m.metadata_json,'$.message_id'),'')!=?6))`;
const GUARD = `EXISTS (SELECT 1 FROM send_requests s
    WHERE s.message_id=?1 AND s.owner_iss=?2 AND s.owner_sub=?3
      AND s.idem_key=?4 AND s.payload_hash=?5 AND s.provider_id=?6
      AND s.state='accepted' AND s.index_projection_token=?9
      AND s.index_projection_lease_until>?10 AND ${lifetime("s")})
    AND ${OWNERSHIP}`;
const JOURNAL = `message_id=?1 AND owner_iss=?2 AND owner_sub=?3 AND idem_key=?4
    AND payload_hash=?5 AND provider_id=?6`;
const NOT_DELETED = `NOT EXISTS (SELECT 1 FROM messages WHERE id=?1 AND deleted_at IS NOT NULL)`;
const READY = `(EXISTS (SELECT 1 FROM messages WHERE id=?1 AND deleted_at IS NOT NULL)
    OR ((SELECT COUNT(*) FROM message_text_chunks WHERE message_id=?1)=?11
        AND NOT EXISTS (SELECT 1 FROM message_text_chunks
          WHERE message_id=?1 AND (chunk_index<1 OR chunk_index>?11))))`;

function fields(p: Projection, token: string, current = Date.now()): (string | number)[] {
  return [p.id, p.issuer, p.subject, p.idem, p.hash, p.provider, p.bytes, `messages/${p.id}.zip`, token, current];
}

function checkBatch(results: D1Result[], count: number): void {
  if (results.length !== count || results.some(result => !result.success)) throw pending();
}

async function completed(db: MailDatabase, values: (string | number)[]): Promise<void> {
  if (!await db.prepare(`SELECT 1 AS sent FROM send_requests WHERE ${JOURNAL} AND state='sent'`)
    .bind(...values.slice(0, 6)).first()) throw pending();
}

async function withLease(db: MailDatabase, projection: Projection, action: (token: string) => Promise<void>): Promise<void> {
  const token = crypto.randomUUID();
  const values = fields(projection, token);
  const claim = await db.prepare(`UPDATE send_requests SET index_projection_token=?9,index_projection_lease_until=?11
    WHERE ${JOURNAL} AND state='accepted' AND index_projection_lease_until<=?10
      AND ${OWNERSHIP} AND ${lifetime("send_requests")}`).bind(...values, Date.now() + LEASE_MS).run();
  if (!claim.success) throw pending();
  if (claim.meta.changes !== 1) return completed(db, values);
  try {
    await action(token);
  } catch (error) {
    // Only this attempt's token can be released. A dead isolate recovers by expiry.
    await db.prepare(`UPDATE send_requests SET index_projection_token=NULL,index_projection_lease_until=0
      WHERE ${JOURNAL} AND state='accepted' AND index_projection_token=?9`)
      .bind(...values.slice(0, 9)).run().catch(() => undefined);
    throw error;
  }
}

async function stage(db: MailDatabase, projection: Projection, token: string, parts: string[]): Promise<void> {
  const result = await db.prepare(`DELETE FROM message_text_chunks
    WHERE message_id=?1 AND (chunk_index<1 OR chunk_index>=?11) AND ${GUARD} AND ${NOT_DELETED}`)
    .bind(...fields(projection, token), parts.length).run();
  if (!result.success) throw pending();
  const sql = `INSERT INTO message_text_chunks(message_id,chunk_index,body)
    SELECT ?1,?11,?12 WHERE ${GUARD} AND ${NOT_DELETED}
    ON CONFLICT(message_id,chunk_index) DO UPDATE SET body=excluded.body`;
  for (let i = 1; i < parts.length; i += GROUP) {
    const group = parts.slice(i, i + GROUP);
    const snapshot = fields(projection, token);
    const results = await db.batch(group.map((part, index) => db.prepare(sql).bind(...snapshot, i + index, part)));
    checkBatch(results, group.length);
  }
}

function finalize(db: MailDatabase, values: (string | number)[], condition: string): D1PreparedStatement[] {
  return [
    db.prepare(`UPDATE storage_reservations SET state='indexed' WHERE id=?1 AND ${condition}`).bind(...values),
    db.prepare(`UPDATE send_requests SET state='sent',index_projection_token=NULL,index_projection_lease_until=0
      WHERE ${JOURNAL} AND state='accepted' AND ${condition} AND EXISTS (
        SELECT 1 FROM storage_reservations WHERE id=?1 AND owner_iss=?2 AND owner_sub=?3 AND bytes=?7 AND state='indexed')`)
      .bind(...values),
  ];
}

export async function publish(db: MailDatabase, projection: Projection, draft: Draft): Promise<void> {
  await withLease(db, projection, async token => {
    const parts = textParts(draft.text);
    await stage(db, projection, token, parts);
    const values = [...fields(projection, token), parts.length - 1];
    const message = db.prepare(`INSERT INTO messages(
      id,address,owner_iss,owner_sub,direction,sender,recipients_json,subject,
      body_text,metadata_json,received_at,is_read,has_html,has_text,
      attachment_count,r2_key,size_bytes,storage_bytes,mailbox_generation)
      SELECT ?1,?12,?2,?3,'outbound',?12,?13,?14,?15,?16,?17,1,?18,1,?19,?8,?7,?7,
        (SELECT captured.mailbox_generation FROM send_requests captured WHERE captured.message_id=?1
          AND captured.owner_iss=?2 AND captured.owner_sub=?3 AND captured.idem_key=?4)
      WHERE ${GUARD} AND ${READY}
      ON CONFLICT(id) DO UPDATE SET body_text=excluded.body_text,
        embedding_json=NULL,embedding_model=NULL,embedding_dimensions=NULL,
        embedding_input_version=NULL,embedding_truncated=NULL
      WHERE messages.deleted_at IS NULL`).bind(...values, draft.manifest.from, JSON.stringify(draft.manifest.to),
      draft.manifest.subject, parts[0], JSON.stringify(outboundMetadata(draft, projection.provider)),
      projection.createdAt, Number(draft.html !== null), draft.assets.length);
    const condition = `${GUARD} AND ${READY} AND EXISTS (
      SELECT 1 FROM messages m WHERE m.id=?1 AND (m.deleted_at IS NOT NULL OR m.body_text=?12))`;
    const batch = await db.batch([message, ...finalize(db, [...values, parts[0]], condition)]);
    checkBatch(batch, 3);
    if (batch[2].meta.changes !== 1) await completed(db, values);
  });
}

async function finishDeleted(db: MailDatabase, projection: Projection): Promise<void> {
  await withLease(db, projection, async token => {
    const values = fields(projection, token);
    const batch = await db.batch(finalize(db, values, `${GUARD} AND EXISTS (
      SELECT 1 FROM messages WHERE id=?1 AND deleted_at IS NOT NULL)`));
    checkBatch(batch, 2);
    if (batch[1].meta.changes !== 1) await completed(db, values);
  });
}

interface Due {
  owner_iss: string;
  owner_sub: string;
  idem_key: string;
  payload_hash: string;
  message_id: string;
  provider_id: string;
  created_at: number;
  index_next_attempt_at: number;
  deleted_bytes: number | null;
}

const DUE = `SELECT s.owner_iss,s.owner_sub,s.idem_key,s.payload_hash,s.message_id,s.provider_id,s.created_at,s.index_next_attempt_at,
  (SELECT m.storage_bytes FROM messages m WHERE m.id=s.message_id AND m.owner_iss=s.owner_iss AND m.owner_sub=s.owner_sub
    AND m.direction='outbound' AND m.deleted_at IS NOT NULL AND m.r2_key='messages/'||s.message_id||'.zip'
    AND COALESCE(json_extract(m.metadata_json,'$.message_id'),'')=s.provider_id) AS deleted_bytes
  FROM send_requests s WHERE s.state='accepted' AND s.message_id IS NOT NULL AND s.provider_id IS NOT NULL
    AND s.index_next_attempt_at<=?1 AND s.index_projection_lease_until<=?1 AND ${lifetime("s")}
  ORDER BY s.index_next_attempt_at,s.created_at,s.message_id LIMIT 5`;

function within<T>(promise: Promise<T>, deadline: number): Promise<T> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new MaintenanceDeferred("deadline")), Math.max(0, deadline - Date.now()));
    promise.then(value => {
      clearTimeout(timer);
      resolve(value);
    }, error => {
      clearTimeout(timer);
      reject(error);
    });
  });
}

async function retainedBytes(bucket: R2Bucket, key: string, deadline: number): Promise<Uint8Array<ArrayBuffer> | null> {
  if (deadline <= Date.now()) throw new MaintenanceDeferred("deadline");
  const object = await within(bucket.get(key), deadline);
  if (deadline <= Date.now()) {
    if (object) void object.body.cancel().catch(() => undefined);
    throw new MaintenanceDeferred("deadline");
  }
  if (!object?.body) return null;
  if (object.size > MAX_ZIP || !Number.isSafeInteger(object.size) || object.size < 0) {
    void object.body.cancel().catch(() => undefined);
    return null;
  }
  const reader = object.body.getReader();
  let complete = false;
  try {
    const chunks: Uint8Array[] = [];
    let used = 0;
    for (;;) {
      if (deadline <= Date.now()) throw new MaintenanceDeferred("deadline");
      const part = await within(reader.read(), deadline);
      if (part.done) { complete = true; break; }
      if (!(part.value instanceof Uint8Array)) throw new Error("accepted_archive_read_failed");
      if (part.value.length > MAX_ZIP - used) return null;
      used += part.value.length;
      chunks.push(part.value);
    }
    if (used !== object.size) return null;
    if (chunks.length === 1 && chunks[0].buffer instanceof ArrayBuffer) return chunks[0] as Uint8Array<ArrayBuffer>;
    const bytes = new Uint8Array(used);
    let offset = 0;
    for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.length; }
    return bytes;
  } catch (error) {
    if (error instanceof MaintenanceDeferred) throw error;
    throw new Error("accepted_archive_read_failed");
  } finally {
    if (!complete) void reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}

function project(row: Due, bytes: number): Projection {
  return {id: row.message_id, issuer: row.owner_iss, subject: row.owner_sub, idem: row.idem_key,
    hash: row.payload_hash, provider: row.provider_id, createdAt: row.created_at, bytes};
}

async function repair(env: Env, row: Due, deadline: number): Promise<void> {
  const db = env.MAIL_DB;
  if (row.deleted_bytes !== null && row.deleted_bytes >= 0) return finishDeleted(db, project(row, row.deleted_bytes));
  const bytes = await retainedBytes(env.MAIL_BODIES, `messages/${row.message_id}.zip`, Math.min(deadline, Date.now() + 30_000));
  if (!bytes || await sha256(bytes) !== row.payload_hash) return;
  let draft: Draft;
  try {
    draft = await parseDraft(bytes);
    validateDraft(draft);
  } catch {
    return;
  }
  if (row.created_at >= Date.now() - 90 * 86_400_000) {
    await db.prepare(`UPDATE send_requests SET sender=COALESCE(sender,?1),envelope_json=COALESCE(envelope_json,?2)
      WHERE message_id=?3 AND provider_id=?4 AND owner_iss=?5 AND owner_sub=?6
        AND idem_key=?7 AND payload_hash=?8 AND state='accepted' AND ${lifetime("send_requests")}`)
      .bind(draft.manifest.from, JSON.stringify(envelope(draft)), row.message_id, row.provider_id,
        row.owner_iss, row.owner_sub, row.idem_key, row.payload_hash).run();
  }
  await publish(db, project(row, bytes.length), draft);
}

export interface OutboundBudget {deadlineMs: number; admit?: () => void; ensureRemaining?: (statements: number) => void}
export async function recoverOutbound(env: Env, budget: OutboundBudget = {deadlineMs: Date.now() + 60_000}): Promise<void> {
  const db = env.MAIL_DB;
  await db.prepare(`UPDATE send_requests SET state='preparing',reservation_started_at=NULL
    WHERE state='reserving' AND reservation_started_at<?1`).bind(Date.now() - 10 * 60_000).run();
  const scan = Date.now();
  const due = await db.prepare(DUE).bind(scan).all<Due>();
  let failed = false;
  for (const row of due.results) {
    budget.admit?.();
    budget.ensureRemaining?.(75);
    const advance = await db.prepare(`UPDATE send_requests SET index_next_attempt_at=?1
      WHERE message_id=?2 AND owner_iss=?3 AND owner_sub=?4 AND idem_key=?5 AND payload_hash=?6
        AND provider_id=?7 AND state='accepted' AND index_next_attempt_at=?8 AND index_next_attempt_at<=?9
        AND index_projection_lease_until<=?9 AND ${lifetime("send_requests")} RETURNING message_id`)
      .bind(scan + 5 * 60_000, row.message_id, row.owner_iss, row.owner_sub, row.idem_key,
        row.payload_hash, row.provider_id, row.index_next_attempt_at, scan).first();
    if (!advance) continue;
    try {
      await repair(env, row, budget.deadlineMs);
    } catch (error) {
      if (error instanceof MaintenanceDeferred) throw error;
      failed = true;
    }
  }
  if (failed) throw pending();
}
