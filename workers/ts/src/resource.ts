import { AppError, type MailDatabase, type Principal } from "./common";
import { parseTraceparent } from "./trace";

export const SENDS_PER_MINUTE = 2;
export const GLOBAL_OUTBOUND_RECIPIENTS_PER_DAY = 10_000;
export const OWNER_ADDRESS_PLATFORM_LIMIT = 10;

type Owner = Pick<Principal, "iss" | "sub">;

const TARIFF = {
  free: { outbound: 100, bytes: 200_000_000, addresses: 1, temporary: 3 },
  lite: { outbound: 1_000, bytes: 2_000_000_000, addresses: 3, temporary: 6 },
  plus: { outbound: 5_000, bytes: 10_000_000_000, addresses: 5, temporary: 10 },
} as const;
export type Plan = keyof typeof TARIFF;

export interface ResourceSnapshot {
  plan: Plan;
  billing_owner_id: string;
  authorization_id: string;
  origin_traceparent: string | null;
  overage_budget_micros: number;
  valid_until: number | null;
  authority_updated_at: number;
}

export interface ResourceAccount {
  plan: Plan;
  currency: string;
  included_outbound: number;
  included_storage_bytes: number;
  included_addresses: number;
  grandfathered_addresses: number;
  billing_owner_id: string | null;
  authorization_id: string | null;
  origin_traceparent: string | null;
  overage_budget_micros: number;
  valid_until: number | null;
  authority_updated_at: number;
  period_start: number;
  period_end: number;
  accrued_micros: number;
  reserved_micros: number;
  outbound_accepted: number;
  outbound_reserved: number;
  storage_bytes: number;
  address_count: number;
}

export function accountTemporaryLimit(account: ResourceAccount): number {
  return TARIFF[account.plan]?.temporary ?? TARIFF.free.temporary;
}

export function overageEnabled(account: ResourceAccount): boolean {
  return account.overage_budget_micros > 0
    && account.billing_owner_id !== null && account.authorization_id !== null;
}

export function accountAddressLimits(account: ResourceAccount) {
  const effective = Math.max(account.included_addresses, account.grandfathered_addresses);
  return {
    limit: effective,
    limit_kind: "effective_included_addresses",
    included_limit: account.included_addresses,
    tmpaddr_included_limit: accountTemporaryLimit(account),
    grandfathered_limit: account.grandfathered_addresses,
    effective_included_limit: effective,
    platform_limit: OWNER_ADDRESS_PLATFORM_LIMIT,
    overage_enabled: overageEnabled(account),
  };
}

export function accountSendingAllowance(account: ResourceAccount) {
  return {
    plan: account.plan,
    period_start: account.period_start,
    period_end: account.period_end,
    outbound: {
      meter: "outbound_recipients",
      included: account.included_outbound,
      accepted: account.outbound_accepted,
      reserved: account.outbound_reserved,
      remaining_included: Math.max(0, account.included_outbound - account.outbound_accepted - account.outbound_reserved),
    },
    overage: {
      enabled: overageEnabled(account),
      currency: "USD",
      budget_micros: account.overage_budget_micros,
      accrued_micros: account.accrued_micros,
      reserved_micros: account.reserved_micros,
      remaining_budget_micros: Math.max(0, account.overage_budget_micros - account.accrued_micros - account.reserved_micros),
    },
  };
}

const CURRENT_ENTITLEMENT = `(SELECT included_outbound FROM resource_accounts a
  WHERE a.owner_iss=resource_periods.owner_iss AND a.owner_sub=resource_periods.owner_sub)`;
const RECONCILE_MONTH = `UPDATE resource_periods
  SET included_outbound=MAX(outbound_accepted+outbound_reserved,${CURRENT_ENTITLEMENT}),
      entitlement_outbound=${CURRENT_ENTITLEMENT}
  WHERE owner_iss=?1 AND owner_sub=?2
    AND period_start=unixepoch('now','start of month')
    AND entitlement_outbound!=${CURRENT_ENTITLEMENT}`;

// Advance stock accounting through paid expiry before switching back to Free.
// Outstanding recipient reservations remain tied to their original period/authority.
export async function ensureAccount(database: MailDatabase, user: Owner): Promise<void> {
  const statements = [
    "INSERT OR IGNORE INTO resource_accounts(owner_iss,owner_sub) VALUES(?1,?2)",
    `UPDATE resource_accounts SET accounting_tick=MIN(unixepoch(),COALESCE(valid_until,unixepoch()))
     WHERE owner_iss=?1 AND owner_sub=?2`,
    `UPDATE resource_accounts
     SET plan='free',included_outbound=100,included_storage_bytes=200000000,
         included_addresses=1,overage_budget_micros=0,valid_until=NULL,accounting_tick=unixepoch()
     WHERE owner_iss=?1 AND owner_sub=?2 AND valid_until IS NOT NULL AND valid_until<=unixepoch()`,
    `INSERT OR IGNORE INTO resource_periods
      (owner_iss,owner_sub,period_start,period_end,included_outbound,entitlement_outbound,accounted_at)
     SELECT owner_iss,owner_sub,unixepoch('now','start of month'),unixepoch('now','start of month','+1 month'),
       included_outbound,included_outbound,unixepoch('now','start of month')
     FROM resource_accounts WHERE owner_iss=?1 AND owner_sub=?2`,
    RECONCILE_MONTH,
  ];
  await database.batch(statements.map((sql) => database.prepare(sql).bind(user.iss, user.sub)));
}

