import { AppError } from "./common";

const encoder = new TextEncoder();
export const QUERY_INPUT_VERSION = 1;
export const VECTOR_DIMENSIONS = 256;

export function utf8Length(text: string): number {
  let bytes = text.length;
  for (let i = 0; i < text.length; ++i) {
    const c = text.charCodeAt(i);
    if (c <= 0x7f) continue;
    if (c <= 0x7ff) bytes += 1;
    else if (c >= 0xd800 && c <= 0xdbff && text.charCodeAt(i + 1) >= 0xdc00 && text.charCodeAt(i + 1) <= 0xdfff) {
      bytes += 2;
      ++i;
    } else bytes += 2;
  }
  return bytes;
}

export function utf8Prefix(text: string, max: number): string {
  const bytes = new Uint8Array(max);
  return text.slice(0, encoder.encodeInto(text, bytes).read);
}

export function encodeBase64Url(bytes: Uint8Array): string {
  let text = "";
  for (let i = 0; i < bytes.length; i += 8192) {
    text += String.fromCharCode(...bytes.subarray(i, i + 8192));
  }
  return btoa(text).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
}

export function decodeBase64Url(encoded: string): Uint8Array {
  if (!/^[A-Za-z0-9_-]*$/.test(encoded) || encoded.length % 4 === 1) throw new Error("invalid base64url");
  const result = Uint8Array.from(atob(encoded.replaceAll("-", "+").replaceAll("_", "/")), c => c.charCodeAt(0));
  if (encodeBase64Url(result) !== encoded) throw new Error("noncanonical base64url");
  return result;
}

export function packCursor(value: unknown): string {
  return encodeBase64Url(encoder.encode(stringifySearch(value)));
}

export function unpackCursor(token: string): unknown {
  return parseSearch(new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(decodeBase64Url(token)));
}

// Existing Rust cursors and job rows store u64 IEEE-754 bits as unquoted JSON
// integers. Rounding to a JS Number corrupts ranks and v5 HMAC verification.
type ParseWithSource = (text: string, reviver: (key: string, value: unknown, context: { source?: string }) => unknown) => unknown;
type RawJson = (source: string) => object;

export function parseSearch(text: string): unknown {
  return (JSON.parse as ParseWithSource)(text, (key, value, context) => {
    if (key !== "last_score_bits" && key !== "score_bits" || value === null) return value;
    const source = context?.source;
    if (!source || !/^\d+$/.test(source)) throw new Error("invalid score bits");
    const bits = BigInt(source);
    if (bits > 0xffff_ffff_ffff_ffffn) throw new Error("score bits outside u64");
    return bits;
  });
}

export function stringifySearch(value: unknown): string {
  const raw = (JSON as unknown as { rawJSON: RawJson }).rawJSON;
  return JSON.stringify(value, (_key: string, item: unknown) => {
    if (typeof item === "bigint") return raw(item.toString());
    // Round-trip -0 for provider vectors and their bit commitments.
    return Object.is(item, -0) ? raw("-0.0") : item;
  });
}

export function decodeVector(value: unknown): number[] | null {
  if (!Array.isArray(value) || value.length !== VECTOR_DIMENSIONS) return null;
  const result: number[] = [];
  for (const item of value) {
    if (typeof item !== "number") return null;
    const rounded = Math.fround(item);
    if (!Number.isFinite(rounded)) return null;
    result.push(rounded);
  }
  return result;
}

export function sameVector(left: number[] | null, right: number[] | null): boolean {
  return left !== null && right !== null && left.length === right.length
    && left.every((coordinate, i) => Object.is(Math.fround(coordinate), Math.fround(right[i])));
}

export function totalRank(a: [number, number, string], b: [number, number, string]): number {
  const [scoreA, timeA, idA] = a;
  const [scoreB, timeB, idB] = b;
  if (scoreA !== scoreB) return scoreA > scoreB ? -1 : 1;
  if (!Object.is(scoreA, scoreB)) return Object.is(scoreA, -0) ? 1 : -1;
  if (timeA !== timeB) return timeA > timeB ? -1 : 1;
  return idA === idB ? 0 : idA > idB ? -1 : 1;
}

export class QueryCosine {
  private readonly squaredNorm: number;
  private readonly coordinates: number[];

  constructor(coordinates: number[]) {
    const rounded = decodeVector(coordinates);
    if (!rounded) throw new AppError(503, "semantic_index_corrupt");
    this.coordinates = rounded;
    let norm = 0;
    for (const value of rounded) norm += value * value;
    if (norm <= 0 || !Number.isFinite(norm)) throw new AppError(503, "semantic_index_corrupt");
    this.squaredNorm = norm;
  }

