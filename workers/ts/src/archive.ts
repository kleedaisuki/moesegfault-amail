import {parse as parseToml, stringify as stringifyToml} from "smol-toml";
import {addressParser} from "postal-mime";
import {validRoutingAddress as validAddress} from "./address-format";
import {htmlToText, sanitizeHtml} from "./mail-html";
import {header, mimeBody, mimeText, readMime, type MimePart} from "./mime";
import {decodeUtf8, encoder, readDraftZip, validPath, writeZip} from "./zip";

export {MAX_ZIP} from "./zip";
export {validAddress};
export interface AssetMeta {
  path: string;
  content_type: string;
  disposition: "attachment" | "inline";
  cid: string | null;
  filename: string | null;
}
export interface SendManifest {
  version: 1;
  from: string;
  to: string[];
  cc: string[];
  bcc: string[];
  subject: string;
  reply_to: string | null;
  in_reply_to: string | null;
  references: string[];
  assets: AssetMeta[];
}
export interface Draft {
  manifest: SendManifest;
  text: string;
  html: string | null;
  assets: Array<[AssetMeta, Uint8Array<ArrayBuffer>]>;
}

function record(value: unknown, fields: readonly string[]): Record<string, unknown> {
  if (typeof value !== "object" || !value || Array.isArray(value) ||
      Object.keys(value).some(key => !fields.includes(key))) throw new Error("manifest_schema");
  return value as Record<string, unknown>;
}
function string(value: unknown): string {
  if (typeof value !== "string") throw new Error("manifest_schema");
  return value;
}
function optionalString(value: unknown): string | null {
  return value === undefined ? null : string(value);
}
function array(value: unknown): unknown[] {
  if (!Array.isArray(value)) throw new Error("manifest_schema");
  return value;
}
function optionalArray(value: unknown): unknown[] {
  return value === undefined ? [] : array(value);
}

function parseAsset(value: unknown): AssetMeta {
  const asset = record(value, ["path", "content_type", "disposition", "cid", "filename"]);
  const disposition = string(asset.disposition);
  if (disposition !== "inline" && disposition !== "attachment") throw new Error("asset_manifest");
  return {
    path: string(asset.path),
    content_type: string(asset.content_type),
    disposition,
    cid: optionalString(asset.cid),
    filename: optionalString(asset.filename)
  };
}

function parseManifest(bytes: Uint8Array): SendManifest {
  const m = record(parseToml(decodeUtf8(bytes), {integersAsBigInt: true}),
    ["version", "from", "to", "cc", "bcc", "subject", "reply_to", "in_reply_to", "references", "assets"]);
  const subject = string(m.subject);
  if (m.version !== 1n || !subject.trim() || encoder.encode(subject).length > 998) {
    throw new Error("manifest_invalid");
  }
  return {
    version: 1, from: string(m.from), to: array(m.to).map(string),
    cc: optionalArray(m.cc).map(string), bcc: optionalArray(m.bcc).map(string), subject,
    reply_to: optionalString(m.reply_to), in_reply_to: optionalString(m.in_reply_to),
    references: optionalArray(m.references).map(string), assets: optionalArray(m.assets).map(parseAsset)
  };
}

export async function parseDraft(bytes: Uint8Array<ArrayBuffer>): Promise<Draft> {
  const files = await readDraftZip(bytes);
  const take = (name: string) => {
    const file = files.get(name);
    files.delete(name);
    return file;
  };
  const manifestBytes = take("manifest.toml");
  if (manifestBytes === undefined) throw new Error("missing_manifest");
  const manifest = parseManifest(manifestBytes);
  const plain = take("body.txt"), formatted = take("body.html");
  if (plain === undefined && formatted === undefined) throw new Error("missing_body");
  const cids = new Set<string>();
  const assets: Draft["assets"] = manifest.assets.map(asset => {
    if (!asset.path.startsWith("assets/") || !validPath(asset.path) ||
        /[\r\n]/.test(asset.content_type) || (asset.disposition === "inline" && asset.cid === null)) {
      throw new Error("asset_manifest");
    }
    if (asset.cid !== null) {
      if (!/^[a-zA-Z\d._-]+$/.test(asset.cid) || cids.has(asset.cid)) throw new Error("asset_cid");
      cids.add(asset.cid);
    }
    const data = take(asset.path);
    if (data === undefined) throw new Error("missing_asset");
    return [asset, data];
  });
  if (files.size > 0) throw new Error("unlisted_entry");
  const html = formatted === undefined ? null : sanitizeHtml(decodeUtf8(formatted));
  const text = plain === undefined ? htmlToText(html ?? "") : decodeUtf8(plain);
  return {manifest, text, html, assets};
}

