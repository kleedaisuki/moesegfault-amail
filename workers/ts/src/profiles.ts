import { validRoutingAddress } from "./address-format";
import { STORED_SENDER_ADDRESS } from "./inbound-address";
import { AppError, validUuid, type Env, type InboundSenderRule, type MailDatabase, type Principal, type Session } from "./common";

const IDLE_MS = 30 * 60_000;
const LEASE_MS = 120_000;
const MAX_LEASE_SESSIONS = 128;
const REALTIME = "CAST(unixepoch('subsec')*1000 AS INTEGER)";
const denied = (code: string) => new AppError(403, code);
const validName = (name: string) => name.length >= 1 && name.length <= 64 && !/[^a-z0-9_-]/.test(name);
const validTerminal = (terminal: string) => terminal.length >= 32 && terminal.length <= 128 && !/[^a-zA-Z0-9_-]/.test(terminal);
const literal = (value: string) => `'${value.replaceAll("'", "''")}'`;

type Profile = {
  id: string;
  name: string;
  durable: number;
  is_user: number;
  session_token: string | null;
};

type Lease = {
  address: string;
  generation: string;
  mode: string;
  lease_token: string;
  lease_expires_at: number | null;
};

async function input(request: Request, code: string): Promise<Record<string, unknown>> {
  try {
    const value: unknown = await request.json();
    if (value && typeof value === "object" && !Array.isArray(value)) {
      return value as Record<string, unknown>;
    }
  } catch {
    // All decode failures use the existing per-operation error.
  }
  throw AppError.bad(code);
}

export async function cleanupProfiles(db: MailDatabase): Promise<void> {
  const at = Date.now();
  await db.batch([
    db.prepare("DELETE FROM mailbox_leases WHERE lease_expires_at<=?1").bind(at),
    db.prepare("DELETE FROM mail_profiles WHERE durable=0 AND (session_expires_at<=?1 OR (session_token IS NULL AND created_at<=?2))")
      .bind(at, at - IDLE_MS),
    db.prepare("UPDATE mail_profiles SET terminal_id=NULL,session_token=NULL,session_expires_at=NULL WHERE session_expires_at<=?1")
      .bind(at),
  ]);
}

function mailboxSelection(request: Request): ReadonlySet<string> | null {
  const value = request.headers.get("x-amail-lease-mailboxes");
  if (value === null) return null;
  const addresses = value === "" ? [] : value.split(",").map((address) => address.trim());
  if (addresses.length > 256 || addresses.some((address) =>
    address !== address.toLowerCase() || !validRoutingAddress(address))) {
    throw AppError.bad("invalid_lease_mailboxes");
  }
  return new Set(addresses);
}

function mailboxHolds(request: Request): ReadonlyMap<string, string> | null {
  const value = request.headers.get("x-amail-lease-holds");
  if (value === null) return null;
  try {
    const data: unknown = JSON.parse(value);
    if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error();
    const pairs = Object.entries(data) as [string, unknown][];
    if (pairs.length > 256 || pairs.some(([address, token]) => address !== address.toLowerCase() ||
      !validRoutingAddress(address) || typeof token !== "string" || !validUuid(token))) throw new Error();
    return new Map(pairs as [string, string][]);
  } catch {
    throw AppError.bad("invalid_lease_holds");
  }
}

const canonicalAddress = (address: unknown): address is string =>
  typeof address === "string" && address === address.toLowerCase() && validRoutingAddress(address);