export const accrue = ensureAccount;

export async function applySnapshot(database: MailDatabase, user: Owner, snapshot: ResourceSnapshot): Promise<void> {
  if (!Object.hasOwn(TARIFF, snapshot.plan)) throw AppError.bad("billing_plan_invalid");
  const { outbound, bytes, addresses } = TARIFF[snapshot.plan];
  if (snapshot.overage_budget_micros < 0 || !snapshot.billing_owner_id
      || !snapshot.authorization_id || snapshot.authority_updated_at < 0) {
    throw AppError.bad("billing_snapshot_invalid");
  }
  if (snapshot.origin_traceparent !== null && !parseTraceparent(snapshot.origin_traceparent)) {
    throw AppError.bad("invalid_trace_context");
  }

  await ensureAccount(database, user);
  await database.batch([
    database.prepare(`UPDATE resource_accounts
      SET plan=?3,included_outbound=?4,included_storage_bytes=?5,included_addresses=?6,
          billing_owner_id=?7,
          origin_traceparent=CASE WHEN authorization_id IS NOT ?11 THEN ?12 ELSE COALESCE(origin_traceparent,?12) END,
          authorization_id=?11,overage_budget_micros=?8,valid_until=?9,authority_updated_at=?10
      WHERE owner_iss=?1 AND owner_sub=?2 AND authority_updated_at<=?10 AND (billing_owner_id IS NULL OR billing_owner_id=?7)`)
      .bind(user.iss, user.sub, snapshot.plan, outbound, bytes, addresses, snapshot.billing_owner_id,
        snapshot.overage_budget_micros, snapshot.valid_until, snapshot.authority_updated_at,
        snapshot.authorization_id, snapshot.origin_traceparent),
    database.prepare(RECONCILE_MONTH).bind(user.iss, user.sub),
  ]);
}

export async function resourceStatus(database: MailDatabase, user: Owner): Promise<ResourceAccount> {
  await ensureAccount(database, user);
  const account = await database.prepare(`SELECT plan,currency,included_outbound,included_storage_bytes,
    included_addresses,grandfathered_addresses,billing_owner_id,authorization_id,origin_traceparent,
    overage_budget_micros,valid_until,authority_updated_at,period_start,period_end,accrued_micros,
    reserved_micros,outbound_accepted,outbound_reserved,storage_bytes,address_count
    FROM resource_current WHERE owner_iss=?1 AND owner_sub=?2`)
    .bind(user.iss, user.sub).first<ResourceAccount>();
  if (account === null) throw new AppError(503, "resource_account_missing");
  return account;
}

export async function reserveSend(
  database: MailDatabase, user: Owner, idem: string, units: number, originTraceparent?: string | null,
): Promise<void> {
  if (units <= 0) throw AppError.bad("invalid_recipients");
  if (originTraceparent != null && !parseTraceparent(originTraceparent)) {
    throw AppError.bad("invalid_trace_context");
  }
  await ensureAccount(database, user);
  try {
    await database.prepare(`INSERT INTO resource_send_reservations
      (owner_iss,owner_sub,idem_key,period_start,units,authorization_id,origin_traceparent,currency)
      SELECT ?1,?2,?3,period_start,?4,authorization_id,?5,'USD' FROM resource_current
      WHERE owner_iss=?1 AND owner_sub=?2 AND NOT EXISTS(
        SELECT 1 FROM resource_send_reservations r
        WHERE r.owner_iss=?1 AND r.owner_sub=?2 AND r.idem_key=?3)`)
      .bind(user.iss, user.sub, idem, units, originTraceparent ?? null).run();
  } catch (error) {
    if (String(error).includes("outbound_quota_exhausted")) {
      throw new AppError(429, "outbound_quota_exhausted");
    }
    throw error;
  }
  const reservation = await database.prepare(`SELECT units,state FROM resource_send_reservations
    WHERE owner_iss=?1 AND owner_sub=?2 AND idem_key=?3`)
    .bind(user.iss, user.sub, idem).first<{ units: number; state: string }>();
  if (reservation === null) throw new AppError(503, "send_reservation_missing");
  if (reservation.units !== units || reservation.state !== "reserved") {
    throw AppError.conflict("send_reservation_conflict");
  }
}

export async function releaseSend(database: MailDatabase, user: Owner, idem: string): Promise<void> {
  await database.batch([
    database.prepare(`DELETE FROM resource_send_reservations
      WHERE owner_iss=?1 AND owner_sub=?2 AND idem_key=?3 AND state='reserved' AND EXISTS(
        SELECT 1 FROM send_requests s WHERE s.owner_iss=?1 AND s.owner_sub=?2 AND s.idem_key=?3
        AND s.state IN ('preparing','reserving','rejected'))`).bind(user.iss, user.sub, idem),
    database.prepare(`UPDATE send_requests SET quota_reserved=0
      WHERE owner_iss=?1 AND owner_sub=?2 AND idem_key=?3 AND state='preparing'`)
      .bind(user.iss, user.sub, idem),
  ]);
}