  score(candidate: unknown): number {
    const rounded = decodeVector(candidate);
    if (!rounded) throw new AppError(503, "semantic_index_corrupt");
    let dot = 0;
    let norm = 0;
    for (let i = 0; i < rounded.length; ++i) {
      const b = rounded[i];
      dot += this.coordinates[i] * b;
      norm += b * b;
    }
    const denominator = Math.sqrt(this.squaredNorm * norm);
    if (denominator <= 0 || !Number.isFinite(denominator)) throw new AppError(503, "semantic_index_corrupt");
    const score = dot / denominator;
    // Don't use midpoint or f32 arithmetic: the historical cursor ranks on f64 bits.
    return score < -1 ? -1 : score > 1 ? 1 : score;
  }
}

// Conversion is synchronous; reuse the scratch view within the isolate.
const scoreView = new DataView(new ArrayBuffer(8));

export function scoreBits(score: number): bigint {
  scoreView.setFloat64(0, score);
  return scoreView.getBigUint64(0);
}

export function scoreFromBits(bits: bigint): number {
  scoreView.setBigUint64(0, bits);
  return scoreView.getFloat64(0);
}

function integer(width: 1 | 4 | 8, value: number | bigint): Uint8Array<ArrayBuffer> {
  const bytes = new Uint8Array(width);
  const view = new DataView(bytes.buffer);
  if (width === 1) view.setUint8(0, Number(value));
  else if (width === 4) view.setUint32(0, Number(value), true);
  else view.setBigUint64(0, BigInt(value), true);
  return bytes;
}

function sizedText(text: string): [Uint8Array<ArrayBuffer>, Uint8Array<ArrayBuffer>] {
  const bytes = new Uint8Array(encoder.encode(text));
  return [integer(4, bytes.length), bytes];
}

function concatenate(parts: (string | Uint8Array<ArrayBuffer>)[]): Uint8Array<ArrayBuffer> {
  const arrays = parts.map(part => typeof part === "string" ? encoder.encode(part) : part);
  const result = new Uint8Array(arrays.reduce((n, bytes) => n + bytes.length, 0));
  let offset = 0;
  for (const bytes of arrays) {
    result.set(bytes, offset);
    offset += bytes.length;
  }
  return result;
}

function hex(bytes: ArrayBuffer): string {
  return Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, "0")).join("");
}

export async function sha256(text: string): Promise<string> {
  return hex(await crypto.subtle.digest("SHA-256", encoder.encode(text)));
}

export async function vectorCommitment(hash: string, model: string, vector: number[]): Promise<string> {
  const rounded = decodeVector(vector);
  if (!rounded) throw AppError.conflict("search_cursor_stale");
  const bits = new Uint8Array(VECTOR_DIMENSIONS * 4);
  const view = new DataView(bits.buffer);
  rounded.forEach((value, i) => view.setFloat32(i * 4, value, true));
  const bytes = concatenate([
    "amail-semantic-query-v4\0", hash, "\0", ...sizedText(model),
    integer(4, QUERY_INPUT_VERSION), integer(4, VECTOR_DIMENSIONS), bits,
  ]);
  return hex(await crypto.subtle.digest("SHA-256", bytes));
}

export interface SearchCursor {
  version: number;
  hash: string;
  high_water: number;
  generation: number;
  last_time: number;
  last_id: string;
  last_score_bits: bigint | null;
  vector_commitment?: string;
  origin_job_id?: string;
  cursor_mac?: string;
}

export async function cursorMac(cursor: SearchCursor, model: string, version: number, secret: string): Promise<string> {
  let decoded: Uint8Array<ArrayBuffer>;
  try {
    decoded = new Uint8Array(decodeBase64Url(secret));
  } catch {
    throw AppError.conflict("search_job_stale");
  }
  if (decoded.length !== 32 || cursor.last_score_bits === null || !cursor.vector_commitment || !cursor.origin_job_id) {
    throw AppError.conflict("search_job_stale");
  }
  const key = await crypto.subtle.importKey("raw", decoded, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const payload = concatenate([
    "amail-semantic-cursor-v5\0", integer(1, cursor.version), cursor.hash,
    integer(8, cursor.high_water), integer(8, cursor.generation), integer(8, cursor.last_time),
    ...sizedText(cursor.last_id), integer(8, cursor.last_score_bits), cursor.vector_commitment,
    cursor.origin_job_id, ...sizedText(model), integer(4, version),
  ]);
  return hex(await crypto.subtle.sign("HMAC", key, payload));
}
