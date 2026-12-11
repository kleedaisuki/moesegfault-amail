import { AppError, type Env, type MailDatabase, type Principal } from "./common";
import { authorizedAddress, narrowLeases, profileScope } from "./profiles";
import { decodeInput, expensive, queryHash, rank, readCursor, scanBatch, summaries, uuid, validateSearch, type SearchInput, type SearchState } from "./search";
import { embed, requireEnabled } from "./semantic";
import { cursorMac, decodeVector, encodeBase64Url, packCursor, parseSearch, QUERY_INPUT_VERSION, sameVector, stringifySearch, totalRank, utf8Length, vectorCommitment, type SearchCursor } from "./vector";

const DAY = 24 * 60 * 60_000;
const LEASE = 2 * 60_000;
const ACTIVE_LIMIT = 5;
const RETAINED_LIMIT = 256;
const activeStates = "'preparing','running','advancing'";
const retainedStates = activeStates + ",'done','stale'";

interface Job {
  id: string;
  request_json: string;
  state_json: string;
  state: "preparing" | "running" | "advancing" | "done" | "stale" | "expired";
  version: number;
  lease_started_at: number | null;
  expires_at: number;
  current_generation: number;
  profile_scope: string;
  lease_mailboxes: string | null;
  principal: Principal;
}

const stale = (): AppError => AppError.conflict("search_job_stale");
const cursorStale = (): AppError => AppError.conflict("search_cursor_stale");
const expired = (): AppError => new AppError(410, "search_job_expired");
const resourceLimit = (): AppError => new AppError(422, "search_resource_limit");
const quota = (): AppError => new AppError(429, "search_job_quota");
const running = (id: string, requestId: string): Response =>
  Response.json({ job_id: id, state: "running", retry_after_ms: 500, request_id: requestId }, { status: 202 });

type Completion = [response: Response, done: boolean, retainOrigin: boolean];

async function reserve(database: MailDatabase, kind: string, limit: number): Promise<void> {
  const result = await database.prepare(`INSERT INTO daily_usage(kind,owner_iss,owner_sub,day,used)
     VALUES(?1,'_global','_global',?2,1)
     ON CONFLICT(kind,owner_iss,owner_sub,day) DO UPDATE SET used=used+excluded.used WHERE used+excluded.used<=?3`)
    .bind(kind, Math.trunc(Date.now() / DAY), limit).run();
  if (result.meta.changes !== 1) throw new AppError(503, "search_capacity_exhausted");
}

function reserveWork(database: MailDatabase): Promise<void> {
  return reserve(database, "search_work_global", 20_000);
}

async function generation(database: MailDatabase, user: Principal): Promise<number> {
  const row = await database.prepare("SELECT generation FROM search_generations WHERE owner_iss=?1 AND owner_sub=?2")
    .bind(user.iss, user.sub).first<{ generation: number }>();
  return row?.generation ?? 0;
}

function checkVector(cursor: SearchCursor | null, commitment: string): void {
  if (cursor && cursor.vector_commitment !== commitment) throw AppError.conflict("search_cursor_vector_changed");
}

async function checkSemantic(cursor: SearchCursor | null, hash: string, state: SearchState): Promise<void> {
  if (state.query_model === null || state.query_vector === null) throw stale();
  const actual = await vectorCommitment(hash, state.query_model, state.query_vector);
  if (state.vector_commitment !== actual) throw stale();
  checkVector(cursor, actual);
}

function readJobInput(job: Job): SearchInput {
  try { return decodeInput(JSON.parse(job.request_json)); } catch { throw stale(); }
}

function readState(job: Job): SearchState {
  try {
    const state = parseSearch(job.state_json) as SearchState;
    if (!Number.isSafeInteger(state.high_water) || !Number.isSafeInteger(state.generation)
      || state.marker !== null && (!Array.isArray(state.marker) || !Number.isSafeInteger(state.marker[0]) || typeof state.marker[1] !== "string")
      || !Array.isArray(state.hits) || !state.hits.every(hit => typeof hit.id === "string" && Number.isSafeInteger(hit.time)
        && (hit.score_bits === null || typeof hit.score_bits === "bigint"))) throw stale();
    if (state.query_vector != null) {
      const vector = decodeVector(state.query_vector);
      if (!vector) throw stale();
      state.query_vector = vector;
    }
    return {
      ...state,
      query_vector: state.query_vector ?? null,
      query_model: state.query_model ?? null,
      vector_commitment: state.vector_commitment ?? null,
      origin_job_id: state.origin_job_id ?? null,
      is_origin: state.is_origin ?? false,
      query_input_version: state.query_input_version ?? null,
      cursor_key: state.cursor_key ?? null,
    };
  } catch {
    throw stale();
  }
}

