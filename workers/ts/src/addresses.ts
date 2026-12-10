import { AppError, asObject, iso, jsonBody, problem, type Env, type MailDatabase, type Principal, type Trace } from "./common";
import { asciiLowerCase, canonicalLocalPart, validRoutingAddress } from "./address-format";
import { addressFilter, authorizedAddress, claimLease, ownerSession, reserveCreatedStatement, sessionFilter } from "./profiles";
import { accountAddressLimits, ensureAccount, resourceStatus } from "./resource";
import {
  type CompleteRuleInventory, createRule, deleteOwnedRule, ingressWorker, RoutingBudget, RoutingFailure, ruleInventory, rulesForAddress,
} from "./routing";
import { addressDomain, addressRegistration, type AddressMaintenanceTurn, prepareRegistration } from "./tmpaddr";

const USER_ADDRESS_CAPACITY = 198;
const REPAIR_WINDOW_MS = 5 * 60_000;
const MAX_REPAIRS = 30;
const MAX_REPAIR_SQL = 10;
type Stage = "input" | "d1_lookup" | "d1_allocate" | "d1_claim" | "routing_list" | "routing_create" |
  "d1_activate" | "d1_readback" | "response_encode";
type FailureKind = "request" | "http" | "provider" | "decode" | "d1" | "state";

class AddressDiagnostics {
  private stage: Stage = "input";
  private failure?: { kind: FailureKind; status: number; code: number };

  enter(stage: Stage): void {
    this.stage = stage;
    delete this.failure;
  }

  fail(kind: FailureKind, status?: number, code?: number): void {
    this.failure = {
      kind,
      status: status !== undefined && status >= 100 && status <= 599 ? status : 0,
      code: code !== undefined && code >= 1000 && code <= 999999 ? code : 0,
    };
  }

  header(success: boolean): string {
    if (success) return "v1:success:none:0:0";
    const kind = this.stage.startsWith("d1_") ? "d1" : this.stage === "response_encode" ? "decode" : "request";
    const failure = this.failure ?? { kind, status: 0, code: 0 };
    return `v1:${this.stage}:${failure.kind}:${failure.status}:${failure.code}`;
  }
}

interface AddressRow {
  address: string;
  state: string;
  created_at: number;
  cf_rule_id: string | null;
  kind: string;
  generation: string;
  expires_at: number | null;
  released_at: number | null;
}

const OWNED_ADDRESS = "SELECT address,state,created_at,cf_rule_id FROM addresses WHERE address=?1 AND owner_iss=?2 AND owner_sub=?3";
const GENERIC_SERVICE_ERROR = () => new AppError(503, "service_unavailable");
const PROVISION_UNKNOWN = () => new AppError(503, "address_provision_unknown");

function currentAddress(db: MailDatabase, user: Principal, address: string): Promise<AddressRow | null> {
  return db.prepare(OWNED_ADDRESS).bind(address, user.iss, user.sub).first<AddressRow>();
}

export async function listAddresses(env: Env, user: Principal, requestId: string): Promise<Response> {
  const db = env.MAIL_DB;
  const account = await resourceStatus(db, user);
  const { results } = await db.prepare("SELECT address,state,created_at,cf_rule_id,kind,generation,expires_at FROM addresses WHERE owner_iss=?1 AND owner_sub=?2 AND state!='retired' AND (kind='mail' OR (released_at IS NULL AND expires_at>CAST(unixepoch('subsec')*1000 AS INTEGER))) ORDER BY created_at")
    .bind(user.iss, user.sub).all<AddressRow>();
  const addresses = results.map((row) => ({
    address: row.address, state: row.state === "provisioning" ? "pending" : row.state,
    created_at: iso(row.created_at), kind: row.kind, generation: row.generation, expires_at: row.expires_at,
  }));
  const counts = (await db.prepare("SELECT kind,COUNT(*) AS n FROM addresses WHERE state!='retired' GROUP BY kind")
    .all<{kind: string; n: number}>()).results;
  function capacity(kind: string) {
    const registered = counts.find((row) => row.kind === kind)?.n ?? 0;
    return { limit: USER_ADDRESS_CAPACITY, registered, remaining_estimate: Math.max(0, USER_ADDRESS_CAPACITY - registered) };
  }
  return Response.json({
    ...accountAddressLimits(account), addresses, plan: account.plan,
    capacity: capacity("mail"), tmpaddr_capacity: capacity("tmpaddr"), request_id: requestId,
  });
}

