import { WorkerEntrypoint } from "cloudflare:workers";
import { asciiLower, requiredString, utf8Length } from "./email-envelope";
import { queueJson } from "./queue-json";

interface Env {
  MAIL_DB: D1Database;
  CF_ACCOUNT_ID: string;
  CF_ZONE_ID: string;
  MAIL_DOMAIN: string;
  MAIL_TMP_DOMAIN?: string;
}

interface Attribution {
  owner_iss: string;
  owner_sub: string;
  local_message_id: string;
  request_id: string | null;
  sender: string | null;
  envelope_json: string | null;
  expired: number;
}

const kinds = new Map([
  ["cf.email.sending.message.deferred", "deferred"],
  ["cf.email.sending.message.delivered", "delivered"],
  ["cf.email.sending.message.bounced", "bounced"],
  ["cf.email.sending.message.failed", "failed"],
  ["cf.email.sending.message.rejected", "rejected"],
  ["cf.email.sending.message.complained", "complained"],
]);

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) invalid();
  return value as Record<string, unknown>;
}

function invalid(): never {
  throw new Error("lifecycle event invalid");
}

function date(value: unknown): number {
  if (typeof value !== "string") return invalid();
  const match = /^(\d{4})-(\d{2})-(\d{2})[Tt ](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?([Zz]|[+\-−]\d{2}:\d{2})$/.exec(value);
  if (!match || match[0] !== value) return invalid();
  const [, y, mo, d, h, mi, s, zone] = match;
  const [year, month, day, hour, minute, second] = [y, mo, d, h, mi, s].map(Number);
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  if (month < 1 || month > 12 || day < 1 || day > days[month - 1]
      || hour > 23 || minute > 59 || second > 60) return invalid();
  const offset = zone.toUpperCase() === "Z" ? 0 : Number(zone.slice(1, 3)) * 60 + Number(zone.slice(4));
  if (offset >= 24 * 60 || (offset !== 0 && Number(zone.slice(4)) > 59)) return invalid();
  const utc = new Date(0);
  utc.setUTCFullYear(year, month - 1, day);
  utc.setUTCHours(hour, minute, Math.min(59, second));
  return utc.valueOf() / 1000 - offset * 60 * (zone.startsWith("+") ? 1 : -1);
}

interface SendingEvent {
  kind: string;
  eventId: string;
  messageId: string;
  sender: string;
  recipient: string;
  occurred: number;
}

function normalize(value: unknown, env: Env): SendingEvent {
  const event = record(value);
  const source = record(event.source);
  const payload = record(event.payload);
  const metadata = record(event.metadata);
  const kind = typeof event.type === "string" ? kinds.get(event.type) : undefined;
  const { eventId, messageId, sender, recipient } = payload;
  const domain = requiredString(env.MAIL_DOMAIN);
  const account = requiredString(env.CF_ACCOUNT_ID);
  const zone = requiredString(env.CF_ZONE_ID);
  if (!kind || source.type !== "email.sending" || source.zoneId !== zone
      || typeof source.domain !== "string"
      || (source.domain !== domain && source.domain !== env.MAIL_TMP_DOMAIN)
      || metadata.accountId !== account || metadata.eventSchemaVersion !== 1
      || typeof eventId !== "string" || !eventId || utf8Length(eventId) > 128
      || typeof messageId !== "string" || !messageId || utf8Length(messageId) > 256
      || typeof sender !== "string" || !sender.includes("@") || utf8Length(sender) > 320
      || typeof recipient !== "string" || !recipient.includes("@") || utf8Length(recipient) > 320) {
    return invalid();
  }
  return { kind, eventId, messageId, sender: asciiLower(sender),
    recipient: asciiLower(recipient), occurred: date(metadata.eventTimestamp) };
}

const expiredMailbox = `EXISTS(SELECT 1 FROM addresses a WHERE a.address=s.mailbox_address
  AND a.kind='tmpaddr' AND (a.generation!=s.mailbox_generation OR a.released_at IS NOT NULL
  OR a.expires_at<=CAST(unixepoch('subsec')*1000 AS INTEGER) OR a.state!='active'))`;

const lookup = `SELECT s.owner_iss,s.owner_sub,s.message_id AS local_message_id,s.request_id,
  s.sender,s.envelope_json,CASE WHEN s.content_purged_at IS NOT NULL OR ${expiredMailbox}
  THEN 1 ELSE 0 END AS expired FROM send_requests s WHERE s.provider_id=?1
  AND s.state IN ('accepted','sent') AND s.message_id IS NOT NULL LIMIT 2`;

const insert = `INSERT OR IGNORE INTO provider_events(event_id,provider_id,local_message_id,
  owner_iss,owner_sub,recipient,kind,occurred_at,received_at)
  SELECT ?1,?2,?3,?4,?5,?6,?7,?8,?9 WHERE EXISTS(SELECT 1 FROM send_requests s WHERE
  s.provider_id=?2 AND s.message_id=?3 AND s.owner_iss=?4 AND s.owner_sub=?5
  AND s.content_purged_at IS NULL AND NOT ${expiredMailbox})`;

async function process(value: unknown, env: Env): Promise<void> {
  const event = normalize(value, env);
  const rows = await env.MAIL_DB.prepare(lookup).bind(event.messageId).all<Attribution>();
  if (rows.results.length !== 1) throw new Error("lifecycle attribution unavailable");
  const row = rows.results[0];
  if (row.expired !== 0) return;
  if (row.sender === null || row.envelope_json === null) {
    throw new Error("lifecycle attribution unavailable");
  }
  const envelope: unknown = JSON.parse(row.envelope_json);
  if (asciiLower(row.sender) !== event.sender || !Array.isArray(envelope)
    || !envelope.every((recipient) => typeof recipient === "string")
    || !envelope.some((recipient) => asciiLower(recipient) === event.recipient)) {
    throw new Error("lifecycle envelope mismatch");
  }
  // Repeat the lifetime guard in the INSERT: deletion or expiry can race with lookup.
  const result = await env.MAIL_DB.prepare(insert).bind(
    event.eventId, event.messageId, row.local_message_id, row.owner_iss, row.owner_sub,
    event.recipient, event.kind, event.occurred, Math.trunc(Date.now() / 1000),
  ).run();
  if ((result.meta.changes ?? 0) !== 0) {
    console.log(`amail lifecycle kind=${event.kind} request_id=${row.request_id ?? "legacy"}`);
  }
}

export default class MailEvents extends WorkerEntrypoint<Env> {
  async queue(batch: MessageBatch): Promise<void> {
    const env = this.env;
    let messages;
    try {
      messages = batch.messages.map((message) => ({ message, body: queueJson(message.body) }));
    } catch {
      console.warn("amail lifecycle batch could not be decoded");
      batch.retryAll();
      return;
    }
    for (const { message, body } of messages) {
      try {
        await process(body, env);
        message.ack();
      } catch {
        console.warn("amail lifecycle event requires retry");
        message.retry();
      }
    }
  }
}