async function load(database: MailDatabase, user: Principal, id: string): Promise<Job> {
  const lease = user.profile?.kind === "lease";
  const row = await database.prepare(`SELECT id,request_json,state_json,state,version,lease_started_at,expires_at,
    profile_scope,lease_mailboxes,
    COALESCE((SELECT generation FROM search_generations WHERE owner_iss=search_jobs.owner_iss AND owner_sub=search_jobs.owner_sub),0) AS current_generation
    FROM search_jobs WHERE id=?1 AND owner_iss=?2 AND owner_sub=?3
      AND ((?5=0 AND lease_mailboxes IS NULL AND profile_scope=?4) OR (?5=1 AND lease_mailboxes IS NOT NULL))`)
    .bind(id, user.iss, user.sub, lease ? "" : await profileScope(user), Number(lease)).first<Omit<Job, "principal">>();
  if (!row) throw AppError.notFound();
  if (row.lease_mailboxes === null) return { ...row, principal: user };
  const mailboxes: unknown = JSON.parse(row.lease_mailboxes);
  if (!Array.isArray(mailboxes) || !mailboxes.every((mailbox) => typeof mailbox === "string")) throw stale();
  const principal = narrowLeases(user, mailboxes);
  if (await profileScope(principal) !== row.profile_scope) throw AppError.notFound();
  return { ...row, principal };
}

async function originState(database: MailDatabase, user: Principal, cursor: SearchCursor): Promise<{ state: SearchState; row: Job }> {
  if (!cursor.origin_job_id) throw stale();
  const row = await load(database, user, cursor.origin_job_id).catch((error: unknown) => {
    if (error instanceof AppError && error.status === 404) throw cursorStale();
    throw error;
  });
  if (row.expires_at <= Date.now() || row.state === "expired") throw new AppError(410, "search_cursor_expired");
  if (row.state !== "done") throw cursorStale();
  const input = readJobInput(row);
  const state = readState(row);
  if (input.cursor !== null || input.semantic === null || !state.is_origin
    || state.origin_job_id !== cursor.origin_job_id || state.generation !== cursor.generation
    || state.high_water !== cursor.high_water || state.query_input_version !== QUERY_INPUT_VERSION
    || await queryHash(input, row.principal) !== cursor.hash || state.vector_commitment !== cursor.vector_commitment) throw cursorStale();
  await checkSemantic(null, cursor.hash, state).catch(() => { throw stale(); });
  return { state, row };
}

function sameMac(provided: string, expected: string): boolean {
  if (provided.length !== expected.length) return false;
  let difference = 0;
  for (let i = 0; i < provided.length; ++i) difference |= provided.charCodeAt(i) ^ expected.charCodeAt(i);
  return difference === 0;
}

async function verifiedOrigin(database: MailDatabase, user: Principal, cursor: SearchCursor): Promise<{ state: SearchState; row: Job }> {
  const { state, row } = await originState(database, user, cursor);
  if (state.query_model === null || state.query_input_version === null || state.cursor_key === null || !cursor.cursor_mac) throw stale();
  const expected = await cursorMac(cursor, state.query_model, state.query_input_version, state.cursor_key);
  if (!sameMac(cursor.cursor_mac, expected)) throw AppError.bad("invalid_cursor");
  if (row.current_generation !== cursor.generation) {
    await scrubDone(database, user, row);
    throw cursorStale();
  }
  return { state, row };
}

async function scrubOrigin(database: MailDatabase, user: Principal, cursor: SearchCursor | null): Promise<void> {
  if (cursor?.version === 5) await verifiedOrigin(database, user, cursor).catch(() => undefined);
}