async function flagActive(db: MailDatabase, address: string, user: Principal): Promise<void> {
  await db.prepare("UPDATE addresses SET needs_reconcile=1,next_reconcile_at=0 WHERE address=?1 AND owner_iss=?2 AND owner_sub=?3 AND state='active'")
    .bind(address, user.iss, user.sub).run();
}

async function addAddressImpl(request: Request, env: Env, user: Principal, requestId: string, trace: Trace,
  diagnostic: AddressDiagnostics): Promise<Response> {
  const input = asObject(await jsonBody(request));
  if (!input || typeof input.local_part !== "string" ||
      ("kind" in input && typeof input.kind !== "string")) throw AppError.bad("invalid_json");
  const part = canonicalLocalPart(input.local_part);
  if (!part) throw AppError.conflict("reserved_or_invalid_name");
  const registration = addressRegistration(typeof input.kind === "string" ? input.kind : "mail");
  if (registration.kind === "tmpaddr" && !user.profile) throw new AppError(403, "profile_session_required");
  if (registration.kind === "mail" && user.profile && !ownerSession(user)) throw new AppError(403, "user_profile_required");
  const address = `${part}@${addressDomain(env, registration.kind)}`;
  const db = env.MAIL_DB;

  diagnostic.enter("d1_lookup");
  await ensureAccount(db, user);
  await prepareRegistration(db, address);
  const existing = await db.prepare("SELECT address,state,created_at,cf_rule_id,kind,generation,expires_at,released_at FROM addresses WHERE address=?1")
    .bind(address).first<AddressRow>();
  if (existing) {
    if (existing.kind === "tmpaddr" &&
        (existing.released_at !== null || (existing.expires_at !== null && existing.expires_at <= Date.now()))) {
      throw AppError.conflict("address_expired");
    }
    if (existing.state === "retired") {
      diagnostic.fail("state");
      throw AppError.conflict("address_retired");
    }
    const mine = await db.prepare("SELECT 1 AS mine FROM addresses WHERE address=?1 AND owner_iss=?2 AND owner_sub=?3")
      .bind(address, user.iss, user.sub).first();
    if (!mine) {
      diagnostic.fail("state");
      throw AppError.conflict("address_unavailable");
    }
    if (existing.state === "active") {
      if (user.profile && user.profile.kind !== "lease") await claimLease(db, user, user.profile, address, "write");
      diagnostic.enter("response_encode");
      return Response.json({ address, state: "active", created_at: iso(existing.created_at), request_id: requestId });
    }
    if (existing.state === "deleting") {
      diagnostic.fail("state");
      throw AppError.conflict("address_deleting");
    }
    if (existing.state === "provisioning") {
      diagnostic.enter("response_encode");
      return Response.json({ address, state: "pending", created_at: iso(existing.created_at), request_id: requestId }, { status: 202 });
    }
  } else {
    await allocateAddress(db, user, address, part, registration, diagnostic);
  }

  diagnostic.enter("d1_claim");
  const claim = await db.prepare("UPDATE addresses SET state='provisioning',next_reconcile_at=0 WHERE address=?1 AND owner_iss=?2 AND owner_sub=?3 AND state='pending'")
    .bind(address, user.iss, user.sub).run();
  if (claim.meta.changes !== 1) {
    diagnostic.enter("response_encode");
    return Response.json({ address, state: "pending", request_id: requestId }, { status: 202 });
  }
  const { id, duplicates } = await provisionRoute(env, db, user, address, requestId, trace, diagnostic);
  const row = await activateAddress(db, user, address, id, duplicates, diagnostic);
  diagnostic.enter("response_encode");
  if (user.profile && user.profile.kind !== "lease") await claimLease(db, user, user.profile, address, "write");
  return Response.json({ address, state: row.state, created_at: iso(row.created_at), request_id: requestId }, { status: 201 });
}

