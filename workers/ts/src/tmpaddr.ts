import { AppError, type Env, type MailDatabase } from "./common";
import { asciiLowerCase, validRoutingAddress } from "./address-format";

export const TEMPORARY_LIFETIME_MS = 6 * 60 * 60_000;
export const TEMPORARY_COOLDOWN_MS = 60 * 60_000;
export type AddressKind = "mail" | "tmpaddr";

type Registration = { kind: AddressKind; generation: string; expires_at: number | null };
export type AddressMaintenanceTurn = {
  admit?: () => void;
  ensureRemaining?: (statements: number) => void;
  routingDeadline?: number;
  note?: (code: "address_batch_full" | "committed_route_disabled" | "provisioning_route_disabled") => void;
  isDeferred?: (error: unknown) => boolean;
  isDatabaseDeferred?: (error: unknown) => boolean;
};

export function addressRegistration(kind: string): Registration {
  if (kind === "mail") return { kind, generation: "", expires_at: null };
  if (kind === "tmpaddr") {
    return { kind, generation: crypto.randomUUID(), expires_at: Date.now() + TEMPORARY_LIFETIME_MS };
  }
  throw AppError.bad("invalid_address_kind");
}

export function addressDomain(env: Env, kind: AddressKind): string {
  const domain = kind === "mail" ? env.MAIL_DOMAIN :
    env.MAIL_TMP_DOMAIN ?? (env.IDENTITY_ISSUER === "https://identity.moesegfault.dev" ? "tmpaddr.moesegfault.dev" : undefined);
  if (kind === "mail" && domain == null) throw new AppError(503, "service_unavailable");
  if (typeof domain !== "string" || !validRoutingAddress(`probe@${domain}`) || domain !== asciiLowerCase(domain)) {
    throw new AppError(503, "tmpaddr_unconfigured");
  }
  return domain;
}

export async function prepareRegistration(db: MailDatabase, address: string): Promise<void> {
  await db.prepare("DELETE FROM addresses WHERE address=?1 AND kind='tmpaddr' AND state='retired' AND cf_rule_id IS NULL AND needs_reconcile=0 AND purged_at IS NOT NULL AND cooldown_until<=?2 AND NOT EXISTS(SELECT 1 FROM messages m WHERE m.address=addresses.address) AND NOT EXISTS(SELECT 1 FROM send_requests s WHERE s.mailbox_address=addresses.address AND s.mailbox_generation=addresses.generation AND s.content_purged_at IS NULL) AND NOT EXISTS(SELECT 1 FROM storage_reservations r WHERE r.mailbox_address=addresses.address AND r.mailbox_generation=addresses.generation)")
    .bind(address, Date.now()).run();
}

export async function expireTemporaryAddresses(db: MailDatabase): Promise<void> {
  await db.prepare("UPDATE addresses SET state='deleting',needs_reconcile=1,next_reconcile_at=-1 WHERE address IN (SELECT address FROM addresses WHERE kind='tmpaddr' AND released_at IS NULL AND expires_at<=?1 ORDER BY expires_at LIMIT 30)")
    .bind(Date.now()).run();
}

export function temporaryMessageFilter(alias: string): string {
  return `NOT EXISTS(SELECT 1 FROM addresses ta WHERE ta.address=${alias}.address AND ta.kind='tmpaddr' AND (ta.generation!=${alias}.mailbox_generation OR ta.released_at IS NOT NULL OR ta.expires_at<=CAST(unixepoch('subsec')*1000 AS INTEGER) OR ta.state!='active'))`;
}