async function admit(database: MailDatabase, user: Principal, request: string, state: SearchState,
  cursor: SearchCursor | null, id: string, created: number, expires: number, preparing: boolean): Promise<void> {
  const written = await database.prepare(`INSERT INTO search_jobs(id,owner_iss,owner_sub,request_json,state_json,state,created_at,expires_at,profile_scope,lease_mailboxes)
    SELECT ?1,?2,?3,?4,?5,?6,?7,?8,?12,?13 WHERE
    (SELECT COUNT(*) FROM search_jobs WHERE owner_iss=?2 AND owner_sub=?3 AND state IN (${activeStates}) AND expires_at>?7)<?9
    AND (SELECT COUNT(*) FROM search_jobs WHERE owner_iss=?2 AND owner_sub=?3 AND state IN (${retainedStates}) AND expires_at>?7)<?10
    AND COALESCE((SELECT generation FROM search_generations WHERE owner_iss=?2 AND owner_sub=?3),0)=?11`)
    .bind(id, user.iss, user.sub, request, stringifySearch(state), preparing ? "preparing" : "running",
      created, expires, ACTIVE_LIMIT, RETAINED_LIMIT, state.generation, await profileScope(user),
      user.profile?.kind === "lease" ? JSON.stringify(Object.keys(user.profile.lease_tokens)) : null).run();
  if (written.meta.changes === 1) return;
  if (await generation(database, user) !== state.generation) {
    await scrubOrigin(database, user, cursor);
    throw stale();
  }
  throw quota();
}

async function preflightQuota(database: MailDatabase, user: Principal): Promise<void> {
  const counts = await database.prepare(`SELECT COALESCE(SUM(CASE WHEN state IN (${activeStates}) THEN 1 ELSE 0 END),0) AS active,COUNT(*) AS total
    FROM search_jobs WHERE owner_iss=?1 AND owner_sub=?2 AND state IN (${retainedStates}) AND expires_at>?3`)
    .bind(user.iss, user.sub, Date.now()).first<{ active: number; total: number }>();
  if (counts && (counts.active >= ACTIVE_LIMIT || counts.total >= RETAINED_LIMIT)) throw quota();
}

async function prepareSemantic(env: Env, user: Principal, state: SearchState,
  cursor: SearchCursor | null, hash: string, term: string, id: string): Promise<void> {
  const database = env.MAIL_DB;
  await reserveWork(database);
  await reserve(database, "semantic_queries_global", 50_000);
  const consent = await requireEnabled(database, user);
  if (await generation(database, user) !== state.generation) throw stale();
  state.query_vector = await embed(env, term, "query").catch(() => { throw new AppError(503, "semantic_unavailable"); });
  if (await requireEnabled(database, user) !== consent || await generation(database, user) !== state.generation) throw stale();
  if (typeof env.OPENROUTER_EMBEDDING_MODEL !== "string") throw new AppError(503, "semantic_unavailable");
  state.query_model = env.OPENROUTER_EMBEDDING_MODEL;
  const commitment = await vectorCommitment(hash, state.query_model, state.query_vector);
  checkVector(cursor, commitment);
  state.vector_commitment = commitment;
  const updated = await database.prepare(`UPDATE search_jobs SET state='running',state_json=?1 WHERE id=?2 AND owner_iss=?3 AND owner_sub=?4
    AND state='preparing' AND COALESCE((SELECT generation FROM search_generations WHERE owner_iss=?3 AND owner_sub=?4),0)=?5
    AND EXISTS (SELECT 1 FROM semantic_preferences p WHERE p.owner_iss=?3 AND p.owner_sub=?4 AND p.enabled=1 AND p.generation=?6)`)
    .bind(stringifySearch(state), id, user.iss, user.sub, state.generation, consent).run();
  if (updated.meta.changes !== 1) throw new AppError(503, "search_job_prepare_unknown");
}

function deleteState(database: MailDatabase, user: Principal, id: string, state: "running" | "preparing"): Promise<unknown> {
  return database.prepare("DELETE FROM search_jobs WHERE id=?1 AND owner_iss=?2 AND owner_sub=?3 AND state=?4")
    .bind(id, user.iss, user.sub, state).run().catch(() => undefined);
}

function deleteUnpublished(database: MailDatabase, id: string): Promise<unknown> {
  return database.prepare("DELETE FROM search_jobs WHERE id=?1").bind(id).run().catch(() => undefined);
}

