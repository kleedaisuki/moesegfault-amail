import {validAddress, type Draft} from "./archive";
import {AppError, hex} from "./common";
import {encoder} from "./zip";

function validMessageId(id: string): boolean {
  return encoder.encode(id).length <= 512 && id.startsWith("<") && id.endsWith(">") &&
    id.includes("@") && !/[\x00-\x1f\x7f\p{White_Space}]/u.test(id);
}

function validSenderName(name: string): boolean {
  return /\P{White_Space}/u.test(name) && encoder.encode(name).length <= 512 &&
    !/[\p{Cc}\p{Zl}\p{Zp}]/u.test(name);
}

export function validateDraft(draft: Draft): void {
  const m = draft.manifest;
  const destinations = [...m.to, ...m.cc, ...m.bcc];
  if (!validAddress(m.from) || m.to.length === 0 || destinations.length > 50 || !destinations.every(validAddress) ||
      (m.reply_to !== null && !validAddress(m.reply_to)) || /[\r\n]/.test(m.subject) || draft.assets.length > 32 ||
      (m.in_reply_to !== null && !validMessageId(m.in_reply_to)) || m.references.length > 100 ||
      !m.references.every(validMessageId)) throw AppError.bad("invalid_mail_fields");
  if (m.from_name !== null && !validSenderName(m.from_name)) throw AppError.bad("invalid_from_name");
  const size = encoder.encode(draft.text).length + encoder.encode(draft.html ?? "").length +
    draft.assets.reduce((total, [, asset]) => total + Math.ceil(asset.length / 3) * 4, 0);
  if (size > 4_000_000) throw AppError.bad("message_too_large");
}

export function recipients(draft: Draft): string[] {
  const {to, cc, bcc} = draft.manifest;
  return [...to, ...cc, ...bcc];
}

export const envelope = (draft: Draft): string[] => recipients(draft).map(address => address.toLowerCase());
export const sha256 = async (data: Uint8Array): Promise<string> => {
  const bytes = data.buffer instanceof ArrayBuffer ? data as Uint8Array<ArrayBuffer> : new Uint8Array(data);
  return hex(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)));
};

export function outboundMetadata(draft: Draft, providerId: string) {
  const {in_reply_to, reply_to, references, cc, bcc, from_name} = draft.manifest;
  const attachments = draft.assets.map(([asset]) => asset);
  return {
    message_id: providerId, provider_id: providerId, in_reply_to, reply_to, references,
    ...(from_name === null ? {} : {from_name}),
    content_type: draft.html === null ? "text/plain" : "multipart/alternative",
    cc, bcc, envelope_recipients: recipients(draft),
    attachment_name: attachments.flatMap(asset => asset.filename ?? []).join(" "), attachments,
  };
}

export async function sendProvider(binding: SendEmail, draft: Draft): Promise<string> {
  const m = draft.manifest;
  const attachments = draft.assets.map(([meta, content]): EmailAttachment => {
    const file = {filename: meta.filename ?? meta.path.split("/").at(-1) ?? "asset", type: meta.content_type, content};
    return meta.disposition === "inline" ? {...file, disposition: "inline", contentId: meta.cid ?? ""} :
      {...file, disposition: "attachment"};
  });
  const headers: Record<string, string> = {};
  if (m.in_reply_to !== null) headers["In-Reply-To"] = m.in_reply_to;
  if (m.references.length > 0) headers.References = m.references.join(" ");
  const result = await binding.send({
    from: m.from_name === null ? m.from : {email: m.from, name: m.from_name},
    to: m.to, subject: m.subject, text: draft.text,
    ...(m.cc.length ? {cc: m.cc} : {}), ...(m.bcc.length ? {bcc: m.bcc} : {}),
    ...(m.reply_to === null ? {} : {replyTo: m.reply_to}),
    ...(draft.html === null ? {} : {html: draft.html}),
    ...(attachments.length ? {attachments} : {}), ...(Object.keys(headers).length ? {headers} : {}),
  });
  return result.messageId;
}
