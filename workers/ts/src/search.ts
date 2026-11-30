import { compileText, type Predicate } from "./search-regex";
import { AppError, type MailDatabase, type Principal } from "./common";
import { messageSummary, type SummaryRow } from "./messages";
import { messageFilter, profileScope } from "./profiles";
import { QueryCosine, scoreBits, scoreFromBits, sha256, totalRank, unpackCursor, utf8Length, VECTOR_DIMENSIONS, type SearchCursor } from "./vector";

const SQL_BUDGET = 400;
const TRANSFER_BUDGET = 32 * 1024 * 1024;
const BODY_BUDGET = 64 * 1024 * 1024;
const TIME_BUDGET = 20_000;
const PAGE_SIZE = 64;
const HEX_DIGEST = /^[0-9a-f]{64}$/;

const required = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const textKeys = ["mailbox", "after", "before", "title", "from", "to", "body", "semantic", "cursor"] as const;
const booleanKeys = ["regex", "case_sensitive", "read"] as const;
type SearchTextKey = typeof textKeys[number];
type SearchBooleanKey = typeof booleanKeys[number];
type Input = Record<SearchTextKey, string | null>
  & Record<SearchBooleanKey, boolean | null>
  & { metadata: Record<string, string> | null; limit: number | null };

export type SearchInput = Input;

export interface SearchHit {
  id: string;
  time: number;
  score_bits: bigint | null;
}

export interface SearchState {
  high_water: number;
  generation: number;
  marker: [number, string] | null;
  hits: SearchHit[];
  query_vector: number[] | null;
  query_model: string | null;
  vector_commitment: string | null;
  origin_job_id: string | null;
  is_origin: boolean;
  query_input_version: number | null;
  cursor_key: string | null;
}

interface SearchRow extends SummaryRow {
  metadata_json: string;
  body_text: string;
  embedding_json: string | null;
  embedding_model?: string | null;
  embedding_dimensions?: number | null;
  embedding_input_version?: number | null;
}

const allowed = new Set<string>([...textKeys, ...booleanKeys, "metadata", "limit"]);

function sortedMetadata(value: unknown, projected: boolean): Record<string, string> {
  const entries: [string, string][] = [];
  const rows: unknown[] = projected && Array.isArray(value) ? value
    : required(value) ? Object.entries(value) : [];
  if (!required(value) && !(projected && Array.isArray(value))) throw AppError.bad("invalid_json");
  for (const pair of rows) {
    if (!Array.isArray(pair) || typeof pair[0] !== "string" || typeof pair[1] !== "string") {
      throw AppError.bad("invalid_json");
    }
    entries.push([pair[0], pair[1]]);
  }
  entries.sort(([a], [b]) => a === b ? 0 : a < b ? -1 : 1);
  return Object.fromEntries(entries);
}

export function decodeInput(value: unknown, projected = false): SearchInput {
  // worker::Request::json projected declared WASM struct fields. Job JSON,
  // in contrast, has always been read by strict serde_json.
  const body = projected && Array.isArray(value) ? {} : value;
  if (!required(body) || !projected && Object.keys(body).some(key => !allowed.has(key))) throw AppError.bad("invalid_json");
  const output = {} as SearchInput;
  for (const key of textKeys) {
    const item = body[key] ?? null;
    if (item !== null && typeof item !== "string") throw AppError.bad("invalid_json");
    output[key] = item;
  }
  for (const key of booleanKeys) {
    const item = body[key] ?? null;
    if (item !== null && typeof item !== "boolean") throw AppError.bad("invalid_json");
    output[key] = item;
  }
  const limit = body.limit ?? null;
  if (limit !== null && (typeof limit !== "number" || !Number.isInteger(limit) || limit < 0 || limit > 0xffff_ffff)) {
    throw AppError.bad("invalid_json");
  }
  output.limit = limit;
  output.metadata = body.metadata == null ? null : sortedMetadata(body.metadata, projected);
  return output;
}

export async function queryHash(input: SearchInput, user: Principal): Promise<string> {
  const value = {
    ...input,
    cursor: null,
    limit: input.limit ?? 20,
    regex: input.regex ?? false,
    case_sensitive: input.case_sensitive ?? false,
    ...(user.profile ? { profile_scope: await profileScope(user) } : {}),
  };
  // Rust serde_json::Value uses ordered maps. Keep the v3/v5 request binding.
  const sorted = Object.fromEntries(Object.entries(value).sort(([a], [b]) => a === b ? 0 : a < b ? -1 : 1));
  return sha256(`${user.iss}:${user.sub}:${JSON.stringify(sorted)}`);
}