async function allocateAddress(db: MailDatabase, user: Principal, address: string, part: string,
  registration: ReturnType<typeof addressRegistration>, diagnostic: AddressDiagnostics): Promise<void> {
  diagnostic.enter("d1_allocate");
  const count = (await db.prepare("SELECT COUNT(*) AS n FROM addresses WHERE state!='retired' AND kind=?1")
    .bind(registration.kind).first<{ n: number }>())?.n ?? 0;
  if (count >= USER_ADDRESS_CAPACITY) {
    diagnostic.fail("state");
    throw AppError.conflict("capacity_exhausted");
  }
  const createdAt = Date.now();
  const allocation = db.prepare(`WITH slots(slot) AS (VALUES(0),(1),(2),(3),(4),(5),(6),(7),(8),(9)) INSERT INTO addresses(address,local_part,owner_iss,owner_sub,slot,cf_rule_id,state,created_at,kind,generation,expires_at) SELECT ?1,?2,?3,?4,slots.slot,NULL,'pending',?5,?6,?7,?8 FROM slots WHERE ${sessionFilter(user)} AND NOT EXISTS (SELECT 1 FROM addresses a WHERE a.owner_iss=?3 AND a.owner_sub=?4 AND a.slot=slots.slot AND a.kind=?6 AND a.state!='retired') ORDER BY slots.slot LIMIT 1`)
    .bind(address, part, user.iss, user.sub, createdAt, registration.kind, registration.generation, registration.expires_at);
  const statements = [allocation];
  if (user.profile && user.profile.kind !== "lease") {
    statements.push(reserveCreatedStatement(db, user, user.profile, address, registration.generation, createdAt));
  }
  try {
    await db.batch(statements);
  } catch (error) {
    diagnostic.fail("d1");
    const message = `${String(error)} ${error instanceof Error ? String(error.cause) : ""}`;
    const code = ["address_limit", "tmpaddr_limit", "capacity_exhausted"].find((code) => message.includes(code));
    throw AppError.conflict(code ?? "address_unavailable");
  }
  if (!await currentAddress(db, user, address)) {
    diagnostic.fail("state");
    throw AppError.conflict("address_limit");
  }
}

async function provisionRoute(env: Env, db: MailDatabase, user: Principal, address: string, requestId: string, trace: Trace,
  diagnostic: AddressDiagnostics): Promise<{ id: string; duplicates: boolean }> {
  diagnostic.enter("routing_list");
  const start = Date.now();
  let rules;
  try {
    rules = await rulesForAddress(env, address);
    trace.phase(requestId, "routing_list", true, Date.now() - start);
  } catch (error) {
    trace.phase(requestId, "routing_list", false, Date.now() - start);
    if (error instanceof RoutingFailure) diagnostic.fail(error.kind, error.status);
    throw GENERIC_SERVICE_ERROR();
  }
  const enabled = rules.find((rule) => rule.enabled === true);
  if (enabled) return { id: enabled.id, duplicates: rules.length > 1 };
  // A disabled exact rule cannot be activated or replaced by an additional provider rule.
  if (rules.length > 0) {
    diagnostic.fail("state");
    throw new AppError(503, "routing_unavailable");
  }
  diagnostic.enter("routing_create");
  const createStart = Date.now();
  try {
    const id = await createRule(env, address);
    trace.routingCreate(requestId, true, undefined, undefined, Date.now() - createStart);
    return { id, duplicates: false };
  } catch (error) {
    const failure = error instanceof RoutingFailure ? error : new RoutingFailure("request");
    trace.routingCreate(requestId, false, failure.status, failure.providerCode, Date.now() - createStart);
    // A failed exchange might still have created a route. Never turn ambiguity into a DELETE.
    await flagActive(db, address, user).catch(() => {});
    diagnostic.fail(failure.kind, failure.status, failure.providerCode);
    throw failure.capacity ? AppError.conflict("capacity_exhausted") : new AppError(503, "routing_unavailable");
  }
}

