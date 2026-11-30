import {decodeUtf8, encoder} from "./zip";

type Bytes = Uint8Array<ArrayBuffer>;
type Headers = Map<string, string[]>;

function latin1(data: Uint8Array): string {
  let decoded = "";
  for (let i = 0; i < data.length; i += 8192) decoded += String.fromCharCode(...data.subarray(i, i + 8192));
  return decoded;
}

const asciiWithReplacement = (data: Uint8Array) => latin1(data).replace(/[\x80-\xff]/g, "\uFFFD");
const aliases: Readonly<Record<string, string>> = {
  ms950: "big5", ms874: "windows-874", ms936: "gb18030", ms949: "euc-kr", tis620: "windows-874",
  euc_cn: "gb18030", euc_jp: "euc-jp", euc_kr: "euc-kr", koi8_r: "koi8-r", koi8_u: "koi8-u",
  iso8859_1: "windows-1252", iso8859_2: "iso-8859-2", iso8859_3: "iso-8859-3",
  iso8859_4: "iso-8859-4", iso8859_5: "iso-8859-5", iso8859_6: "iso-8859-6",
  iso8859_7: "iso-8859-7", iso8859_9: "windows-1254", iso2022jp: "iso-2022-jp",
  iso8859_13: "iso-8859-13", iso8859_15: "iso-8859-15", ms950_hkscs: "big5",
  "x-windows-950": "big5", "x-windows-874": "windows-874", "x-windows-949": "euc-kr",
  "csunicode11utf7": "utf-7", "unicode-1-1-utf-7": "utf-7", "x-unicode-2-0-utf-7": "utf-7",
};

function decodeCharset(bytes: Uint8Array, label: string, preserveBom: boolean): string {
  const normalized = label.trim().toLowerCase();
  const encoding = Object.hasOwn(aliases, normalized) ? aliases[normalized] : normalized;
  const replacement = /^(?:replacement|csiso2022kr|hz-gb-2312|iso-2022-cn(?:-ext)?|iso-2022-kr)$/.test(encoding);
  const native = encoding === "utf-7" || replacement ? null : new TextDecoder(encoding, {fatal: false, ignoreBOM: true});
  if (!preserveBom) {
    if (bytes[0] === 0xef && bytes[1] === 0xbb && bytes[2] === 0xbf) {
      return new TextDecoder("utf-8", {fatal: false, ignoreBOM: true}).decode(bytes.subarray(3));
    }
    if (bytes[0] === 0xfe && bytes[1] === 0xff) {
      return new TextDecoder("utf-16be", {fatal: false, ignoreBOM: true}).decode(bytes.subarray(2));
    }
    if (bytes[0] === 0xff && bytes[1] === 0xfe) {
      return new TextDecoder("utf-16le", {fatal: false, ignoreBOM: true}).decode(bytes.subarray(2));
    }
  }
  if (encoding === "utf-7") {
    const unicode = new TextDecoder("utf-16be", {fatal: false, ignoreBOM: true});
    const base64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    function completeLength(run: string): number {
      let length = run.length;
      while (length > 0) {
        const remainder = length % 4;
        const last = base64.indexOf(run[length - 1]);
        if (remainder === 0 || (remainder === 2 && last % 16 === 0) ||
            (remainder === 3 && last % 4 === 0)) return length;
        length--;
      }
      return 0;
    }
    return asciiWithReplacement(bytes).replace(/\+([A-Za-z0-9+/]*)(-)?/g, (_, run: string, end: string | undefined) => {
      if (!run) return end ? "+" : "\uFFFD";
      const length = completeLength(run);
      const decoded = Uint8Array.from(atob(run.slice(0, length)), c => c.charCodeAt(0));
      return unicode.decode(decoded) + (length === run.length ? "" : "\uFFFD");
    });
  }
  if (replacement && preserveBom) throw new RangeError("unsupported_parameter_encoding");
  return native ? native.decode(bytes) : bytes.length ? "\uFFFD" : "";
}

