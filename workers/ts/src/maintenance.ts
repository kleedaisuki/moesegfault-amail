import { WorkerEntrypoint } from "cloudflare:workers";
import { cleanupProfiles } from "./profiles";
import { expireTemporaryAddresses, purgeTemporaryAddresses } from "./tmpaddr";
import type { AddressMaintenanceTurn } from "./tmpaddr";
import { reconcileAddresses } from "./addresses";
import { RoutingFailure } from "./routing";
import { maintainBilling } from "./billing";
import { EmbeddingDeferred, reindex } from "./semantic";
import { cleanupSearch } from "./search-jobs";
import { recoverOutbound } from "./accepted";
import { Trace, flushMaintenanceTrace } from "./trace";
import type { DiagnosticCode, Phase } from "./trace";
import type { Env, MailDatabase } from "./common";
import { MaintenanceDeferred, MaintenanceTurn, phaseOrder, phases } from "./maintenance-budget";
import type { MaintenancePhase, PhaseDatabase, PhaseTurn } from "./maintenance-budget";

const failures: Record<MaintenancePhase, DiagnosticCode> = {
  addresses: "routing_reconciliation_failed",
  outbound: "outbound_reconciliation_failed",
  embeddings: "semantic_index_retry_failed",
  storage: "storage_ledger_reconciliation_failed",
  deleted: "deleted_message_cleanup_failed",
  orphans: "orphan_object_cleanup_failed",
  search: "search_job_cleanup_failed",
  abuse: "abuse_data_cleanup_failed",
  billing: "billing_reconciliation_failed",
};

const addressConditions = {
  address_batch_full: "address_reconciliation_batch_full",
  committed_route_disabled: "non_enabled_committed_routing_rule",
  provisioning_route_disabled: "non_enabled_provisioning_routing_rule",
} as const;
const embeddingConditions = {
  document_quarantined: "semantic_document_quarantined",
  provider_cooldown: "semantic_provider_cooldown",
} as const;
const deepOrder = [...Object.values(addressConditions), ...Object.values(embeddingConditions)];

async function expireAbuseData(db: MailDatabase): Promise<void> {
  const cutoffMs = Date.now() - 90 * 86_400_000;
  const cutoffSec = Math.trunc(cutoffMs / 1000);
  await db.prepare("UPDATE send_requests SET sender=NULL,envelope_json=NULL WHERE rowid IN (SELECT rowid FROM send_requests WHERE created_at<?1 AND (sender IS NOT NULL OR envelope_json IS NOT NULL) ORDER BY created_at LIMIT 100)")
    .bind(cutoffMs).run();
  await db.prepare("DELETE FROM provider_events WHERE rowid IN (SELECT rowid FROM provider_events WHERE received_at<?1 ORDER BY received_at LIMIT 100)")
    .bind(cutoffSec).run();
  await db.prepare("DELETE FROM recipient_outcomes WHERE rowid IN (SELECT rowid FROM recipient_outcomes WHERE occurred_at<?1 ORDER BY occurred_at LIMIT 100)")
    .bind(cutoffSec).run();
}

async function reconcileStorage(db: MailDatabase): Promise<void> {
  await db.prepare("UPDATE storage_reservations SET state='indexed' WHERE state='reserved' AND EXISTS(SELECT 1 FROM messages WHERE messages.id=storage_reservations.id)").run();
}

async function collectDeleted(bucket: R2Bucket, db: PhaseDatabase, turn: PhaseTurn): Promise<void> {
  const { results } = await db.prepare("SELECT id,r2_key FROM messages WHERE deleted_at IS NOT NULL AND mailbox_generation='' AND NOT EXISTS (SELECT 1 FROM send_requests s WHERE s.message_id=messages.id AND s.state='accepted') LIMIT 20")
    .all<{ id: string; r2_key: string }>();
  for (const row of results) {
    turn.admit();
    db.ensureRemaining(3);
    await bucket.delete(row.r2_key);
    await bucket.delete(`raw/${row.id}.eml`);
    await db.prepare("DELETE FROM message_text_chunks WHERE message_id=?1").bind(row.id).run();
    await db.prepare("DELETE FROM messages WHERE id=?1 AND deleted_at IS NOT NULL").bind(row.id).run();
    await db.prepare("DELETE FROM storage_reservations WHERE id=?1").bind(row.id).run();
  }
}