async function activateAddress(db: MailDatabase, user: Principal, address: string, id: string, duplicates: boolean,
  diagnostic: AddressDiagnostics): Promise<AddressRow> {
  diagnostic.enter("d1_activate");
  let noChange = false;
  try {
    const transition = await db.prepare("UPDATE addresses SET state='active',cf_rule_id=?1,needs_reconcile=MAX(needs_reconcile,?2) WHERE address=?3 AND owner_iss=?4 AND owner_sub=?5 AND state='provisioning'")
      .bind(id, Number(duplicates), address, user.iss, user.sub).run();
    noChange = transition.meta.changes === 0;
  } catch {
    // A D1 transport failure cannot prove the guarded UPDATE was not committed.
  }
  diagnostic.enter("d1_readback");
  const row = await currentAddress(db, user, address).catch(() => null);
  if (!row) throw PROVISION_UNKNOWN();
  if (row.state === "active" && row.cf_rule_id !== id) await flagActive(db, address, user).catch(() => {});
  if (row.state === "active" && row.cf_rule_id === id) return row;
  if (noChange && (row.state === "deleting" || row.state === "retired")) {
    diagnostic.fail("state");
    throw AppError.conflict("address_state_changed");
  }
  throw PROVISION_UNKNOWN();
}

export async function addAddress(request: Request, env: Env, user: Principal, requestId: string, trace: Trace): Promise<Response> {
  const diagnostic = new AddressDiagnostics();
  const enabled = env.ADDRESS_DIAGNOSTICS === "v1" && env.MAIL_DOMAIN === "mail-staging.moesegfault.dev";
  try {
    const response = await addAddressImpl(request, env, user, requestId, trace, diagnostic);
    if (enabled) response.headers.set("x-amail-address-diag", diagnostic.header(true));
    return response;
  } catch (error) {
    if (!enabled) throw error;
    const response = problem(requestId, error instanceof AppError ? error : GENERIC_SERVICE_ERROR());
    response.headers.set("x-amail-address-diag", diagnostic.header(false));
    return response;
  }
}

export async function deleteAddress(request: Request, env: Env, user: Principal, requestId: string): Promise<Response> {
  const input = asObject(await jsonBody(request));
  if (!input || typeof input.address !== "string") {
    throw AppError.bad("invalid_json");
  }
  const address = asciiLowerCase(input.address);
  if (!validRoutingAddress(address)) throw AppError.bad("invalid_address");
  const db = env.MAIL_DB;
  if (user.profile) await authorizedAddress(db, user, address, true);
  const row = await currentAddress(db, user, address);
  if (!row) throw AppError.notFound();
  const pending = () => Response.json({ state: "deleting", request_id: requestId }, { status: 202 });
  if (row.state === "retired") return pending();
  const transition = await db.prepare(`UPDATE addresses SET state='deleting',next_reconcile_at=-1 WHERE address=?1 AND owner_iss=?2 AND owner_sub=?3 AND state!='retired' AND ${addressFilter(user, "addresses", true)} RETURNING address`)
    .bind(address, user.iss, user.sub).first();
  if (!transition) throw AppError.conflict("mailbox_lease_required");
  const current = await currentAddress(db, user, address);
  if (!current) throw AppError.notFound();
  // A provisioning attempt can still be creating a rule. Cron owns that uncertainty.
  if (current.cf_rule_id !== null || row.state !== "provisioning") {
    const budget = new RoutingBudget();
    const ingress = ingressWorker(env);
    const rules = (await ruleInventory(env, budget)).forAddress(address, ingress, current.cf_rule_id);
    for (const { id } of rules) {
      if (!budget.canDelete()) return pending();
      await deleteOwnedRule(env, address, ingress, id, budget, db);
    }
    await db.prepare("UPDATE addresses SET state='retired',cf_rule_id=NULL,needs_reconcile=1,next_reconcile_at=-1 WHERE address=?1 AND owner_iss=?2 AND owner_sub=?3 AND state='deleting'")
      .bind(address, user.iss, user.sub).run();
  }
  return pending();
}

type RepairRow = Pick<AddressRow, "address" | "state" | "cf_rule_id" | "created_at">;

