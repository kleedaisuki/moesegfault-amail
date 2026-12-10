import { canonicalSenderAddress, STORED_SENDER_ADDRESS } from "./inbound-address";
import { inboundArchive } from "./archive";
import { AppError, iso, utf8, type Env, type MailDatabase, type Principal, type Trace } from "./common";
import { markStorageIndexed, reserveStorage, textParts } from "./send-storage";
import { trackReservation } from "./tmpaddr";

const maxMimeBytes = 25 * 1024 * 1024;
type InboundPhase = "d1_read" | "d1_write" | "r2_write";

interface OwnerRow {
  owner_iss: string;
  owner_sub: string;
  generation: string;
}

function checkIngress(request: Request, expected: string | undefined) {
  if (expected === undefined) throw new AppError(503, "service_unavailable");
  const provided = utf8.encode(request.headers.get("x-amail-ingress-secret") ?? "");
  const secret = utf8.encode(expected);
  if (provided.length < 32 || provided.length !== secret.length ||
      !crypto.subtle.timingSafeEqual(provided, secret)) {
    throw new AppError(403, "forbidden");
  }
}

async function measured<T>(trace: Trace, requestId: string, phase: InboundPhase, submit: () => Promise<T>): Promise<T> {
  const start = Date.now();
  let success = false;
  try {
    const result = await submit();
    success = true;
    return result;
  } finally {
    trace.phase(requestId, phase, success, Math.max(0, Date.now() - start));
  }
}

async function storeText(db: MailDatabase, id: string, text: string): Promise<string> {
  if (text.length > Math.floor(maxMimeBytes / 3) && utf8.encode(text).length > maxMimeBytes) {
    throw AppError.bad("body_too_large");
  }
  const parts = textParts(text);
  for (let index = 1; index < parts.length; index++) {
    await db.prepare("INSERT OR REPLACE INTO message_text_chunks(message_id,chunk_index,body) VALUES(?1,?2,?3)")
      .bind(id, index, parts[index]).run();
  }
  return parts[0] ?? "";
}

export async function handleInbound(request: Request, env: Env, requestId: string, trace: Trace): Promise<Response> {
  checkIngress(request, env.INGRESS_SECRET);
  trace.acceptParent(request.headers.get("traceparent"));
  trace.operation("inbound");
  const address = (request.headers.get("x-amail-envelope-to") ?? "").replace(/[A-Z]/g, (char) => char.toLowerCase());
  const raw = new Uint8Array(await request.arrayBuffer());
  trace.measuredRequestBytes(raw.byteLength);
  if (raw.byteLength === 0 || raw.byteLength > maxMimeBytes) throw AppError.bad("inbound_size");

  const db = env.MAIL_DB;
  const owner = await measured(trace, requestId, "d1_read", () => db.prepare(`SELECT owner_iss,owner_sub,generation
    FROM addresses WHERE address=?1 AND state='active'
      AND (expires_at IS NULL OR expires_at>CAST(unixepoch('subsec')*1000 AS INTEGER))`)
    .bind(address).first<OwnerRow>());
  if (owner === null) throw AppError.notFound();

  const id = crypto.randomUUID();
  const receivedAt = Date.now();
  let message: Awaited<ReturnType<typeof inboundArchive>>;
  try {
    message = await inboundArchive(raw, id, iso(receivedAt));
  } catch {
    throw AppError.bad("invalid_mime");
  }
  const archiveBytes = message.archive.byteLength;
  if (archiveBytes > maxMimeBytes) throw AppError.bad("archive_size");

  const user: Principal = { iss: owner.owner_iss, sub: owner.owner_sub, enrollment_fence: false };
  const wanted = raw.byteLength + archiveBytes;
  await reserveStorage(db, id, user, wanted);
  await trackReservation(db, id, address, owner.generation);

  const rawKey = `raw/${id}.eml`;
  const archiveKey = `messages/${id}.zip`;
  const bucket = env.MAIL_BODIES;
  await measured(trace, requestId, "r2_write", () => bucket.put(rawKey, raw));
  await measured(trace, requestId, "r2_write", () => bucket.put(archiveKey, message.archive));

  try {
    await trackReservation(db, id, address, owner.generation);
  } catch (error) {
    // An expired temporary generation cannot publish an archive left in flight.
    await bucket.delete(archiveKey);
    await bucket.delete(rawKey);
    throw error;
  }

  const text = await storeText(db, id, message.bodyText);
  await measured(trace, requestId, "d1_write", () => db.prepare(`INSERT INTO messages(
    id,address,owner_iss,owner_sub,direction,sender,recipients_json,subject,body_text,metadata_json,
    received_at,is_read,has_html,has_text,attachment_count,r2_key,size_bytes,storage_bytes,
    embedding_json,embedding_model,embedding_dimensions,mailbox_generation)
    VALUES(?1,?2,?3,?4,'inbound',?5,?6,?7,?8,?9,?10,0,?11,?12,?13,?14,?15,?16,NULL,NULL,NULL,?17)`)
    .bind(id, address, user.iss, user.sub, message.sender, JSON.stringify(message.to), message.subject, text,
      JSON.stringify({ ...message.metadata, [STORED_SENDER_ADDRESS]: canonicalSenderAddress(message.sender) }), receivedAt, Number(message.hasHtml), Number(message.hasText),
      message.metadata.attachments?.length ?? 0, archiveKey, archiveBytes, wanted, owner.generation).run());

  try {
    await markStorageIndexed(db, id);
  } catch {
    trace.warning(requestId, "storage_ledger_state_deferred");
  }
  return Response.json({ id, request_id: requestId }, { status: 201 });
}
