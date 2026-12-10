import { AppError, jsonBody, type Env, type MailDatabase, type Principal } from "./common";
import { STORED_SENDER_ADDRESS } from "./inbound-address";
import { authorizedAddress, messageFilter, messageWriteFilter } from "./profiles";

export interface SummaryRow {
  id: string;
  address: string;
  direction: string;
  sender: string;
  recipients_json: string;
  subject: string;
  subject_truncated?: number;
  received_at: number;
  is_read: number;
  has_html: number;
  has_text: number;
  attachment_count: number;
  size_bytes: number;
}

interface DetailRow extends SummaryRow {
  metadata_json: string;
}

interface ArchiveRow {
  id: string;
  r2_key: string;
}

function parseStoredJson(value: string): unknown {
  try {
    return JSON.parse(value) as unknown;
  } catch {
    return null;
  }
}

export function messageSummary(row: SummaryRow, score?: number) {
  const recipients = parseStoredJson(row.recipients_json);
  const to = Array.isArray(recipients) && recipients.every((item) => typeof item === "string")
    ? recipients as string[]
    : [];
  return {
    id: row.id,
    mailbox: row.address,
    direction: row.direction,
    from: row.sender,
    to,
    subject: row.subject,
    subject_truncated: (row.subject_truncated ?? 0) !== 0,
    received_at: new Date(row.received_at).toISOString(),
    read: row.is_read !== 0,
    size_bytes: row.size_bytes,
    has_attachments: row.attachment_count > 0,
    has_html: row.has_html !== 0,
    has_text: row.has_text !== 0,
    attachment_count: row.attachment_count,
    ...(score === undefined ? {} : { score }),
  };
}

export function messageVisibility(alias: string): string {
  return `${alias}.deleted_at IS NULL AND NOT EXISTS (
    SELECT 1 FROM send_requests s WHERE s.message_id=${alias}.id
      AND s.owner_iss=${alias}.owner_iss AND s.owner_sub=${alias}.owner_sub AND s.state='accepted'
  )`;
}

export function messageLinks(id: string, outbound: boolean) {
  const root = `/v1/messages/${id}`;
  return outbound
    ? { archive: `${root}/archive`, outcomes: `${root}/outcomes`, events: `${root}/events` }
    : { archive: `${root}/archive` };
}

function visibleMessage(db: MailDatabase, user: Principal, id: string, columns: string) {
  return db.prepare(`SELECT ${columns} FROM messages m
    WHERE m.id=?1 AND m.owner_iss=?2 AND m.owner_sub=?3
      AND ${messageVisibility("m")} AND ${messageFilter(user, "m")}`)
    .bind(id, user.iss, user.sub);
}

// The original detail path leaves subject_truncated unset; search selects it.
const detailColumns = "id,address,direction,sender,recipients_json,subject,metadata_json," +
  "received_at,is_read,has_html,has_text,attachment_count,size_bytes";

export async function getMessage(env: Env, user: Principal, id: string, requestId: string): Promise<Response> {
  const row = await visibleMessage(env.MAIL_DB, user, id, detailColumns).first<DetailRow>();
  if (row === null) throw AppError.notFound();
  const metadata = parseStoredJson(row.metadata_json);
  if (metadata !== null && typeof metadata === "object" && !Array.isArray(metadata)) {
    delete (metadata as Record<string, unknown>)[STORED_SENDER_ADDRESS];
  }
  const attachments = metadata !== null && typeof metadata === "object" &&
      Object.hasOwn(metadata, "attachments")
    ? (metadata as { attachments: unknown }).attachments
    : [];
  return Response.json({
    ...messageSummary(row),
    attachments,
    metadata,
    links: messageLinks(id, row.direction === "outbound"),
    request_id: requestId,
  });
}

export async function getArchive(env: Env, user: Principal, id: string): Promise<Response> {
  const db = env.MAIL_DB;
  const row = await visibleMessage(db, user, id, "id,r2_key").first<ArchiveRow>();
  if (row === null) throw AppError.notFound();
  const object = await env.MAIL_BODIES.get(row.r2_key);
  if (object === null || !object.body) throw AppError.notFound();
  try {
    // A lease, profile, or delivery can disappear while the object fetch is in flight.
    const witness = await visibleMessage(db, user, id, "1 AS visible").first<{ visible: number }>();
    if (witness === null) throw AppError.notFound();
    return new Response(object.body, {
      headers: {
        "Content-Type": "application/zip",
        "Content-Disposition": `attachment; filename="${row.id}.zip"`,
      },
    });
  } catch (error) {
    await object.body.cancel().catch(() => {});
    throw error;
  }
}

export async function markMessage(
  request: Request,
  env: Env,
  user: Principal,
  id: string,
  requestId: string,
): Promise<Response> {
  const input = await jsonBody(request);
  if (typeof input !== "object" || input === null || !("read" in input) || typeof input.read !== "boolean") {
    throw AppError.bad("invalid_json");
  }
  const db = env.MAIL_DB;
  const row = await visibleMessage(db, user, id, "address,is_read")
    .first<Pick<SummaryRow, "address" | "is_read">>();
  if (row === null) throw AppError.notFound();
  if (user.profile) await authorizedAddress(db, user, row.address, true);
  const read = Number(input.read);
  // No-op marks deliberately leave the search generation unchanged.
  if (row.is_read !== read) {
    const changed = await db.prepare(`UPDATE messages SET is_read=?1
      WHERE id=?2 AND owner_iss=?3 AND owner_sub=?4 AND deleted_at IS NULL AND is_read!=?1
        AND ${messageWriteFilter(user, "messages")} RETURNING id`)
      .bind(read, id, user.iss, user.sub).first<{ id: string }>();
    if (changed === null) throw AppError.conflict("mailbox_lease_required");
  }
  return getMessage(env, user, id, requestId);
}

export async function deleteMessage(env: Env, user: Principal, id: string): Promise<Response> {
  // The tombstone must also match accepted deliveries still hidden from ordinary reads.
  const deleted = await env.MAIL_DB.prepare(`UPDATE messages SET deleted_at=?1
    WHERE id=?2 AND owner_iss=?3 AND owner_sub=?4 AND deleted_at IS NULL
      AND ${messageWriteFilter(user, "messages")} RETURNING id`)
    .bind(Date.now(), id, user.iss, user.sub).first<{ id: string }>();
  if (deleted === null) throw AppError.notFound();
  return new Response(null, { status: 204 });
}
