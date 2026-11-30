import {AppError, type MailDatabase, type Principal} from "./common";
import {ensureAccount} from "./resource";
import {decodeUtf8, encoder} from "./zip";

export function textParts(text: string): string[] {
  const utf8 = encoder.encode(text);
  if (utf8.length <= 60_000) return [text];
  const parts = [];
  for (let start = 0; start < utf8.length;) {
    let end = Math.min(utf8.length, start + 60_000);
    while ((utf8[end] & 0xc0) === 0x80) end--;
    parts.push(decodeUtf8(utf8.subarray(start, end)));
    start = end;
  }
  return parts;
}

export async function reserveStorage(db: MailDatabase, id: string, user: Principal, bytes: number): Promise<void> {
  if (bytes < 0) throw AppError.bad("invalid_storage_bytes");
  await ensureAccount(db, user);
  try {
    await db.prepare(`INSERT OR IGNORE INTO storage_reservations(id,owner_iss,owner_sub,bytes,state,created_at)
      VALUES(?1,?2,?3,?4,'reserved',?5)`).bind(id, user.iss, user.sub, bytes, Date.now()).run();
  } catch (error) {
    const reason = String(error);
    if (reason.includes("resource_budget_exceeded")) throw new AppError(429, "resource_budget_exceeded");
    if (reason.includes("mailbox_full")) throw new AppError(429, "mailbox_full");
    throw error;
  }
  const row = await db.prepare(`SELECT owner_iss,owner_sub,bytes FROM storage_reservations WHERE id=?1`)
    .bind(id).first<{owner_iss: string; owner_sub: string; bytes: number}>();
  if (!row) throw new AppError(503, "storage_reservation_missing");
  if (row.owner_iss !== user.iss || row.owner_sub !== user.sub || row.bytes !== bytes) {
    throw AppError.conflict("storage_reservation_conflict");
  }
}

export async function markStorageIndexed(db: MailDatabase, id: string): Promise<void> {
  await db.prepare("UPDATE storage_reservations SET state='indexed' WHERE id=?1").bind(id).run();
}

export async function reserveWindowQuota(db: MailDatabase, kind: string, iss: string, sub: string, units: number, limit: number, interval: number): Promise<void> {
  if (units < 0 || units > limit) throw new AppError(429, "quota_exhausted");
  const result = await db.prepare(`INSERT INTO daily_usage(kind,owner_iss,owner_sub,day,used) VALUES(?1,?2,?3,?4,?5)
    ON CONFLICT(kind,owner_iss,owner_sub,day) DO UPDATE SET used=used+excluded.used WHERE used+excluded.used<=?6`)
    .bind(kind, iss, sub, Math.trunc(Date.now() / interval), units, limit).run();
  if (result.meta.changes !== 1) throw new AppError(429, "quota_exhausted");
}