const leadingSpace = /^\p{White_Space}+/u;
const trailingSpace = /\p{White_Space}+$/u;
const onlySpace = /^\p{White_Space}*$/u;
const wordBoundary = /^[\p{White_Space}"()<>,]$/u;

function decodeEncodedWord(word: string): string | undefined {
  const first = word.indexOf("?");
  const second = word.indexOf("?", first + 1);
  if (first < 0 || second < 0) return;
  const charset = word.slice(0, first);
  const encoding = word.slice(first + 1, second);
  const input = word.slice(second + 1);
  try {
    if (encoding === "B" || encoding === "b") {
      const base64 = input.replace(/[\r\n]/g, "");
      if (base64.length % 4 !== 0 || !/^[A-Za-z0-9+/]*={0,2}$/.test(base64)) return;
      return decodeCharset(Uint8Array.from(atob(base64), c => c.charCodeAt(0)), charset, true);
    }
    if (encoding === "Q" || encoding === "q") {
      const spaced = input.replaceAll("_", " ");
      const body = spaced.replace(trailingSpace, "");
      const decoded = quotedPrintable(encoder.encode(body));
      if (body === spaced) return decodeCharset(decoded, charset, true);
      // Quoted-printable body decoding discards trailing space; a word does not.
      const tail = encoder.encode(spaced.slice(body.length));
      const bytes = new Uint8Array(decoded.length + tail.length);
      bytes.set(decoded);
      bytes.set(tail, decoded.length);
      return decodeCharset(bytes, charset, true);
    }
  } catch {
    // An unrecognized charset or transfer encoding leaves the entire word literal.
  }
}

function boundaryReader(line: string): (at: number, delta: number) => boolean {
  if (!/[^\x00-\x7f]/.test(line)) {
    return (at, delta) => line[at + delta] === undefined || wordBoundary.test(line[at + delta]);
  }
  // mailparse 0.16.1 looks up a scalar using the marker's UTF-8 byte offset.
  // Both callers advance monotonically; keep the two offset spaces in step
  // without rescanning or allocating a separate index for each position.
  let atUtf16 = 0, bytes = 0, atScalar = 0, count = 0;
  return (at, delta) => {
    while (atUtf16 < at) {
      const point = line.codePointAt(atUtf16)!;
      atUtf16 += point < 0x10000 ? 1 : 2;
      bytes += point < 0x80 ? 1 : point < 0x800 ? 2 : point < 0x10000 ? 3 : 4;
    }
    const target = bytes + delta;
    if (target < 0) return true;
    while (count < target && atScalar < line.length) {
      atScalar += line.codePointAt(atScalar)! < 0x10000 ? 1 : 2;
      count++;
    }
    if (atScalar >= line.length) return true;
    return wordBoundary.test(String.fromCodePoint(line.codePointAt(atScalar)!));
  };
}

type HeaderPiece = "text" | "word" | "space" | "fold";

function scanHeaderLine(line: string, emit: (kind: HeaderPiece, content: string) => void): void {
  const plain = (content: string): void => emit(onlySpace.test(content) ? "space" : "text", content);
  let cursor = 0;
  let open = line.indexOf("=?");
  if (open < 0) { plain(line); return; }
  const beginsWord = boundaryReader(line), endsWord = boundaryReader(line);
  let hasClosingMarker = true;
  while (open >= 0) {
    if (!beginsWord(open, -1)) {
      emit("text", line.slice(cursor, open + 2));
      cursor = open + 2;
    } else {
      plain(line.slice(cursor, open));
      let close = hasClosingMarker ? line.indexOf("?=", open + 2) : -1;
      while (close >= 0 && !endsWord(close + 2, 0)) close = line.indexOf("?=", close + 2);
      if (close < 0) {
        hasClosingMarker = false;
        emit("text", "=?");
        cursor = open + 2;
      } else {
        const word = decodeEncodedWord(line.slice(open + 2, close));
        cursor = close + 2;
        if (word === undefined) emit("text", line.slice(open, cursor));
        else emit("word", word);
      }
    }
    open = line.indexOf("=?", cursor);
  }
  plain(line.slice(cursor));
}

function headerValue(bytes: Uint8Array): string {
  let value: string;
  try { value = decodeUtf8(bytes); } catch { value = latin1(bytes); }
  const encoded = value.includes("=?");
  if (!encoded && !value.includes("\n")) return value.replace(leadingSpace, "");
  const lines = value.split(/\r?\n/);
  if (value.endsWith("\n")) lines.pop(); // Rust lines do not expose the final separator as a line.
  if (!encoded) return lines.map(line => line.replace(leadingSpace, "")).join(" ");
  let result = "", pending = "";
  let previous: HeaderPiece | undefined;
  function emit(kind: HeaderPiece, content: string): void {
    if (kind === "word") {
      result += content;
      previous = kind;
    } else if (kind === "text") {
      result += (previous === "space" || previous === "fold" ? pending : "") + content;
      previous = undefined;
    } else if (kind === "fold" && (previous === "space" || previous === "word")) {
      pending = (previous === "space" ? pending : "") + " ";
      previous = kind;
    } else if (kind === "space" && previous === "word") {
      pending = content;
      previous = kind;
    } else {
      result += content;
      previous = undefined;
    }
  }
  for (let i = 0; i < lines.length; i++) {
    if (i > 0) emit("fold", " ");
    scanHeaderLine(lines[i].replace(leadingSpace, ""), emit);
  }
  return result;
}

export type MimePart = {
  headers: Headers;
  type: string;
  charset: string;
  disposition: string;
  params: Map<string, string>;
  body: Bytes;
};

export function header(part: MimePart, field: string): string | undefined {
  return part.headers.get(field)?.[0];
}

function headerEnd(bytes: Uint8Array, at: number): number {
  const lf = bytes.indexOf(10, at);
  return lf < 0 ? bytes.length : lf;
}

function readHeaders(bytes: Bytes): {headers: Headers; start: number} {
  const headers: Headers = new Map();
  let at = 0;
  while (at < bytes.length) {
    if (bytes[at] === 10) return {headers, start: at + 1};
    if (bytes[at] === 13) {
      if (bytes[at + 1] !== 10) throw new Error("invalid_mime");
      return {headers, start: at + 2};
    }
    if (bytes[at] === 32) throw new Error("invalid_mime");
    let lf = headerEnd(bytes, at);
    const colonOffset = bytes.subarray(at, lf).indexOf(58);
    if (colonOffset < 0) {
      at = lf + 1;
      continue;
    }
    const colon = at + colonOffset;
    const key = latin1(bytes.subarray(at, colon)).toLowerCase();
    let start = colon + 1;
    while (bytes[start] === 32) start++;
    while (bytes[lf + 1] === 32 || bytes[lf + 1] === 9) lf = headerEnd(bytes, lf + 1);
    const end = bytes[lf - 1] === 13 ? lf - 1 : lf;
    const value = headerValue(bytes.subarray(start, end));
    const prior = headers.get(key);
    if (prior) prior.push(value);
    else headers.set(key, [value]);
    at = lf + 1;
  }
  return {headers, start: bytes.length};
}

function unquote(value: string): string {
  return value.startsWith('"') && value.endsWith('"') && value.length > 1 ? value.slice(1, -1) : value;
}

function decodePercent(value: string): Uint8Array {
  const bytes = encoder.encode(value);
  const out = new Uint8Array(bytes.length);
  let j = 0;
  for (let i = 0; i < bytes.length; i++) {
    if (bytes[i] === 37 && i + 2 < bytes.length) {
      const code = String.fromCharCode(bytes[i + 1], bytes[i + 2]);
      if (/^[a-f\d]{2}$/i.test(code)) {
        out[j++] = parseInt(code, 16);
        i += 2;
        continue;
      }
    }
    out[j++] = bytes[i];
  }
  return out.subarray(0, j);
}

function parseParams(source: string): {token: string; params: Map<string, string>} {
  const [token, ...parts] = source.split(";");
  const params = new Map<string, string>();
  for (const part of parts) {
    const eq = part.indexOf("=");
    if (eq >= 0) params.set(part.slice(0, eq).trim().toLowerCase(), unquote(part.slice(eq + 1).trim()));
  }
  for (const [key, value] of Array.from(params)) {
    if (!key.endsWith("*")) continue;
    const base = key.slice(0, -1);
    if (params.has(base)) continue;
    const continuation = /^(.*)\*(\d+)$/.exec(base);
    const start = continuation && continuation[2] !== "0" ? params.get(`${continuation[1]}*0*`) : value;
    const match = /^([^']*)'[^']*'([\s\S]*)$/.exec(start ?? "");
    if (!match) continue;
    try {
      params.set(base, decodeCharset(decodePercent(start === value ? match[2] : value), match[1], true));
    } catch {
      // Match the MIME parameter behavior for unknown encodings.
    }
  }
  for (const key of Array.from(params.keys())) {
    if (!key.endsWith("*0")) continue;
    const base = key.slice(0, -2);
    if (params.has(base)) continue;
    let value = "";
    for (let i = 0; params.has(`${base}*${i}`); i++) value += params.get(`${base}*${i}`);
    params.set(base, value);
  }
  return {token: token.trim().toLowerCase(), params};
}

function matchAt(bytes: Uint8Array, target: Uint8Array, index: number): boolean {
  if (index + target.length > bytes.length) return false;
  return target.every((byte, offset) => byte === bytes[index + offset]);
}

function multipart(body: Bytes, token: string): {preamble: Bytes; children: Bytes[]} {
  const children: Bytes[] = [];
  const boundary = encoder.encode(`--${token}`);
  let start: number | undefined;
  let preamble = body;
  for (let line = 0; line < body.length;) {
    const lf = headerEnd(body, line);
    if (matchAt(body, boundary, line)) {
      let end = line;
      if (end > (start ?? 0) && body[end - 1] === 10) {
        end--;
        if (end > (start ?? 0) && body[end - 1] === 13) end--;
      }
      if (start !== undefined) children.push(body.subarray(start, end));
      else preamble = body.subarray(0, end);
      // mailparse starts a child after the first delimiter's LF, even when
      // that delimiter is closed. Later closed delimiters terminate children.
      if (start !== undefined && body[line + boundary.length] === 45 && body[line + boundary.length + 1] === 45) {
        return {preamble, children};
      }
      if (lf === body.length) return {preamble, children};
      start = lf + 1;
    }
    line = lf + 1;
  }
  if (start !== undefined) children.push(body.subarray(start));
  return {preamble, children};
}

export function readMime(bytes: Bytes): {root: MimePart; leaves: MimePart[]} {
  const pending = [{bytes, digest: false}];
  let root: MimePart | undefined;
  const leaves: MimePart[] = [];
  while (pending.length > 0) {
    const current = pending.pop()!;
    const {headers, start} = readHeaders(current.bytes);
    const get = (name: string) => headers.get(name)?.[0];
    const content = parseParams(get("content-type") ?? (current.digest ? "message/rfc822" : "text/plain"));
    const disposition = parseParams(get("content-disposition") ?? "inline");
    const part: MimePart = {headers, type: content.token, charset: content.params.get("charset") ?? "us-ascii",
      disposition: disposition.token, params: disposition.params, body: current.bytes.subarray(start)};
    root ??= part;
    const boundary = content.params.get("boundary");
    if (part.type.startsWith("multipart/") && boundary !== undefined) {
      const {preamble, children} = multipart(part.body, boundary);
      part.body = preamble;
      if (children.length > 0) {
        const digest = part.type === "multipart/digest";
        for (let i = children.length - 1; i >= 0; i--) pending.push({bytes: children[i], digest});
        continue;
      }
    }
    leaves.push(part);
    // One plain body, one HTML body and at most 32 remaining leaves are usable.
    if (leaves.length > 34) throw new Error("too_many_attachments");
  }
  if (!root) throw new Error("invalid_mime");
  return {root, leaves};
}

const hex = (byte: number) => byte >= 48 && byte <= 57 ? byte - 48 :
  (byte | 32) >= 97 && (byte | 32) <= 102 ? (byte | 32) - 87 : -1;
const validQuoted = (byte: number) => byte === 9 || byte === 10 || byte === 13 || (byte >= 32 && byte <= 126);

function quotedPrintable(source: Uint8Array): Bytes {
  const body = source.every(validQuoted) ? source : source.filter(validQuoted);
  let bareLF = 0;
  for (let i = 0; i < body.length; i++) if (body[i] === 10 && body[i - 1] !== 13) bareLF++;
  const result = new Uint8Array(body.length + bareLF);
  let written = 0;
  for (let start = 0; start < body.length;) {
    const lf = headerEnd(body, start);
    let end = lf;
    while (end > start && (body[end - 1] === 32 || body[end - 1] === 9 || body[end - 1] === 13)) end--;
    let soft = false;
    for (let i = start; i < end; i++) {
      if (body[i] === 61) {
        if (i + 1 === end) { soft = true; break; }
        if (i + 2 === end) {
          result[written++] = body[i];
          result[written++] = body[++i];
          continue;
        }
        if (i + 2 < end) {
          const high = hex(body[i + 1]), low = hex(body[i + 2]);
          if (high >= 0 && low >= 0) result[written++] = high * 16 + low;
          else {
            result[written++] = body[i];
            result[written++] = body[i + 1];
            result[written++] = body[i + 2];
          }
          i += 2;
          continue;
        }
      }
      result[written++] = body[i];
    }
    if (lf < body.length && !soft) {
      result[written++] = 13;
      result[written++] = 10;
    }
    start = lf + 1;
  }
  return result.subarray(0, written);
}

export function mimeBody(part: MimePart): Bytes {
  const encoding = header(part, "content-transfer-encoding")?.toLowerCase();
  switch (encoding) {
    case "base64": {
      // mailparse requires complete padded quanta, but permits successive
      // padded strings and nonzero trailing bits in each one.
      const encoded = latin1(part.body).replace(/[\t\n\f\r ]/g, "");
      if (encoded.length % 4 !== 0) throw new Error("invalid_mime");
      let start = 0, decoded = "";
      for (let padding = encoded.indexOf("="); padding >= 0; padding = encoded.indexOf("=", start)) {
        const remainder = (padding - start) % 4;
        const end = remainder === 2 && encoded[padding + 1] === "=" ? padding + 2 :
          remainder === 3 ? padding + 1 : -1;
        if (end < 0) throw new Error("invalid_mime");
        decoded += atob(encoded.slice(start, end));
        start = end;
      }
      decoded += atob(encoded.slice(start));
      return Uint8Array.from(decoded, c => c.charCodeAt(0));
    }
    case "quoted-printable": return quotedPrintable(part.body);
    default: return part.body;
  }
}

export function mimeText(part: MimePart): string {
  const data = mimeBody(part);
  try {
    return decodeCharset(data, part.charset, false);
  } catch {
    return asciiWithReplacement(data);
  }
}