export function uuid(value: string): boolean {
  const id = value.replace(/^urn:uuid:/, "").replace(/^\{([^{}]+)\}$/, "$1");
  return /^(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/i.test(id);
}

export function readCursor(input: SearchInput, hash: string, generation: number, now = Date.now()): SearchCursor | null {
  if (input.cursor === null) return null;
  let cursor: SearchCursor;
  try {
    const value = unpackCursor(input.cursor);
    if (!required(value)) throw new Error("expected object");
    const score = value.last_score_bits ?? null;
    if (typeof value.version !== "number" || typeof value.hash !== "string" || typeof value.last_id !== "string"
      || !Number.isSafeInteger(value.high_water) || !Number.isSafeInteger(value.generation) || !Number.isSafeInteger(value.last_time)
      || score !== null && typeof score !== "bigint") throw new Error("invalid cursor fields");
    for (const key of ["vector_commitment", "origin_job_id", "cursor_mac"]) {
      if (value[key] != null && typeof value[key] !== "string") throw new Error("invalid optional cursor field");
    }
    cursor = { ...value, last_score_bits: score } as SearchCursor;
  } catch {
    throw AppError.bad("invalid_cursor");
  }
  const semantic = input.semantic !== null;
  if (cursor.hash !== hash || cursor.high_water > now + 60_000 || cursor.last_time >= cursor.high_water || cursor.last_id === ""
    || (cursor.last_score_bits !== null) !== semantic || (cursor.last_score_bits !== null && !Number.isFinite(scoreFromBits(cursor.last_score_bits)))) {
    throw AppError.bad("invalid_cursor");
  }
  if (cursor.version === 3 && semantic) throw AppError.conflict("search_cursor_stale");
  const hasCommitment = !!cursor.vector_commitment && HEX_DIGEST.test(cursor.vector_commitment);
  if (!(
    cursor.version === 3 && !semantic && cursor.vector_commitment == null
    || cursor.version === 4 && semantic && hasCommitment
    || cursor.version === 5 && semantic && hasCommitment && cursor.origin_job_id && uuid(cursor.origin_job_id)
      && cursor.cursor_mac && HEX_DIGEST.test(cursor.cursor_mac)
  )) throw AppError.bad("invalid_cursor");
  if (cursor.version !== 5 && (cursor.origin_job_id != null || cursor.cursor_mac != null)) throw AppError.bad("invalid_cursor");
  if (cursor.version !== 5 && cursor.generation !== generation) throw AppError.conflict("search_cursor_stale");
  return cursor;
}

export function searchDates(input: SearchInput): [number | null, number | null] {
  const after = input.after === null ? null : Date.parse(input.after);
  const before = input.before === null ? null : Date.parse(input.before);
  if (Number.isNaN(after) || Number.isNaN(before)) throw AppError.bad("invalid_date");
  if (after !== null && before !== null && after >= before) throw AppError.bad("invalid_date_range");
  return [after, before];
}

const metadataKeys = new Set([
  "message_id", "rfc_message_id", "provider_id", "in_reply_to", "reply_to", "references", "content_type", "attachment_name",
]);

export function expensive(input: SearchInput): boolean {
  return input.semantic !== null || input.body !== null || input.title !== null
    || input.from !== null || input.to !== null || (input.metadata !== null && Object.keys(input.metadata).length > 0);
}

function compile(input: string, useRegex: boolean, caseSensitive: boolean, limit = 256): Predicate {
  if (utf8Length(input) > limit) throw AppError.bad("invalid_pattern");
  try { return compileText(input, useRegex, caseSensitive); }
  catch { throw AppError.bad("invalid_pattern"); }
}

const parsed = (value: string): unknown => {
  try { return JSON.parse(value) as unknown; } catch { return null; }
};

class Matcher {
  private readonly title: Predicate | null;
  private readonly from: Predicate | null;
  private readonly to: Predicate | null;
  readonly body: Predicate | null;
  private readonly metadata: [string, Predicate][];

  constructor(input: SearchInput) {
    const regex = input.regex ?? false;
    const exact = input.case_sensitive ?? false;
    this.metadata = Object.entries(input.metadata ?? {}).map(([key, value]) => {
      if (!metadataKeys.has(key) || utf8Length(value) > 512) throw AppError.bad("invalid_metadata_filter");
      return [key, compile(value, regex, exact, 512)];
    });
    this.title = input.title === null ? null : compile(input.title, regex, exact);
    this.from = input.from === null ? null : compile(input.from, regex, exact);
    this.to = input.to === null ? null : compile(input.to, regex, exact);
    this.body = input.body === null ? null : compile(input.body, regex, exact);
  }

  matches(row: SearchRow): boolean {
    if (this.title && !this.title(row.subject) || this.from && !this.from(row.sender) || this.to && !this.to(row.recipients_json)) return false;
    if (this.metadata.length === 0) return true;
    const value = parsed(row.metadata_json);
    if (!required(value)) return false;
    return this.metadata.every(([key, predicate]) => {
      const field = value[key];
      if (typeof field === "string") return predicate(field);
      return key === "references" && Array.isArray(field) && field.some(item => typeof item === "string" && predicate(item));
    });
  }
}

export function validateSearch(input: SearchInput): void {
  const limit = input.limit ?? 20;
  if (limit < 1 || limit > 100) throw AppError.bad("invalid_limit");
  searchDates(input);
  new Matcher(input);
}

function where(user: Principal): string {
  return `FROM messages WHERE owner_iss=?1 AND owner_sub=?2 AND deleted_at IS NULL
    AND NOT EXISTS (SELECT 1 FROM send_requests s WHERE s.message_id=messages.id AND s.owner_iss=messages.owner_iss
       AND s.owner_sub=messages.owner_sub AND s.state='accepted')
    AND ${messageFilter(user, "messages")}`;
}

function pageSize(input: SearchInput): number {
  return input.title !== null || input.metadata && Object.keys(input.metadata).length > 0 ? 16 : PAGE_SIZE;
}

function pageQuery(input: SearchInput, user: Principal, state: SearchState, dates: [number | null, number | null]): [string, (string | number)[]] {
  const projections = [
    input.from === null ? "'' AS sender" : "sender",
    input.to === null ? "'[]' AS recipients_json" : "recipients_json",
    input.title === null ? "'' AS subject" : "subject",
    input.body === null ? "'' AS body_text" : "body_text",
    input.metadata === null || Object.keys(input.metadata).length === 0 ? "'{}' AS metadata_json" : "metadata_json",
    input.semantic === null ? "NULL AS embedding_json" : "embedding_json,embedding_model,embedding_dimensions,embedding_input_version",
  ].join(",");
  let sql = `SELECT id,address,direction,${projections},received_at,is_read,has_html,has_text,attachment_count,size_bytes ${where(user)}`;
  const binds: (string | number)[] = [user.iss, user.sub];
  if (input.mailbox !== null) sql += ` AND address=?${binds.push(input.mailbox)}`;
  if (input.read !== null) sql += ` AND is_read=?${binds.push(Number(input.read))}`;
  if (dates[0] !== null) sql += ` AND received_at>=?${binds.push(dates[0])}`;
  if (dates[1] !== null) sql += ` AND received_at<?${binds.push(dates[1])}`;
  sql += ` AND received_at<?${binds.push(state.high_water)}`;
  if (state.marker) {
    const time = binds.push(state.marker[0]);
    sql += ` AND (received_at<?${time} OR (received_at=?${time} AND id<?${binds.push(state.marker[1])}))`;
  }
  return [`${sql} ORDER BY received_at DESC,id DESC LIMIT ${pageSize(input)}`, binds];
}

class Budget {
  queries = 0;
  transfer = 0;
  body = 0;
  readonly start = Date.now();

  get exceeded(): boolean {
    return this.queries >= SQL_BUDGET || this.transfer > TRANSFER_BUDGET || this.body > BODY_BUDGET || Date.now() - this.start >= TIME_BUDGET;
  }
}

async function fullText(database: MailDatabase, row: SearchRow, budget: Budget): Promise<string | null> {
  const first = utf8Length(row.body_text);
  if (budget.body + first > BODY_BUDGET) return null;
  if (first < 59_997) {
    budget.body += first;
    return row.body_text;
  }
  const parts = [row.body_text];
  let nextIndex = 1;
  let bytes = first;
  for (;;) {
    if (budget.queries >= SQL_BUDGET) return null;
    const { results } = await database.prepare("SELECT chunk_index,body FROM message_text_chunks WHERE message_id=?1 AND chunk_index>=?2 ORDER BY chunk_index LIMIT 16")
      .bind(row.id, nextIndex).all<{ chunk_index: number; body: string }>();
    ++budget.queries;
    for (const row of results) {
      if (row.chunk_index !== nextIndex++) throw new AppError(503, "search_index_corrupt");
      bytes += utf8Length(row.body);
      if (budget.body + bytes > BODY_BUDGET) return null;
      parts.push(row.body);
    }
    if (results.length < 16) break;
  }
  budget.body += bytes;
  return parts.join("");
}

export function rank(hit: SearchHit): [number, number, string] {
  return [hit.score_bits === null ? 0 : scoreFromBits(hit.score_bits), hit.time, hit.id];
}

function retain(hits: SearchHit[], hit: SearchHit, limit: number, ranks: [number, number, string][], score: number): void {
  const candidate: [number, number, string] = [score, hit.time, hit.id];
  if (hits.length < limit) {
    hits.push(hit);
    ranks.push(candidate);
    return;
  }
  let worst = 0;
  for (let i = 1; i < ranks.length; ++i) if (totalRank(ranks[i], ranks[worst]) >= 0) worst = i;
  if (totalRank(candidate, ranks[worst]) < 0) {
    hits[worst] = hit;
    ranks[worst] = candidate;
  }
}

function semanticScore(row: SearchRow, model: string | null, query: QueryCosine): number {
  if (model === null || row.embedding_model !== model || row.embedding_dimensions !== VECTOR_DIMENSIONS
    || row.embedding_input_version !== 1 || row.embedding_json === null) throw new AppError(503, "semantic_index_incomplete");
  return query.score(parsed(row.embedding_json));
}

export async function scanBatch(database: MailDatabase, user: Principal, input: SearchInput, state: SearchState, cursor: SearchCursor | null): Promise<boolean> {
  const matcher = new Matcher(input);
  const dates = searchDates(input);
  const limit = input.limit ?? 20;
  const semantic = input.semantic !== null;
  const query = state.query_vector === null ? null : new QueryCosine(state.query_vector);
  const previous = cursor?.last_score_bits == null ? null : [scoreFromBits(cursor.last_score_bits), cursor.last_time, cursor.last_id] as const;
  const ranks = semantic ? state.hits.map(rank) : [];
  const budget = new Budget();
  while (!budget.exceeded) {
    const [sql, binds] = pageQuery(input, user, state, dates);
    const { results } = await database.prepare(sql).bind(...binds).all<SearchRow>();
    ++budget.queries;
    for (const row of results) {
      budget.transfer += utf8Length(row.subject) + utf8Length(row.sender) + utf8Length(row.recipients_json) + utf8Length(row.metadata_json)
        + utf8Length(row.body_text) + utf8Length(row.embedding_json ?? "");
      if (budget.transfer > TRANSFER_BUDGET || budget.body > BODY_BUDGET) return false;
      const marker: [number, string] = [row.received_at, row.id];
      if (!matcher.matches(row)) {
        state.marker = marker;
        continue;
      }
      if (matcher.body) {
        const text = await fullText(database, row, budget);
        if (text === null) return false;
        if (!matcher.body(text)) {
          state.marker = marker;
          continue;
        }
      }
      const score = query === null ? null : semanticScore(row, state.query_model, query);
      if (score === null || previous === null || totalRank([score, row.received_at, row.id], [...previous]) > 0) {
        const hit = { id: row.id, time: row.received_at, score_bits: score === null ? null : scoreBits(score) };
        if (score !== null) retain(state.hits, hit, limit + 1, ranks, score);
        else state.hits.push(hit);
      }
      state.marker = marker;
      if (!semantic && state.hits.length > limit) return true;
    }
    if (results.length < pageSize(input)) return true;
  }
  return false;
}

export async function summaries(database: MailDatabase, user: Principal, hits: SearchHit[]): Promise<ReturnType<typeof messageSummary>[]> {
  const rows = new Map<string, SummaryRow>();
  for (let i = 0; i < hits.length; i += 40) {
    const chunk = hits.slice(i, i + 40);
    const ids = chunk.map(hit => hit.id);
    const placeholders = ids.map((_id, index) => `?${index + 3}`).join(",");
    const { results } = await database.prepare(`SELECT id,address,direction,sender,recipients_json,substr(subject,1,2048) AS subject,
      CASE WHEN length(subject)>2048 THEN 1 ELSE 0 END AS subject_truncated,received_at,is_read,has_html,has_text,attachment_count,size_bytes
      ${where(user)} AND id IN (${placeholders})`).bind(user.iss, user.sub, ...ids).all<SummaryRow>();
    for (const row of results) rows.set(row.id, row);
  }
  return hits.map(hit => {
    const row = rows.get(hit.id);
    if (!row) throw AppError.conflict("search_job_stale");
    return messageSummary(row, hit.score_bits === null ? undefined : scoreFromBits(hit.score_bits));
  });
}