export async function search(env: Env, principal: Principal, value: unknown, requestId: string): Promise<Response> {
  const input = decodeInput(value, true);
  validateSearch(input);
  const user = input.mailbox === null ? principal : narrowLeases(principal, [input.mailbox]);
  if (input.mailbox !== null && user.profile?.kind === "lease" && !Object.hasOwn(user.profile.lease_tokens, input.mailbox))
    throw AppError.conflict("mailbox_lease_required");
  const request = JSON.stringify(input);
  if (utf8Length(request) > 8192) throw AppError.bad("search_request_too_large");
  const database = env.MAIL_DB;
  const semantic = input.semantic !== null;
  if (semantic) await requireEnabled(database, user);
  const epoch = await generation(database, user);
  const hash = await queryHash(input, user);
  const cursor = readCursor(input, hash, epoch);
  const origin = cursor?.version === 5 ? await verifiedOrigin(database, user, cursor) : null;
  const state: SearchState = {
    high_water: cursor?.high_water ?? Date.now() + 1,
    generation: epoch,
    marker: !semantic && cursor ? [cursor.last_time, cursor.last_id] : null,
    hits: [],
    query_vector: origin?.state.query_vector ?? null,
    query_model: origin?.state.query_model ?? null,
    vector_commitment: origin?.state.vector_commitment ?? null,
    origin_job_id: cursor?.origin_job_id ?? null,
    is_origin: semantic && cursor === null,
    query_input_version: semantic ? QUERY_INPUT_VERSION : null,
    cursor_key: null,
  };
  if (!semantic) {
    if (expensive(input)) await reserveWork(database);
    const marker = state.marker;
    if (await scanBatch(database, user, input, state, cursor)) {
      const result = await page(database, user, input, state, hash, requestId);
      if (await generation(database, user) !== epoch) throw stale();
      return Response.json(result);
    }
    if (state.marker === marker) throw resourceLimit();
  }
  await preflightQuota(database, user);
  const id = crypto.randomUUID();
  const created = Date.now();
  if (state.is_origin) {
    state.origin_job_id = id;
    state.cursor_key = encodeBase64Url(crypto.getRandomValues(new Uint8Array(32)));
  }
  const expires = Math.min(created + DAY, origin?.row.expires_at ?? Infinity);
  await admit(database, user, request, state, cursor, id, created, expires, semantic && !origin);
  if (!semantic) return running(id, requestId);
  if (origin) {
    try { await reserveWork(database); } catch (error) {
      await deleteState(database, user, id, "running");
      throw error;
    }
  } else {
    try { await prepareSemantic(env, user, state, cursor, hash, input.semantic!, id); } catch (error) {
      await deleteState(database, user, id, "preparing");
      throw error;
    }
  }
  try {
    const [response, done, retain] = await advance(database, user, id, requestId);
    if (done && !retain) await deleteUnpublished(database, id);
    return response;
  } catch (error) {
    await deleteUnpublished(database, id);
    throw error;
  }
}

export async function pollSearch(env: Env, user: Principal, id: string, requestId: string): Promise<Response> {
  if (!uuid(id)) throw AppError.notFound();
  return (await advance(env.MAIL_DB, user, id, requestId))[0];
}

async function claim(database: MailDatabase, user: Principal, id: string): Promise<Job | null> {
  let row = await load(database, user, id);
  if (row.expires_at <= Date.now()) throw expired();
  if (row.state === "stale") throw stale();
  if (row.state === "done") return row;
  if (row.state === "advancing") {
    if (row.lease_started_at !== null && row.lease_started_at > Date.now() - LEASE) return null;
    await database.prepare(`UPDATE search_jobs SET state='running',version=version+1,lease_started_at=NULL
      WHERE id=?1 AND owner_iss=?2 AND owner_sub=?3 AND state='advancing' AND version=?4 AND lease_started_at<?5`)
      .bind(id, user.iss, user.sub, row.version, Date.now() - LEASE).run();
    row = await load(database, user, id);
  }
  if (row.state !== "running") return null;
  const changed = await database.prepare(`UPDATE search_jobs SET state='advancing',version=version+1,lease_started_at=?1
    WHERE id=?2 AND owner_iss=?3 AND owner_sub=?4 AND state='running' AND version=?5`)
    .bind(Date.now(), id, user.iss, user.sub, row.version).run();
  return changed.meta.changes === 1 ? { ...row, version: row.version + 1 } : null;
}

