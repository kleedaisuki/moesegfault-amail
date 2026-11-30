import {zipSync} from "fflate";

export const MAX_ZIP = 5 * 1024 * 1024;
const MAX_EXPANDED = 12 * 1024 * 1024;
const MAX_ENTRIES = 40;
const UTF8 = new TextDecoder("utf-8", {fatal: true, ignoreBOM: true});
const CP437 = "ÇüéâäàåçêëèïîìÄÅÉæÆôöòûùÿÖÜ¢£¥₧ƒáíóúñÑªº¿⌐¬½¼¡«»░▒▓│┤╡╢╖╕╣║╗╝╜╛┐└┴┬├─┼╞╟╚╔╩╦╠═╬╧╨╤╥╙╘╒╓╫╪┘┌█▄▌▐▀αßΓπΣσµτΦΘΩδ∞φε∩≡±≥≤⌠⌡÷≈°∙·√ⁿ²■ ";
const CRC32 = Uint32Array.from({length: 256}, (_, n) => {
  for (let i = 0; i < 8; i++) n = (n >>> 1) ^ ((n & 1) === 1 ? 0xedb88320 : 0);
  return n;
});

export const encoder = new TextEncoder();
export const decodeUtf8 = (bytes: Uint8Array) => UTF8.decode(bytes);

export function validPath(path: string): boolean {
  return !!path && !/[\\\0:]/.test(path) && path.split("/").every(part => part && part !== "." && part !== "..");
}

function filename(bytes: Uint8Array, utf8: boolean): string {
  if (utf8) return decodeUtf8(bytes);
  let out = "";
  for (const value of bytes) out += value < 128 ? String.fromCharCode(value) : CP437[value - 128];
  return out;
}

function crc32(bytes: Uint8Array): number {
  let crc = 0xffffffff;
  for (const byte of bytes) crc = (crc >>> 8) ^ CRC32[(crc ^ byte) & 255];
  return (crc ^ 0xffffffff) >>> 0;
}

interface Entry {name: string; start: number; compressed: number; size: number; method: number; crc: number}