async function cleanOrphans(bucket: R2Bucket, db: PhaseDatabase, turn: PhaseTurn): Promise<void> {
  const { results } = await db.prepare("SELECT r.id FROM storage_reservations r LEFT JOIN messages m ON m.id=r.id WHERE m.id IS NULL AND r.mailbox_generation='' AND r.created_at<?1 LIMIT 20")
    .bind(Date.now() - 60 * 60_000).all<{ id: string }>();
  for (const { id } of results) {
    turn.admit();
    db.ensureRemaining(3);
    const send = await db.prepare("SELECT state FROM send_requests WHERE message_id=?1").bind(id).first<{ state: string }>();
    if (send && (send.state === "submitting" || send.state === "unknown" || send.state === "accepted")) continue;
    await bucket.delete(`messages/${id}.zip`);
    await bucket.delete(`raw/${id}.eml`);
    await db.prepare("DELETE FROM message_text_chunks WHERE message_id=?1").bind(id).run();
    await db.prepare("DELETE FROM storage_reservations WHERE id=?1").bind(id).run();
  }
}

function isDeferred(error: unknown, kind: MaintenanceDeferred["kind"]): boolean {
  return error instanceof MaintenanceDeferred && error.kind === kind;
}

async function maintain(
  phase: MaintenancePhase, env: Env, db: PhaseDatabase, turn: PhaseTurn,
  trace: Trace, requestId: string, deep: Set<DiagnosticCode>,
): Promise<void> {
  const admission = {
    admit: () => turn.admit(),
    ensureRemaining: (count: number) => db.ensureRemaining(count),
  };
  const addressTurn: AddressMaintenanceTurn = {
    ...admission,
    routingDeadline: turn.routingDeadline(),
    note: (code) => { deep.add(addressConditions[code]); },
    isDeferred: (error) => isDeferred(error, "deadline"),
    isDatabaseDeferred: (error) => isDeferred(error, "budget"),
  };
  switch (phase) {
    case "addresses":
      await cleanupProfiles(db);
      await expireTemporaryAddresses(db);
      await reconcileAddresses(env, db, addressTurn);
      return;
    case "outbound":
      await recoverOutbound(env, { ...admission, deadlineMs: turn.archiveDeadline() });
      return;
    case "embeddings":
      await reindex(env, db, turn, (condition) => { deep.add(embeddingConditions[condition]); });
      return;
    case "storage":
      await reconcileStorage(db);
      return;
    case "deleted":
      await purgeTemporaryAddresses(env, db, addressTurn);
      await collectDeleted(env.MAIL_BODIES, db, turn);
      return;
    case "orphans":
      await cleanOrphans(env.MAIL_BODIES, db, turn);
      return;
    case "search":
      await cleanupSearch(db);
      return;
    case "abuse":
      await expireAbuseData(db);
      return;
    case "billing":
      await maintainBilling(env, db, trace, requestId);
      return;
  }
}

export default class MailMaintenance extends WorkerEntrypoint<Env> {
  async scheduled(controller: ScheduledController): Promise<void> {
    const invocation = new MaintenanceTurn();
    const trace = new Trace();
    trace.operation("maintenance");
    const requestId = crypto.randomUUID();
    const deep = new Set<DiagnosticCode>();
    const terminal = new Map<MaintenancePhase, DiagnosticCode>();
    for (const phase of phaseOrder(controller.scheduledTime)) {
      const spanName: Phase = `maintenance_${phase}`;
      const span = trace.dependency(requestId, spanName);
      try {
        const { db, turn } = invocation.enter(phase, this.env.MAIL_DB);
        await maintain(phase, { ...this.env, MAIL_DB: db }, db, turn, trace, requestId, deep);
        span.finish(true);
      } catch (error) {
        span.finish(false);
        const deadline = isDeferred(error, "deadline") || error instanceof EmbeddingDeferred
          || (error instanceof RoutingFailure && error.deferred);
        terminal.set(phase, isDeferred(error, "budget") ? "maintenance_budget_deferred"
          : deadline ? "maintenance_deadline_deferred" : failures[phase]);
      }
    }
    trace.scheduledExit(requestId, terminal.size === 0);
    const diagnostics = [
      ...phases.flatMap((phase) => terminal.get(phase) ?? []),
      ...deepOrder.filter((code) => deep.has(code)),
    ];
    await flushMaintenanceTrace(this.env, trace.takeEvents(), diagnostics, Date.now() + 10_000);
  }
}