async function claimRepairs(db: MailDatabase, scanAt: number, limit: number): Promise<RepairRow[]> {
  const { results } = await db.prepare("SELECT address,state,cf_rule_id,created_at FROM addresses WHERE (state IN ('provisioning','deleting') OR needs_reconcile=1) AND next_reconcile_at<=?1 ORDER BY next_reconcile_at ASC,created_at ASC,address ASC LIMIT 30")
    .bind(scanAt).all<RepairRow>();
  const claimed: RepairRow[] = [];
  for (const row of results.slice(0, limit)) {
    const { meta } = await db.prepare("UPDATE addresses SET next_reconcile_at=?1 WHERE address=?2 AND state=?3 AND next_reconcile_at<=?4 AND (state IN ('provisioning','deleting') OR needs_reconcile=1)")
      .bind(scanAt + REPAIR_WINDOW_MS, row.address, row.state, scanAt).run();
    if (meta.changes === 1) claimed.push(row);
  }
  return claimed;
}

async function deferRepairs(db: MailDatabase, rows: RepairRow[], scanAt: number, turn: AddressMaintenanceTurn): Promise<void> {
  turn.ensureRemaining?.(rows.length);
  for (const row of rows) {
    await db.prepare("UPDATE addresses SET next_reconcile_at=?1 WHERE address=?2 AND state=?3 AND next_reconcile_at=?4 AND (state IN ('provisioning','deleting') OR needs_reconcile=1)")
      .bind(scanAt - 1, row.address, row.state, scanAt + REPAIR_WINDOW_MS).run();
  }
}

function placeholders(count: number): string {
  return Array.from({ length: count }, (_, i) => `?${i + 1}`).join(",");
}

// Only provider-positive evidence may rearm a retired lifetime; never inspect all tombstones.
async function discoverRetired(env: Env, inventory: CompleteRuleInventory, ingress: string, db: MailDatabase): Promise<boolean> {
  if (typeof env.MAIL_DOMAIN !== "string") throw new Error("routing_domain_missing");
  const candidates = inventory.retiredCandidates(env.MAIL_DOMAIN);
  let anomaly = false;
  for (let i = 0; i < candidates.length; i += 50) {
    const keys = candidates.slice(i, i + 50);
    const { results } = await db.prepare(`SELECT address,state FROM addresses WHERE address IN (${placeholders(keys.length)})`)
      .bind(...keys).all<Pick<RepairRow, "address" | "state">>();
    if (results.length !== keys.length) anomaly = true;
    const retired: string[] = [];
    for (const row of results) {
      try {
        inventory.forAddress(row.address, ingress);
        if (row.state === "retired") retired.push(row.address);
      } catch {
        anomaly = true;
      }
    }
    if (retired.length > 0) {
      await db.prepare(`UPDATE addresses SET needs_reconcile=1,next_reconcile_at=-1 WHERE state='retired' AND needs_reconcile=0 AND address IN (${placeholders(retired.length)})`)
        .bind(...retired).run();
    }
  }
  return anomaly;
}