// R2 deletion comes before SQL destruction. Retain submission commitments and late-write tombstones.
export async function purgeTemporaryAddresses(env: Env, db = env.MAIL_DB, turn: AddressMaintenanceTurn = {}): Promise<void> {
  const { results } = await db.prepare("SELECT m.id,m.r2_key FROM messages m JOIN addresses a ON a.address=m.address AND a.generation=m.mailbox_generation WHERE a.kind='tmpaddr' AND a.released_at IS NOT NULL UNION SELECT s.message_id AS id,'messages/'||s.message_id||'.zip' AS r2_key FROM send_requests s JOIN addresses a ON a.address=s.mailbox_address AND a.generation=s.mailbox_generation WHERE a.kind='tmpaddr' AND a.released_at IS NOT NULL AND s.content_purged_at IS NULL AND s.message_id IS NOT NULL UNION SELECT r.id,'messages/'||r.id||'.zip' AS r2_key FROM storage_reservations r JOIN addresses a ON a.address=r.mailbox_address AND a.generation=r.mailbox_generation WHERE a.kind='tmpaddr' AND a.released_at IS NOT NULL AND (r.tmpaddr_purged_at IS NULL OR a.released_at<=CAST(unixepoch('subsec')*1000 AS INTEGER)-3600000) LIMIT 6")
    .all<{ id: string; r2_key: string }>();
  for (const { id, r2_key } of results) {
    turn.admit?.();
    turn.ensureRemaining?.(7);
    await env.MAIL_BODIES.delete(r2_key);
    await env.MAIL_BODIES.delete(`raw/${id}.eml`);
    await db.batch([
      db.prepare("UPDATE send_requests SET content_purged_at=?2,sender=NULL,envelope_json=NULL,index_projection_token=NULL,index_projection_lease_until=0 WHERE message_id=?1 AND mailbox_generation!=''").bind(id, Date.now()),
      db.prepare("DELETE FROM provider_events WHERE local_message_id=?1").bind(id),
      db.prepare("DELETE FROM recipient_outcomes WHERE local_message_id=?1").bind(id),
      db.prepare("DELETE FROM message_text_chunks WHERE message_id=?1").bind(id),
      db.prepare("DELETE FROM messages WHERE id=?1 AND mailbox_generation!=''").bind(id),
      db.prepare("UPDATE storage_reservations SET tmpaddr_purged_at=?2 WHERE id=?1").bind(id, Date.now()),
      db.prepare("DELETE FROM storage_reservations WHERE id=?1 AND EXISTS(SELECT 1 FROM addresses a WHERE a.address=storage_reservations.mailbox_address AND a.generation=storage_reservations.mailbox_generation AND a.released_at<=?2)").bind(id, Date.now() - TEMPORARY_COOLDOWN_MS),
    ]);
  }
  turn.ensureRemaining?.(2);
  await db.prepare("UPDATE send_requests SET content_purged_at=?1,sender=NULL,envelope_json=NULL WHERE content_purged_at IS NULL AND message_id IS NULL AND EXISTS(SELECT 1 FROM addresses a WHERE a.address=send_requests.mailbox_address AND a.generation=send_requests.mailbox_generation AND a.kind='tmpaddr' AND a.released_at IS NOT NULL)")
    .bind(Date.now()).run();
  await db.prepare("UPDATE addresses SET purged_at=?1 WHERE kind='tmpaddr' AND released_at IS NOT NULL AND purged_at IS NULL AND NOT EXISTS(SELECT 1 FROM messages m WHERE m.address=addresses.address) AND NOT EXISTS(SELECT 1 FROM send_requests s WHERE s.mailbox_address=addresses.address AND s.mailbox_generation=addresses.generation AND s.content_purged_at IS NULL) AND NOT EXISTS(SELECT 1 FROM storage_reservations r WHERE r.mailbox_address=addresses.address AND r.mailbox_generation=addresses.generation)")
    .bind(Date.now()).run();
}

export async function trackReservation(db: MailDatabase, id: string, address: string, generation: string): Promise<void> {
  if (generation === "") return;
  const row = await db.prepare("UPDATE storage_reservations SET mailbox_address=?2,mailbox_generation=?3 WHERE id=?1 AND EXISTS(SELECT 1 FROM addresses a WHERE a.address=?2 AND a.generation=?3 AND a.owner_iss=storage_reservations.owner_iss AND a.owner_sub=storage_reservations.owner_sub AND a.kind='tmpaddr' AND a.state='active' AND a.released_at IS NULL AND a.expires_at>?4) RETURNING id")
    .bind(id, address, generation, Date.now()).first();
  if (!row) throw AppError.conflict("mailbox_generation_expired");
}