const terminal = new Set([
  "search_job_stale", "search_job_expired", "search_resource_limit", "search_cursor_stale",
  "search_cursor_expired", "search_cursor_vector_changed", "semantic_disabled",
]);

function terminalError(error: unknown): boolean {
  return error instanceof AppError && terminal.has(error.code);
}

async function release(database: MailDatabase, user: Principal, row: Job, error: unknown): Promise<void> {
  const update = terminalError(error) ? "state='stale',request_json='{}',state_json='{}'" : "state='running'";
  await database.prepare(`UPDATE search_jobs SET ${update},version=version+1,lease_started_at=NULL
    WHERE id=?1 AND state='advancing' AND version=?2 AND owner_iss=?3 AND owner_sub=?4`)
    .bind(row.id, row.version, user.iss, user.sub).run().catch(() => undefined);
}

async function scrubDone(database: MailDatabase, user: Principal, row: Job): Promise<void> {
  await database.prepare(`UPDATE search_jobs SET state='stale',request_json='{}',state_json='{}',version=version+1
    WHERE id=?1 AND state='done' AND version=?2 AND owner_iss=?3 AND owner_sub=?4`)
    .bind(row.id, row.version, user.iss, user.sub).run();
}

async function completed(database: MailDatabase, user: Principal, row: Job, requestId: string): Promise<Completion> {
  const input = readJobInput(row);
  if (input.semantic !== null) await requireEnabled(database, user);
  const state = readState(row);
  const hash = await queryHash(input, user);
  const cursor = readCursor(input, hash, state.generation);
  const bail = async (): Promise<never> => {
    await scrubOrigin(database, user, cursor);
    await scrubDone(database, user, row).catch(() => undefined);
    throw stale();
  };
  if (row.current_generation !== state.generation) return bail();
  const result = await page(database, user, input, state, hash, requestId).catch(async (error: unknown) => {
    if (terminalError(error)) await scrubDone(database, user, row).catch(() => undefined);
    throw error;
  });
  if (await generation(database, user) !== state.generation) return bail();
  return [Response.json(result), true, state.is_origin && state.query_vector !== null];
}

async function advance(database: MailDatabase, user: Principal, id: string, requestId: string): Promise<Completion> {
  const row = await claim(database, user, id);
  if (!row) return [running(id, requestId), false, false];
  if (row.state === "done") return completed(database, row.principal, row, requestId);
  try {
    return await advanceClaimed(database, row.principal, row, requestId);
  } catch (error) {
    await release(database, user, row, error);
    throw error;
  }
}

async function assertGeneration(database: MailDatabase, user: Principal, state: SearchState, cursor: SearchCursor | null): Promise<void> {
  if (await generation(database, user) === state.generation) return;
  await scrubOrigin(database, user, cursor);
  throw stale();
}