async function repairAddress(env: Env, row: RepairRow, inventory: CompleteRuleInventory, ingress: string,
  budget: RoutingBudget, db: MailDatabase, turn: AddressMaintenanceTurn): Promise<boolean> {
  const rules = inventory.forAddress(row.address, ingress, row.cf_rule_id);
  if (row.state === "active") {
    const saved = row.cf_rule_id;
    if (saved === null) return true;
    const committed = rules.find((rule) => rule.id === saved);
    if (committed?.enabled !== true) {
      if (committed) turn.note?.("committed_route_disabled");
      return true;
    }
    for (const { id } of rules) {
      if (id === saved) continue;
      if (!budget.canDelete()) return false;
      await deleteOwnedRule(env, row.address, ingress, id, budget, db);
    }
    await db.prepare("UPDATE addresses SET needs_reconcile=0 WHERE address=?1 AND state='active' AND cf_rule_id=?2")
      .bind(row.address, saved).run();
    return true;
  }
  if (row.state === "provisioning") {
    const enabled = rules.find((rule) => rule.enabled === true);
    if (enabled) {
      const duplicate = rules.length > 1;
      if (duplicate) {
        await db.prepare("UPDATE addresses SET needs_reconcile=1 WHERE address=?1 AND state='provisioning'")
          .bind(row.address).run();
      }
      const { meta } = await db.prepare("UPDATE addresses SET state='active',cf_rule_id=?1,needs_reconcile=MAX(needs_reconcile,?2) WHERE address=?3 AND state='provisioning'")
        .bind(enabled.id, Number(duplicate), row.address).run();
      if (meta.changes === 0 && duplicate) {
        await db.prepare("UPDATE addresses SET needs_reconcile=1 WHERE address=?1 AND state='active'").bind(row.address).run();
      }
    } else if (rules.length > 0) {
      turn.note?.("provisioning_route_disabled");
    } else if (row.created_at < Date.now() - 10 * 60_000) {
      if (!budget.canInventory()) return false;
      const fresh = await ruleInventory(env, budget);
      if (fresh.forAddress(row.address, ingress, row.cf_rule_id).length === 0) {
        await db.prepare("UPDATE addresses SET state='pending',needs_reconcile=0 WHERE address=?1 AND state='provisioning'")
          .bind(row.address).run();
      }
    }
    return true;
  }
  if (row.state === "pending") {
    const sql = rules.length === 0
      ? "UPDATE addresses SET needs_reconcile=0 WHERE address=?1 AND state='pending'"
      : "UPDATE addresses SET state='provisioning',next_reconcile_at=0 WHERE address=?1 AND state='pending'";
    await db.prepare(sql).bind(row.address).run();
    return true;
  }
  if (row.state !== "deleting" && row.state !== "retired") return true;
  for (const { id } of rules) {
    if (!budget.canDelete()) return false;
    await deleteOwnedRule(env, row.address, ingress, id, budget, db);
  }
  const sql = row.state === "deleting"
    ? "UPDATE addresses SET state='retired',cf_rule_id=NULL,needs_reconcile=1,next_reconcile_at=-1 WHERE address=?1 AND state='deleting'"
    : "UPDATE addresses SET needs_reconcile=0 WHERE address=?1 AND state='retired'";
  await db.prepare(sql).bind(row.address).run();
  return true;
}

function routingFailure(error: unknown): RoutingFailure {
  return error instanceof RoutingFailure ? error : new RoutingFailure("request");
}

export async function reconcileAddresses(env: Env, db: MailDatabase = env.MAIL_DB, turn: AddressMaintenanceTurn = {}): Promise<void> {
  const scanAt = Date.now();
  const budget = new RoutingBudget(turn.routingDeadline);
  const claimed = await claimRepairs(db, scanAt, MAX_REPAIRS);
  const ingress = ingressWorker(env);
  let inventory;
  try {
    // Use the full inventory even when no journal row is due.
    inventory = await ruleInventory(env, budget);
  } catch (error) {
    const failure = routingFailure(error);
    if (failure.deferred || failure.timeout) await deferRepairs(db, claimed, scanAt, turn);
    if (failure.deferred || failure.timeout) throw failure;
    throw new Error("routing_list_failed");
  }
  let failed = await discoverRetired(env, inventory, ingress, db);
  if (claimed.length < MAX_REPAIRS) claimed.push(...await claimRepairs(db, scanAt, MAX_REPAIRS - claimed.length));
  if (claimed.length === MAX_REPAIRS) turn.note?.("address_batch_full");
  for (const [index, row] of claimed.entries()) {
    try {
      turn.admit?.();
      turn.ensureRemaining?.(claimed.length - index + MAX_REPAIR_SQL);
    } catch (error) {
      await deferRepairs(db, claimed.slice(index), scanAt, turn);
      throw error;
    }
    const submitted = budget.submitted;
    let attempted: boolean;
    try {
      attempted = await repairAddress(env, row, inventory, ingress, budget, db, turn);
    } catch (error) {
      const failure = routingFailure(error);
      if (failure.deferred || turn.isDeferred?.(error)) {
        // Once submitted, aborting cannot undo a GET or DELETE already received.
        await deferRepairs(db, claimed.slice(index + Number(budget.submitted !== submitted)), scanAt, turn);
        throw error;
      }
      if (turn.isDatabaseDeferred?.(error)) throw error;
      failed = true;
      continue;
    }
    if (!attempted) {
      await deferRepairs(db, [row], scanAt, turn);
      failed = true;
    }
  }
  if (failed) throw new Error("routing_repair_incomplete");
}