function objectValue(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function inboundPolicy(request: Request): ReadonlyMap<string, InboundSenderRule> {
  const raw = request.headers.get("x-amail-inbound-policy");
  if (raw === null) return new Map();
  const bad = () => AppError.bad("invalid_inbound_policy");
  if (raw.length > 32 * 1024) throw bad();
  let decoded: unknown;
  try { decoded = JSON.parse(raw); } catch { throw bad(); }
  if (!objectValue(decoded)) throw bad();
  const entries = Object.entries(decoded);
  if (entries.length > 256) throw bad();
  const rules = new Map<string, InboundSenderRule>();
  for (const [mailbox, rule] of entries) {
    if (!canonicalAddress(mailbox) || !objectValue(rule) || Object.keys(rule).length !== 2 ||
      (rule.default !== "allow" && rule.default !== "forbid") ||
      !Array.isArray(rule.from) || !rule.from.every(canonicalAddress)) throw bad();
    const from = [...new Set(rule.from)].sort();
    if (rule.default !== "allow" || from.length > 0) rules.set(mailbox, { default: rule.default, from });
  }
  return rules;
}

export async function resolveProfile(request: Request, db: MailDatabase, user: Principal): Promise<Session | null> {
  const legacy = request.headers.get("x-amail-profile-session");
  const execution = request.headers.get("x-amail-lease-session");
  if (legacy !== null && execution !== null) throw AppError.bad("ambiguous_lease_session");
  const token = execution ?? legacy;
  if (token === null) {
    const enrolled = await db.prepare("SELECT 1 AS present FROM mail_profiles WHERE owner_iss=?1 AND owner_sub=?2 AND kind='profile' LIMIT 1")
      .bind(user.iss, user.sub).first();
    if (enrolled !== null) throw denied("profile_session_required");
    return null;
  }

  const kind = execution !== null ? "lease" : "profile";
  const expired = kind === "lease" ? "lease_session_expired" : "profile_session_expired";
  if (!validUuid(token)) throw denied(expired);
  const selected = kind === "lease" ? mailboxSelection(request) : null;
  const held = kind === "lease" ? mailboxHolds(request) : null;
  const policy = kind === "lease" ? inboundPolicy(request) : null;
  const expires = Date.now() + IDLE_MS;
  const row = await db.prepare(`UPDATE mail_profiles SET session_expires_at=MAX(session_expires_at,?1)
    WHERE owner_iss=?2 AND owner_sub=?3 AND session_token=?4 AND kind=?5 AND session_expires_at>${REALTIME}
    RETURNING id,name,is_user,session_expires_at`)
    .bind(expires, user.iss, user.sub, token, kind)
    .first<{ id: string; name: string; is_user: number; session_expires_at: number }>();
  if (!row) throw denied(expired);
  const leases = selected?.size === 0 || held?.size === 0 ? [] : (await db.prepare(`SELECT l.address,l.lease_token,a.generation
    FROM mailbox_leases l JOIN addresses a ON a.address=l.address AND a.generation=l.address_generation
    WHERE l.profile_id=?1 AND l.session_token=?2 AND a.state='active' AND (a.expires_at IS NULL OR a.expires_at>${REALTIME})
    AND (l.lease_expires_at IS NULL OR l.lease_expires_at>${REALTIME}) LIMIT 256`)
    .bind(row.id, token).all<Pick<Lease, "address" | "lease_token" | "generation">>()).results;
  const snapshot = leases.filter(({ address, lease_token }) =>
    (!selected || selected.has(address)) && (!held || held.get(address) === lease_token));
  const inbound = policy && policy.size > 0
    ? Object.fromEntries(snapshot.filter(({ address }) => policy.has(address)).map(({ address }) => [address, policy.get(address)!]))
    : undefined;
  return {
    kind,
    profile_id: row.id,
    name: row.name,
    session_token: token,
    is_user: row.is_user === 1,
    expires_at: Math.trunc(row.session_expires_at / 1000),
    lease_tokens: Object.fromEntries(snapshot.map(({ address, lease_token }) => [address, lease_token])),
    ...(inbound ? { inbound_policy: inbound } : {}),
    ...(kind === "lease" ? { lease_generations: Object.fromEntries(snapshot.map(({ address, generation }) => [address, generation])) } : {}),
  };
}

export function ownerSession(user: Principal): boolean {
  return user.profile?.kind === "lease" || user.profile?.is_user === true;
}

const PROFILE_POST_PATHS = new Set([
  "/v1/profiles", "/v1/profiles/activate", "/v1/profiles/release", "/v1/lease-sessions",
  "/v1/leases/acquire", "/v1/leases/renew", "/v1/leases/release",
]);

export function isProfileRoute(method: string, path: string): boolean {
  return (method === "GET" && path === "/v1/profiles") || (method === "POST" && PROFILE_POST_PATHS.has(path));
}

export async function dispatchProfile(request: Request, env: Env, user: Principal, path: string): Promise<Response> {
  if (!isProfileRoute(request.method, path)) throw AppError.notFound();
  const db = env.MAIL_DB;
  if (path === "/v1/lease-sessions") return createLeaseSession(request, db, user);
  if (!request.headers.has("x-amail-lease-session")) await cleanupProfiles(db);
  if (path === "/v1/profiles/activate") return activate(request, db, user);

  const session = await resolveProfile(request, db, user);
  if (!session || (request.method === "GET" || path.startsWith("/v1/profiles")) && session.kind === "lease") {
    throw denied("profile_session_required");
  }
  if (request.method === "GET") {
    const { results } = await db.prepare("SELECT id AS profile_id,name,durable,is_user,session_expires_at/1000 AS expires_at FROM mail_profiles WHERE owner_iss=?1 AND owner_sub=?2 AND kind='profile' ORDER BY name LIMIT 128")
      .bind(user.iss, user.sub).all();
    return Response.json({ profiles: results });
  }
  switch (path) {
    case "/v1/profiles": return create(request, db, user, session);
    case "/v1/profiles/release": return releaseProfile(db, session);
    case "/v1/leases/acquire": return acquire(request, db, user, session);
    case "/v1/leases/renew": return renew(request, db, session);
    case "/v1/leases/release": return releaseLease(request, db, session);
    default: throw AppError.notFound();
  }
}

async function createLeaseSession(request: Request, db: MailDatabase, user: Principal): Promise<Response> {
  const { holder_id } = await input(request, "invalid_lease_session");
  if (typeof holder_id !== "string" || !validUuid(holder_id)) throw AppError.bad("invalid_lease_session");
  const holder = holder_id.toLowerCase();
  const token = crypto.randomUUID();
  const at = Date.now();
  // This namespace is outside valid profile names. Reopening an expired holder rotates its token.
  const row = await db.prepare(`INSERT INTO mail_profiles
    (id,owner_iss,owner_sub,name,durable,is_user,terminal_id,session_token,session_expires_at,created_at,kind)
    SELECT ?1,?2,?3,?4,0,0,?5,?6,?7,?8,'lease'
    WHERE EXISTS(SELECT 1 FROM mail_profiles WHERE owner_iss=?2 AND owner_sub=?3 AND name=?4
      AND kind='lease' AND session_expires_at>${REALTIME})
    OR (SELECT COUNT(*) FROM mail_profiles WHERE owner_iss=?2 AND owner_sub=?3
      AND kind='lease' AND session_expires_at>${REALTIME})<?9
    ON CONFLICT(owner_iss,owner_sub,name) DO UPDATE SET
      session_token=CASE WHEN mail_profiles.session_expires_at>${REALTIME}
        THEN mail_profiles.session_token ELSE excluded.session_token END,
      session_expires_at=MAX(COALESCE(mail_profiles.session_expires_at,0),excluded.session_expires_at)
    WHERE mail_profiles.kind='lease'
    RETURNING session_token,session_expires_at`)
    .bind(crypto.randomUUID(), user.iss, user.sub, `:lease:${holder}`, holder, token, at + IDLE_MS, at, MAX_LEASE_SESSIONS)
    .first<{ session_token: string; session_expires_at: number }>();
  if (!row) throw AppError.conflict("lease_session_unavailable");
  return Response.json({ lease_session: row.session_token, expires_at: Math.trunc(row.session_expires_at / 1000), inbound_policy: 1 });
}

async function activate(request: Request, db: MailDatabase, user: Principal): Promise<Response> {
  const { name, terminal_id, session_token } = await input(request, "invalid_profile");
  if (typeof name !== "string" || !validName(name) || typeof terminal_id !== "string" ||
      !validTerminal(terminal_id) || (session_token != null && typeof session_token !== "string")) {
    throw AppError.bad("invalid_profile");
  }
  if (name === "user") {
    await db.prepare("INSERT INTO mail_profiles(id,owner_iss,owner_sub,name,durable,is_user,created_at) VALUES(?1,?2,?3,'user',1,1,?4) ON CONFLICT(owner_iss,owner_sub,name) DO NOTHING")
      .bind(crypto.randomUUID(), user.iss, user.sub, Date.now()).run();
  }
  // A terminal capability recovers an unacknowledged activation, never another terminal's session.
  const token = crypto.randomUUID();
  const expires = Date.now() + IDLE_MS;
  const row = await db.prepare("UPDATE mail_profiles SET terminal_id=?1,session_token=COALESCE(session_token,?2),session_expires_at=?3 WHERE owner_iss=?4 AND owner_sub=?5 AND name=?6 AND kind='profile' AND (terminal_id IS NULL OR terminal_id=?1) AND (?7='' OR session_token IS NULL OR session_token=?7) RETURNING id,name,durable,is_user,terminal_id,session_token,session_expires_at")
    .bind(terminal_id, token, expires, user.iss, user.sub, name, session_token ?? "").first<Profile>();
  if (!row) {
    const exists = await db.prepare("SELECT 1 AS present FROM mail_profiles WHERE owner_iss=?1 AND owner_sub=?2 AND name=?3")
      .bind(user.iss, user.sub, name).first();
    throw exists ? AppError.conflict("profile_in_use") : new AppError(404, "profile_not_registered");
  }
  return Response.json({
    profile_id: row.id, name: row.name, session_token: row.session_token ?? token,
    is_user: row.is_user === 1, expires_at: Math.trunc(expires / 1000),
  });
}

async function create(request: Request, db: MailDatabase, user: Principal, session: Session): Promise<Response> {
  const { name, durable } = await input(request, "invalid_profile");
  if (typeof name !== "string" || !validName(name) || name === "user" ||
      (durable != null && typeof durable !== "boolean")) {
    throw AppError.bad("invalid_profile");
  }
  const row = await db.prepare("INSERT INTO mail_profiles(id,owner_iss,owner_sub,name,durable,is_user,created_at) SELECT ?1,?2,?3,?4,?5,0,?6 WHERE (SELECT COUNT(*) FROM mail_profiles WHERE owner_iss=?2 AND owner_sub=?3 AND kind='profile')<128 AND EXISTS(SELECT 1 FROM mail_profiles WHERE id=?7 AND session_token=?8 AND session_expires_at>?6) ON CONFLICT(owner_iss,owner_sub,name) DO NOTHING RETURNING id,name,durable,is_user,terminal_id,session_token,session_expires_at")
    .bind(crypto.randomUUID(), user.iss, user.sub, name, Number(session.is_user && (durable ?? true)),
      Date.now(), session.profile_id, session.session_token).first<Profile>();
  if (!row) throw AppError.conflict("profile_exists_or_limit");
  return Response.json({ profile_id: row.id, name: row.name, durable: row.durable === 1, is_user: false });
}

async function releaseProfile(db: MailDatabase, session: Session): Promise<Response> {
  await db.batch([
    db.prepare("DELETE FROM mail_profiles WHERE id=?1 AND session_token=?2 AND durable=0")
      .bind(session.profile_id, session.session_token),
    db.prepare("UPDATE mail_profiles SET terminal_id=NULL,session_token=NULL,session_expires_at=NULL WHERE id=?1 AND session_token=?2")
      .bind(session.profile_id, session.session_token),
  ]);
  return Response.json({ released: true });
}

const SAME_LEASE = `mailbox_leases.session_token=excluded.session_token
 AND mailbox_leases.address_generation=excluded.address_generation
 AND (mailbox_leases.lease_expires_at IS NULL OR mailbox_leases.lease_expires_at>${REALTIME})`;

const ACQUIRE_SQL = `INSERT INTO mailbox_leases
 (address,address_generation,profile_id,session_token,mode,lease_token,acquired_at,lease_expires_at)
 SELECT a.address,a.generation,?2,?3,?4,?5,?6,${REALTIME}+?9 FROM addresses a
 WHERE a.address=?1 AND a.owner_iss=?7 AND a.owner_sub=?8 AND a.state='active'
 AND (a.expires_at IS NULL OR a.expires_at>${REALTIME})
 AND EXISTS(SELECT 1 FROM mail_profiles p WHERE p.id=?2 AND p.session_token=?3 AND p.session_expires_at>${REALTIME})
 AND NOT EXISTS(SELECT 1 FROM mailbox_leases l JOIN mail_profiles p ON p.id=l.profile_id AND p.session_token=l.session_token
   WHERE l.address=a.address AND l.address_generation=a.generation AND p.session_expires_at>${REALTIME}
     AND (l.lease_expires_at IS NULL OR l.lease_expires_at>${REALTIME})
     AND l.profile_id!=?2 AND (l.mode='write' OR ?4='write'))
 ON CONFLICT(address,profile_id) DO UPDATE SET
   address_generation=excluded.address_generation,session_token=excluded.session_token,
   mode=CASE WHEN ${SAME_LEASE} AND mailbox_leases.mode='write' THEN 'write' ELSE excluded.mode END,
   lease_token=CASE WHEN ${SAME_LEASE} AND (mailbox_leases.mode=excluded.mode OR mailbox_leases.mode='write')
     THEN mailbox_leases.lease_token ELSE excluded.lease_token END,
   acquired_at=excluded.acquired_at,lease_expires_at=excluded.lease_expires_at
 RETURNING address,address_generation AS generation,mode,lease_token,lease_expires_at`;

const RESERVE_CREATED_SQL = `INSERT INTO mailbox_leases
 (address,address_generation,profile_id,session_token,mode,lease_token,acquired_at)
 SELECT a.address,a.generation,?3,?4,'write',?5,?6 FROM addresses a
 WHERE changes()=1 AND a.address=?1 AND a.generation=?2 AND a.owner_iss=?7 AND a.owner_sub=?8
 AND a.state='pending' AND a.created_at=?6 AND (a.expires_at IS NULL OR a.expires_at>${REALTIME})
 AND EXISTS(SELECT 1 FROM mail_profiles p WHERE p.id=?3 AND p.owner_iss=?7 AND p.owner_sub=?8
   AND p.session_token=?4 AND p.session_expires_at>${REALTIME})
 ON CONFLICT(address,profile_id) DO UPDATE SET address_generation=excluded.address_generation,
   session_token=excluded.session_token,mode='write',lease_token=excluded.lease_token,
   acquired_at=excluded.acquired_at`;

// Must follow the address INSERT in the same D1 batch. changes() counts the direct row, not triggers.
export function reserveCreatedStatement(
  db: MailDatabase, user: Principal, session: Session, address: string, generation: string, createdAt: number,
): D1PreparedStatement {
  return db.prepare(RESERVE_CREATED_SQL).bind(
    address, generation, session.profile_id, session.session_token, crypto.randomUUID(), createdAt, user.iss, user.sub,
  );
}

async function acquire(request: Request, db: MailDatabase, user: Principal, session: Session): Promise<Response> {
  const { address, mode } = await input(request, "invalid_lease");
  if (typeof address !== "string" || typeof mode !== "string") throw AppError.bad("invalid_lease");
  return Response.json(await claimLease(db, user, session, address, mode));
}

export async function claimLease(db: MailDatabase, user: Principal, session: Session, address: string, mode: string): Promise<Omit<Lease, "lease_expires_at"> & { expires_at: number }> {
  if (mode !== "read" && mode !== "write") throw AppError.bad("invalid_lease_mode");
  const lease = await db.prepare(ACQUIRE_SQL).bind(
    address, session.profile_id, session.session_token, mode, crypto.randomUUID(), Date.now(), user.iss, user.sub,
    session.kind === "lease" ? LEASE_MS : null,
  ).first<Lease>();
  if (!lease) throw AppError.conflict("mailbox_in_use");
  return leaseResponse(lease, session);
}

function leaseResponse(lease: Lease, session: Session): Omit<Lease, "lease_expires_at"> & { expires_at: number } {
  const { lease_expires_at, ...values } = lease;
  return { ...values, expires_at: lease_expires_at === null ? session.expires_at : Math.trunc(lease_expires_at / 1000) };
}

async function leaseInput(request: Request): Promise<{ address: string; token: string }> {
  const value = await input(request, "invalid_lease");
  if ("token" in value && "lease_token" in value) throw AppError.bad("invalid_lease");
  const token = "token" in value ? value.token : value.lease_token;
  if (typeof value.address !== "string" || typeof token !== "string") throw AppError.bad("invalid_lease");
  return { address: value.address, token };
}

const LEASE_MATCH = `l.address=?1 AND l.profile_id=?2 AND l.session_token=?3 AND l.lease_token=?4
 AND EXISTS(SELECT 1 FROM mail_profiles p WHERE p.id=l.profile_id AND p.session_token=l.session_token
   AND p.session_expires_at>${REALTIME})
 AND EXISTS(SELECT 1 FROM addresses a WHERE a.address=l.address AND a.generation=l.address_generation
   AND a.state='active' AND (a.expires_at IS NULL OR a.expires_at>${REALTIME}))`;

async function renew(request: Request, db: MailDatabase, session: Session): Promise<Response> {
  const { address, token } = await leaseInput(request);
  const keys = [address, session.profile_id, session.session_token, token];
  const lease = session.kind === "lease"
    ? await db.prepare(`UPDATE mailbox_leases AS l SET lease_expires_at=${REALTIME}+?5
      WHERE ${LEASE_MATCH} AND l.lease_expires_at>${REALTIME}
      RETURNING address,address_generation AS generation,mode,lease_token,lease_expires_at`)
      .bind(...keys, LEASE_MS).first<Lease>()
    : await db.prepare(`SELECT l.address,l.address_generation AS generation,l.mode,l.lease_token,l.lease_expires_at
      FROM mailbox_leases l WHERE ${LEASE_MATCH}`).bind(...keys).first<Lease>();
  if (!lease) throw denied("mailbox_lease_expired");
  return Response.json(leaseResponse(lease, session));
}

async function releaseLease(request: Request, db: MailDatabase, session: Session): Promise<Response> {
  const { address, token } = await leaseInput(request);
  await db.prepare("DELETE FROM mailbox_leases WHERE address=?1 AND profile_id=?2 AND session_token=?3 AND lease_token=?4")
    .bind(address, session.profile_id, session.session_token, token).run();
  return Response.json({ released: true });
}

async function sha256(value: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function narrowLeases(user: Principal, addresses: readonly string[]): Principal {
  const profile = user.profile;
  if (profile?.kind !== "lease") return user;
  const keep = new Set(addresses);
  const narrow = <T>(entries: Readonly<Record<string, T>>) =>
    Object.fromEntries(Object.entries(entries).filter(([address]) => keep.has(address)));
  return { ...user, profile: { ...profile, lease_tokens: narrow(profile.lease_tokens),
    lease_generations: narrow(profile.lease_generations ?? {}),
    ...(profile.inbound_policy ? { inbound_policy: narrow(profile.inbound_policy) } : {}) } };
}

export function profileScope(user: Principal, includeInbound = true): Promise<string> {
  const session = user.profile;
  if (!session) return Promise.resolve("");
  if (session.kind === "lease") {
    const parts = ["lease", session.name];
    for (const address of Object.keys(session.lease_tokens).sort()) {
      parts.push(address, session.lease_generations?.[address] ?? "");
    }
    if (includeInbound && session.inbound_policy) {
      const rules = Object.keys(session.lease_tokens).sort()
        .filter((address) => Object.hasOwn(session.inbound_policy!, address))
        .map((address) => [address, session.inbound_policy![address]]);
      if (rules.length > 0) parts.push("inbound-policy", JSON.stringify(rules));
    }
    return sha256(parts.join("\0"));
  }
  // The Rust BTreeMap hashes addresses in lexical order (these addresses are ASCII).
  const parts = [session.profile_id, session.session_token];
  for (const address of Object.keys(session.lease_tokens).sort()) {
    parts.push(address, session.lease_tokens[address]!);
  }
  return sha256(parts.join("\0"));
}

export function sendScope(user: Principal): Promise<string> {
  return user.profile && user.profile.kind !== "lease" ? sha256(user.profile.profile_id) : Promise.resolve("");
}

export async function sendScopes(db: MailDatabase, user: Principal): Promise<readonly [string, string]> {
  const scope = await sendScope(user);
  if (user.profile?.kind === "lease") {
    const old = await db.prepare(`SELECT id FROM mail_profiles WHERE owner_iss=?1 AND owner_sub=?2
      AND kind='profile' AND name='user' AND is_user=1`).bind(user.iss, user.sub).first<{ id: string }>();
    return [scope, old ? await sha256(old.id) : scope];
  }
  return [scope, user.profile?.is_user ? "" : scope];
}

function legacyFilter(user: Principal): string {
  return user.enrollment_fence
    ? `NOT EXISTS(SELECT 1 FROM mail_profiles enrollment WHERE enrollment.owner_iss=${literal(user.iss)} AND enrollment.owner_sub=${literal(user.sub)} AND enrollment.kind='profile')`
    : "1=1";
}

function legacyResourceFilter(user: Principal, alias: string, generation: string, write: boolean): string {
  if (!user.enrollment_fence) return legacyFilter(user);
  const mode = write ? "" : " AND l.mode='write'";
  return `${legacyFilter(user)} AND NOT EXISTS(SELECT 1 FROM mailbox_leases l
    JOIN mail_profiles p ON p.id=l.profile_id AND p.session_token=l.session_token
    WHERE l.address=${alias}.address AND l.address_generation=${alias}.${generation}
      AND p.kind='lease' AND p.session_expires_at>${REALTIME} AND l.lease_expires_at>${REALTIME}${mode})`;
}

export function sessionFilter(user: Principal): string {
  const session = user.profile;
  if (!session) return legacyFilter(user);
  return `EXISTS(SELECT 1 FROM mail_profiles p WHERE p.id=${literal(session.profile_id)} AND p.session_token=${literal(session.session_token)} AND p.owner_iss=${literal(user.iss)} AND p.owner_sub=${literal(user.sub)} AND p.session_expires_at>${REALTIME})`;
}

export function addressFilter(user: Principal, alias: string, write: boolean): string {
  const session = user.profile;
  if (!session) return legacyResourceFilter(user, alias, "generation", write);
  // This DB-owned snapshot can exceed D1's SQL bind limit; quote its values as literals.
  const tokens = Object.entries(session.lease_tokens)
    .map(([address, token]) => `(l.address=${literal(address)} AND l.lease_token=${literal(token)})`).join(" OR ") || "0";
  const mode = write ? " AND l.mode='write'" : "";
  return `EXISTS(SELECT 1 FROM mailbox_leases l JOIN mail_profiles p ON p.id=l.profile_id AND p.session_token=l.session_token WHERE l.address=${alias}.address AND l.address_generation=${alias}.generation AND l.profile_id=${literal(session.profile_id)} AND l.session_token=${literal(session.session_token)} AND p.session_expires_at>${REALTIME} AND (l.lease_expires_at IS NULL OR l.lease_expires_at>${REALTIME}) AND (${tokens})${mode}) AND ${alias}.state='active' AND (${alias}.expires_at IS NULL OR ${alias}.expires_at>${REALTIME})`;
}

function inboundSenderFilter(session: Session, alias: string): string {
  const rules = Object.entries(session.inbound_policy ?? {});
  if (rules.length === 0) return "";
  const metadata = `${alias}.metadata_json`;
  const field = `$.${STORED_SENDER_ADDRESS}`;
  const sender = `lower(trim(${alias}.sender,char(9,10,13,32)))`;
  const projected = `CASE WHEN json_valid(${metadata}) THEN json_type(${metadata},'${field}') END`;
  const legacyAngle = `substr(${sender},-length(f.value)-2)='<'||f.value||'>'
    AND substr(${sender},1,length(${sender})-length(f.value)-2) NOT GLOB '*[@<>]*'`;
  const cases = rules.map(([mailbox, rule]) => {
    if (rule.from.length === 0) return `WHEN ${literal(mailbox)} THEN 0`;
    // Older rows retain the bare From or ordinary name-addr spelling. A new
    // row stores a parsed single-mailbox projection, including null for ambiguity.
    const match = `EXISTS(SELECT 1 FROM json_each(${literal(JSON.stringify(rule.from))}) f
      WHERE CASE WHEN (${projected}) IS NOT NULL
        THEN json_extract(${metadata},'${field}')=f.value
        ELSE ${sender}=f.value OR (${legacyAngle})
      END)`;
    return `WHEN ${literal(mailbox)} THEN ${rule.default === "allow" ? "NOT " : ""}${match}`;
  }).join(" ");
  return ` AND CASE WHEN ${alias}.direction='inbound' THEN CASE ${alias}.address ${cases} ELSE 1 END ELSE 1 END`;
}

function messageModeFilter(user: Principal, alias: string, write: boolean): string {
  if (!user.profile) return legacyResourceFilter(user, alias, "mailbox_generation", write);
  return `EXISTS(SELECT 1 FROM addresses profile_address WHERE profile_address.address=${alias}.address AND profile_address.generation=${alias}.mailbox_generation AND ${addressFilter(user, "profile_address", write)})${inboundSenderFilter(user.profile, alias)}`;
}

export function messageFilter(user: Principal, alias: string): string {
  return messageModeFilter(user, alias, false);
}

export function messageWriteFilter(user: Principal, alias: string): string {
  return messageModeFilter(user, alias, true);
}

export async function authorizedAddress(db: MailDatabase, user: Principal, address: string, write: boolean): Promise<void> {
  const row = await db.prepare(`SELECT 1 AS present FROM addresses a WHERE a.address=?1 AND a.owner_iss=?2 AND a.owner_sub=?3 AND ${addressFilter(user, "a", write)}`)
    .bind(address, user.iss, user.sub).first();
  if (!row) throw denied("mailbox_lease_required");
}