function atom(value: string): boolean {
  return /^[a-zA-Z\d!#$%&'*+\-/=?^_`{|}~]+(?:\.[a-zA-Z\d!#$%&'*+\-/=?^_`{|}~]+)*$/.test(value);
}

function validRelationId(value: string): boolean {
  if (value.length > 512 || !value.startsWith("<") || !value.endsWith(">")) return false;
  const at = value.indexOf("@");
  if (at < 0 || !atom(value.slice(1, at))) return false;
  const right = value.slice(at + 1, -1);
  return right.startsWith("[") && right.endsWith("]") ? /^[\x21-\x5a\x5e-\x7e]*$/.test(right.slice(1, -1)) : atom(right);
}

function relationIds(value: string): string[] | null {
  if (value.length > 8192 || /[^\x00-\x7f]/.test(value)) return null;
  const result: string[] = [];
  for (let i = 0; i < value.length;) {
    if (value[i] === " " || value[i] === "\t") { i++; continue; }
    if (value[i] === "(") {
      let depth = 1;
      let escaped = false;
      while (++i < value.length && depth !== 0) {
        const c = value[i];
        if (c !== "\t" && (c < " " || c === "\x7f")) return null;
        if (escaped) { escaped = false; continue; }
        if (c === "\\") escaped = true;
        else if (c === "(" && ++depth > 8) return null;
        else if (c === ")") depth--;
      }
      if (depth !== 0) return null;
      continue;
    }
    let literal = false;
    let end = i;
    for (; end < value.length; end++) {
      if (value[end] === "[") literal = true;
      else if (value[end] === "]") literal = false;
      else if (value[end] === ">" && !literal) break;
    }
    const id = value.slice(i, end + 1);
    if (result.length === 100 || !validRelationId(id)) return null;
    result.push(id);
    i = end + 1;
  }
  return result.length > 0 ? result : null;
}

export function normalizedRfcMessageId(value: string): string | null {
  const ids = relationIds(value);
  return ids?.length === 1 ? ids[0] : null;
}

function singleHeader(part: MimePart, name: string, limit: number): string | undefined {
  const list = part.headers.get(name);
  return list?.length === 1 && encoder.encode(list[0]).length <= limit ? list[0] : undefined;
}

function receiptRelationHeaders(root: MimePart) {
  const headerReply = singleHeader(root, "reply-to", 998);
  const replies = headerReply === undefined ? [] : addressParser(headerReply);
  const reply = replies.length === 1 && !replies[0].group && replies[0].address && validAddress(replies[0].address)
    ? replies[0].address : null;
  const rfc = normalizedRfcMessageId(singleHeader(root, "message-id", 8192) ?? "");
  const parent = normalizedRfcMessageId(singleHeader(root, "in-reply-to", 8192) ?? "");
  const references = relationIds(singleHeader(root, "references", 8192) ?? "");
  return {
    ...(rfc === null ? {} : {rfc_message_id: rfc}), ...(parent === null ? {} : {in_reply_to: parent}),
    ...(reply === null ? {} : {reply_to: reply}), ...(references === null ? {} : {references})
  };
}

export type Metadata = {
  message_id: string;
  rfc_message_id?: string;
  reply_to?: string;
  in_reply_to?: string;
  references?: string[];
  content_type: string;
  attachment_name: string;
  attachments: AssetMeta[];
};

export interface InboundArchive {
  archive: Uint8Array<ArrayBuffer>;
  sender: string;
  subject: string;
  to: string[];
  bodyText: string;
  hasHtml: boolean;
  hasText: boolean;
  metadata: Metadata;
}

function inboundRecipients(value: string): string[] {
  // The legacy parser preserves a bare quoted local-part as the raw To field.
  if (value.startsWith('"') && /^"(?:[^"\\]|\\.)*"@(?:[a-zA-Z\d.-]+|\[[^\]]+\])[ \t]*$/.test(value)) {
    return [value];
  }
  const parsed = addressParser(value, {flatten: true});
  return parsed.some(entry => !entry.address) ? [value] : parsed.flatMap(entry => entry.address ?? []);
}

export async function inboundArchive(raw: Uint8Array<ArrayBuffer>, id: string, receivedAt: string): Promise<InboundArchive> {
  const {root, leaves} = readMime(raw);
  const sender = header(root, "from") ?? "";
  const to = inboundRecipients(header(root, "to") ?? "");
  const subject = header(root, "subject") ?? "";
  const message_id = header(root, "message-id") ?? "";
  const relations = receiptRelationHeaders(root);
  let text: string | undefined, html: string | undefined;
  const assets: Draft["assets"] = [];
  for (const part of leaves) {
    const attachment = part.disposition === "attachment" || !part.type.startsWith("text/");
    if (!attachment && part.type === "text/plain" && text === undefined) {
      text = mimeText(part);
    } else if (!attachment && part.type === "text/html" && html === undefined) {
      html = sanitizeHtml(mimeText(part));
    } else {
      if (assets.length === 32) throw new Error("too_many_attachments");
      const filename = part.params.get("filename") ?? `part-${assets.length + 1}`;
      const safe = filename.replace(/[^a-zA-Z\d._-]/gu, "_");
      const cid = header(part, "content-id")?.replace(/^<+|>+$/g, "") ?? null;
      const meta: AssetMeta = {path: `assets/${assets.length + 1}-${safe}`, content_type: part.type,
        disposition: cid === null ? "attachment" : "inline", cid, filename};
      assets.push([meta, mimeBody(part)]);
    }
  }
  if (text === undefined && html === undefined) text = "";
  const meta = assets.map(([item]) => item);
  const metadata: Metadata = {
    message_id, content_type: root.type, attachment_name: meta.map(item => item.filename ?? "").join(" "),
    attachments: meta, ...relations
  };
  const manifest = {
    version: 1, id, direction: "inbound", from: sender, to, subject, received_at: receivedAt,
    message_id, ...relations,
    assets: meta.map(({cid, filename, ...asset}) => ({...asset, ...(cid === null ? {} : {cid}), ...(filename === null ? {} : {filename})}))
  };
  const files = new Map<string, Uint8Array>();
  files.set("manifest.toml", encoder.encode(stringifyToml(manifest)));
  if (text !== undefined) files.set("body.txt", encoder.encode(text));
  if (html !== undefined) files.set("body.html", encoder.encode(html));
  for (const [asset, data] of assets) files.set(asset.path, data);
  return {archive: writeZip(files), sender, subject, to, bodyText: text ?? htmlToText(html ?? ""),
    hasHtml: html !== undefined, hasText: text !== undefined, metadata};
}