function entries(data: Uint8Array): Entry[] {
  const view = new DataView(data.buffer, data.byteOffset, data.byteLength);
  const u16 = (p: number) => view.getUint16(p, true);
  const u32 = (p: number) => view.getUint32(p, true);
  const u64 = (p: number) => {
    const n = view.getBigUint64(p, true);
    if (n > BigInt(Number.MAX_SAFE_INTEGER)) throw new Error("invalid_zip");
    return Number(n);
  };
  const read = (start: number, length: number) => {
    if (start < 0 || length < 0 || start + length > data.length) throw new Error("invalid_zip");
    return data.subarray(start, start + length);
  };
  let eocd = data.length - 22;
  const floor = Math.max(0, eocd - 65535);
  while (eocd >= floor && (u32(eocd) !== 0x06054b50 || eocd + 22 + u16(eocd + 20) !== data.length)) eocd--;
  if (eocd < floor || u16(eocd + 4) !== 0 || u16(eocd + 6) !== 0) throw new Error("invalid_zip");
  let count = u16(eocd + 10), centralSize = u32(eocd + 12), declaredOffset = u32(eocd + 16);
  let centralEnd = eocd;
  if (count === 65535 || centralSize === 0xffffffff || declaredOffset === 0xffffffff) {
    const locator = eocd - 20;
    if (locator < 0 || u32(locator) !== 0x07064b50 || u32(locator + 4) !== 0 || u32(locator + 16) !== 1) {
      throw new Error("invalid_zip");
    }
    const record = u64(locator + 8);
    if (u32(record) !== 0x06064b50 || u32(record + 16) !== 0 || u32(record + 20) !== 0 ||
        record + 12 + u64(record + 4) !== locator) throw new Error("invalid_zip");
    count = u64(record + 32);
    centralSize = u64(record + 40);
    declaredOffset = u64(record + 48);
    centralEnd = record;
  }
  if (count < 1 || count > MAX_ENTRIES) throw new Error("archive_entries");
  let pos = centralEnd - centralSize;
  const base = pos - declaredOffset;
  if (base < 0) throw new Error("invalid_zip");
  const seen = new Set<string>();
  const list: Entry[] = [];
  let expanded = 0;
  for (let i = 0; i < count; i++) {
    if (pos + 46 > centralEnd || u32(pos) !== 0x02014b50) throw new Error("invalid_zip");
    const system = data[pos + 5];
    const flags = u16(pos + 8), method = u16(pos + 10), crc = u32(pos + 16);
    const nameSize = u16(pos + 28), extraSize = u16(pos + 30), commentSize = u16(pos + 32);
    const external = u32(pos + 38);
    let compressed = u32(pos + 20), size = u32(pos + 24), local = u32(pos + 42);
    const name = filename(read(pos + 46, nameSize), (flags & 0x800) !== 0);
    const extraStart = pos + 46 + nameSize;
    const extraEnd = extraStart + extraSize;
    pos = extraEnd + commentSize;
    if (pos > centralEnd) throw new Error("invalid_zip");
    if (compressed === 0xffffffff || size === 0xffffffff || local === 0xffffffff) {
      let extra = extraStart;
      for (; extra + 4 <= extraEnd && u16(extra) !== 1; extra += 4 + u16(extra + 2)) { /* Find ZIP64 sizes. */ }
      if (extra + 4 > extraEnd) throw new Error("invalid_zip");
      const limit = extra + 4 + u16(extra + 2);
      extra += 4;
      const large = () => {
        if (extra + 8 > limit || limit > extraEnd) throw new Error("invalid_zip");
        const n = u64(extra);
        extra += 8;
        return n;
      };
      if (size === 0xffffffff) size = large();
      if (compressed === 0xffffffff) compressed = large();
      if (local === 0xffffffff) local = large();
    }
    if (!validPath(name) || seen.has(name) || (system === 0 && (external & 0x10) !== 0)) {
      throw new Error("invalid_path");
    }
    seen.add(name);
    if ((flags & 1) !== 0 || (method !== 0 && method !== 8) ||
        (system === 3 && ((external >>> 16) & 0o170000) === 0o120000)) {
      throw new Error("unsupported_entry");
    }
    expanded += size;
    if (expanded > MAX_EXPANDED) throw new Error("archive_expanded_size");
    local += base;
    if (u32(local) !== 0x04034b50 || (u16(local + 6) & 1) !== 0 || u16(local + 8) !== method) {
      throw new Error("invalid_entry");
    }
    const start = local + 30 + u16(local + 26) + u16(local + 28);
    if (start + compressed > centralEnd - centralSize) throw new Error("invalid_entry");
    list.push({name, start, compressed, size, method, crc});
  }
  return list;
}

async function inflate(data: Uint8Array<ArrayBuffer>, expected: number): Promise<Uint8Array<ArrayBuffer>> {
  const decompressor = new DecompressionStream("deflate-raw");
  const reader = new Blob([data]).stream().pipeThrough(decompressor).getReader();
  const result = new Uint8Array(expected);
  let written = 0;
  try {
    for (;;) {
      const chunk = await reader.read();
      if (chunk.done) break;
      if (chunk.value.byteLength > result.length - written) throw new Error("invalid_entry");
      result.set(chunk.value, written);
      written += chunk.value.byteLength;
    }
    if (written !== expected) throw new Error("invalid_entry");
    return result;
  } catch (error) {
    await reader.cancel().catch(() => undefined);
    throw error;
  } finally {
    reader.releaseLock();
  }
}

export async function readDraftZip(data: Uint8Array<ArrayBuffer>): Promise<Map<string, Uint8Array<ArrayBuffer>>> {
  if (data.length === 0 || data.length > MAX_ZIP) throw new Error("archive_size");
  const files = new Map<string, Uint8Array<ArrayBuffer>>();
  for (const entry of entries(data)) {
    const compressed = data.subarray(entry.start, entry.start + entry.compressed);
    const bytes = entry.method === 0 ? compressed : await inflate(compressed, entry.size);
    if (bytes.length !== entry.size || crc32(bytes) !== entry.crc) throw new Error("invalid_entry");
    files.set(entry.name, bytes);
  }
  return files;
}

export function writeZip(entries: ReadonlyMap<string, Uint8Array>): Uint8Array<ArrayBuffer> {
  const out = zipSync(Object.fromEntries(entries), {level: 6, mtime: new Date(1980, 0, 1)});
  return out.buffer instanceof ArrayBuffer ? out as Uint8Array<ArrayBuffer> : new Uint8Array(out);
}