async function advanceClaimed(database: MailDatabase, user: Principal, row: Job, requestId: string): Promise<Completion> {
  const input = readJobInput(row);
  if (input.semantic !== null) await requireEnabled(database, user);
  const state = readState(row);
  const hash = await queryHash(input, user);
  const cursor = readCursor(input, hash, state.generation);
  if (cursor?.version === 5) {
    const origin = await verifiedOrigin(database, user, cursor);
    if (!sameVector(origin.state.query_vector, state.query_vector)) throw stale();
  }
  await assertGeneration(database, user, state, cursor);
  if (input.semantic !== null) await checkSemantic(cursor, hash, state);
  const marker = state.marker;
  const done = await scanBatch(database, user, input, state, cursor);
  if (!done && state.marker === marker) throw resourceLimit();
  await assertGeneration(database, user, state, cursor);
  if (!done) {
    const written = await database.prepare(`UPDATE search_jobs SET state_json=?1,state='running',version=version+1,lease_started_at=NULL
      WHERE id=?2 AND owner_iss=?3 AND owner_sub=?4 AND state='advancing' AND version=?5
        AND COALESCE((SELECT generation FROM search_generations WHERE owner_iss=?3 AND owner_sub=?4),0)=?6`)
      .bind(stringifySearch(state), row.id, user.iss, user.sub, row.version, state.generation).run();
    if (written.meta.changes !== 1) throw stale();
    return [running(row.id, requestId), false, false];
  }
  const result = await page(database, user, input, state, hash, requestId);
  if (await generation(database, user) !== state.generation) throw stale();
  const retain = state.is_origin && result.next_cursor !== null;
  if (!retain) {
    state.query_vector = null;
    state.cursor_key = null;
  }
  const origin = cursor?.version === 5 ? cursor.origin_job_id : undefined;
  const guards = origin ? " AND EXISTS (SELECT 1 FROM search_jobs origin WHERE origin.id=?8 AND origin.owner_iss=?3 AND origin.owner_sub=?4 AND origin.state='done' AND origin.expires_at>?7)" : "";
  const binds = [stringifySearch(state), row.id, user.iss, user.sub, row.version, state.generation, Date.now()];
  if (origin) binds.push(origin);
  const written = await database.prepare(`UPDATE search_jobs SET state='done',state_json=?1,version=version+1,lease_started_at=NULL
    WHERE id=?2 AND owner_iss=?3 AND owner_sub=?4 AND state='advancing' AND version=?5
      AND COALESCE((SELECT generation FROM search_generations WHERE owner_iss=?3 AND owner_sub=?4),0)=?6 AND expires_at>?7${guards}`)
    .bind(...binds).run();
  if (written.meta.changes !== 1) throw row.expires_at <= Date.now() ? expired() : stale();
  return [Response.json(result), true, retain];
}

async function nextCursor(database: MailDatabase, user: Principal, state: SearchState, semantic: boolean, hash: string,
  last: SearchState["hits"][number]): Promise<string> {
  const version = !semantic ? 3 : state.origin_job_id ? 5 : 4;
  const cursor: SearchCursor = {
    version, hash, high_water: state.high_water, generation: state.generation,
    last_time: last.time, last_id: last.id, last_score_bits: last.score_bits,
  };
  if (semantic) {
    if (state.vector_commitment === null) throw stale();
    cursor.vector_commitment = state.vector_commitment;
  }
  if (version === 5) {
    if (!state.origin_job_id || state.query_model === null || state.query_input_version === null) throw stale();
    cursor.origin_job_id = state.origin_job_id;
    let key = state.cursor_key;
    if (!state.is_origin) {
      const { state: origin, row } = await originState(database, user, cursor);
      if (row.current_generation !== cursor.generation) {
        await scrubDone(database, user, row);
        throw cursorStale();
      }
      key = origin.cursor_key;
    }
    if (key === null) throw stale();
    cursor.cursor_mac = await cursorMac(cursor, state.query_model, state.query_input_version, key);
  }
  return packCursor(cursor);
}

async function page(database: MailDatabase, user: Principal, input: SearchInput, state: SearchState, hash: string, requestId: string) {
  const hits = state.hits.slice();
  const semantic = input.semantic !== null;
  if (semantic) hits.sort((a, b) => totalRank(rank(a), rank(b)));
  const limit = input.limit ?? 20;
  const more = hits.length > limit;
  hits.length = Math.min(hits.length, limit);
  const cursor = more ? await nextCursor(database, user, state, semantic, hash, hits[hits.length - 1]) : null;
  const messages = await summaries(database, user, hits);
  // An empty selection carries no row to witness the current targeted hold.
  if (messages.length === 0 && input.mailbox !== null && user.profile?.kind === "lease")
    await authorizedAddress(database, user, input.mailbox, false);
  return { messages, next_cursor: cursor, request_id: requestId };
}

export async function cleanupSearch(database: MailDatabase): Promise<void> {
  await database.prepare("DELETE FROM search_jobs WHERE state='preparing' AND created_at<?1")
    .bind(Date.now() - 10 * 60_000).run();
  await database.prepare("UPDATE search_jobs SET state='expired',request_json='{}',state_json='{}' WHERE expires_at<=?1 AND state!='expired'")
    .bind(Date.now()).run();
  await database.prepare("DELETE FROM search_jobs WHERE state='expired' AND expires_at<?1")
    .bind(Date.now() - DAY).run();
}
