import type { Env } from "./common";
import { decodeMailTraceRecord } from "./trace-record";

export type Operation =
  | "health" | "inbound" | "addresses_list" | "addresses_add" | "addresses_delete"
  | "messages_list" | "messages_search" | "search_poll" | "semantic_status" | "semantic_change"
  | "messages_send" | "messages_get" | "messages_archive" | "messages_mark" | "messages_delete"
  | "billing_status" | "billing_session_create" | "billing_session_status"
  | "telemetry_upload" | "unknown" | "maintenance";

export type Phase =
  | "d1_read" | "d1_write" | "r2_write" | "provider_send" | "routing_list" | "routing_create" | "billing_http"
  | "maintenance_addresses" | "maintenance_outbound" | "maintenance_embeddings" | "maintenance_storage"
  | "maintenance_deleted" | "maintenance_orphans" | "maintenance_search" | "maintenance_abuse" | "maintenance_billing";

export type DiagnosticCode =
  | "routing_reconciliation_failed" | "outbound_reconciliation_failed" | "semantic_index_retry_failed"
  | "storage_ledger_reconciliation_failed" | "deleted_message_cleanup_failed" | "orphan_object_cleanup_failed"
  | "search_job_cleanup_failed" | "abuse_data_cleanup_failed" | "address_reconciliation_batch_full"
  | "non_enabled_committed_routing_rule" | "non_enabled_provisioning_routing_rule" | "semantic_document_quarantined"
  | "semantic_provider_cooldown" | "storage_ledger_state_deferred" | "maintenance_budget_deferred"
  | "maintenance_deadline_deferred" | "billing_reconciliation_failed";

export type ClientPhase = "auth" | "transport" | "response_body" | "complete";
export type ClientErrorKind = "credential_unavailable" | "timeout" | "connect" | "body" | "decode" | "request" | "other";

type Outcome = "success" | "client_error" | "server_error" | "phase_failure";
type ErrorCode = "invalid_request" | "unauthorized" | "forbidden" | "not_found" | "conflict" | "rate_limited"
  | "service_unavailable" | "other_client" | "other_server" | "dependency_failure" | "resource_deferred";

interface Event {
  schema_version: 1;
  event_id: string;
  service: "mail_api" | "mail_cli";
  operation: Operation;
  phase: Phase | "operation_exit" | "request_exit" | "scheduled_exit" | "maintenance";
  trace_id: string;
  span_id?: string;
  parent_span_id?: string;
  linked_trace_id?: string;
  linked_span_id?: string;
  request_id?: string;
  outcome: Outcome;
  error_code?: ErrorCode;
  http_status_class?: number;
  duration_ms_bucket: number;
  occurred_at_ms?: number;
  duration_ms?: number;
  request_bytes_bucket?: number;
  response_bytes_bucket?: number;
  provider_http_status?: number;
  provider_error_code?: number;
  diagnostic_code?: DiagnosticCode;
  http_status?: number;
  client_phase?: ClientPhase;
  client_error_kind?: ClientErrorKind;
}

interface Parent {
  trace_id: string;
  span_id: string;
  sampled: boolean;
}

export interface ClientEvent {
  operation: Operation;
  trace_id: string;
  span_id?: string;
  correlation_id?: string;
  status: number;
  duration_ms: number;
  bytes_bucket: number;
  started_at_ms?: number;
  elapsed_ms?: number;
  phase?: ClientPhase;
  error_kind?: ClientErrorKind;
}

export function validHexId(id: string, length: number): boolean {
  return id.length === length && /^[0-9a-f]+$/.test(id) && /[^0]/.test(id);
}

export function parseTraceparent(raw?: string | null): Parent | undefined {
  if (!raw || raw.length !== 55) return;
  const parent = /^00-([a-f0-9]{32})-([a-f0-9]{16})-(00|01)$/.exec(raw);
  if (!parent || !validHexId(parent[1], 32) || !validHexId(parent[2], 16)) return;
  return { trace_id: parent[1], span_id: parent[2], sampled: parent[3] === "01" };
}

function id(): string {
  return crypto.randomUUID().replaceAll("-", "");
}

function spanId(): string {
  return id().slice(0, 16);
}

function bucket(n: number): number {
  return n === 0 ? 0 : 2 ** Math.min(32, Math.ceil(Math.log2(n)));
}

function elapsed(start: number): number {
  return Math.max(0, Date.now() - start);
}

function outcome(status: number): Outcome {
  return status >= 100 && status < 400 ? "success" : status >= 400 && status < 500 ? "client_error" : "server_error";
}

function errorCode(status: number): ErrorCode | undefined {
  switch (status) {
    case 400: return "invalid_request";
    case 401: return "unauthorized";
    case 403: return "forbidden";
    case 404: return "not_found";
    case 409: return "conflict";
    case 429: return "rate_limited";
    case 503: return "service_unavailable";
    default: return outcome(status) === "success" ? undefined : status < 500 ? "other_client" : "other_server";
  }
}

function makeParent(parent: Parent, span = parent.span_id): string {
  return `00-${parent.trace_id}-${span}-${parent.sampled ? "01" : "00"}`;
}

function diagnostic(code: DiagnosticCode): Event {
  return {
    schema_version: 1, event_id: crypto.randomUUID(), service: "mail_api",
    operation: "maintenance", phase: "maintenance", trace_id: id(), span_id: spanId(),
    request_id: crypto.randomUUID(), outcome: "phase_failure", duration_ms_bucket: 0,
    diagnostic_code: code,
    error_code: code === "maintenance_budget_deferred" || code === "maintenance_deadline_deferred"
      ? "resource_deferred" : "dependency_failure",
  };
}

/** Each request has one root, a bounded set of phases, and no user-derived labels. */
export class Trace {
  #parent: Parent = { trace_id: id(), span_id: spanId(), sampled: true };
  #remote: string | undefined;
  #operation: Operation = "unknown";
  readonly #start = Date.now();
  readonly #events: Event[] = [];
  #bytes: number | undefined;
  #authenticated = false;

  authenticated(): void {
    this.#authenticated = true;
  }

  canAnnounce(queueBound: boolean): boolean {
    return this.#authenticated && queueBound;
  }

  acceptParent(raw?: string | null): void {
    const parent = parseTraceparent(raw);
    if (parent) {
      this.#parent.trace_id = parent.trace_id;
      this.#parent.sampled = parent.sampled;
      this.#remote = parent.span_id;
    }
  }

  operation(operation: Operation): void {
    this.#operation = operation;
  }

  measuredRequestBytes(bytes: number): void {
    this.#bytes = bucket(bytes);
  }

  traceparent(): string {
    return makeParent(this.#parent);
  }

  dependency(requestId: string, phase: Phase) {
    const span = spanId();
    const start = Date.now();
    let origin: Parent | undefined;
    let finished = false;
    const finishHttp = (success: boolean, status?: number): void => {
      if (finished) return;
      finished = true;
      const event = this.#phase(requestId, phase, success, elapsed(start), span);
      event.occurred_at_ms = start;
      if (origin) {
        event.trace_id = origin.trace_id;
        event.parent_span_id = origin.span_id;
        event.linked_trace_id = this.#parent.trace_id;
        event.linked_span_id = this.#parent.span_id;
      }
      if (phase === "billing_http" && status !== undefined && status >= 100 && status <= 599) {
        event.provider_http_status = status;
      }
      this.#record(event);
    };
    const dependency = {
      continueFrom: (raw?: string | null) => {
        if (this.#operation === "maintenance" && phase === "billing_http") origin = parseTraceparent(raw);
        return dependency;
      },
      traceparent: () => makeParent(origin ?? this.#parent, span),
      finish: (success: boolean) => finishHttp(success),
      finishHttp,
    };
    return dependency;
  }

  #phase(requestId: string, phase: Phase | "scheduled_exit", success: boolean, duration: number, span = spanId()): Event {
    return {
      schema_version: 1, event_id: crypto.randomUUID(), service: "mail_api", operation: this.#operation,
      phase, trace_id: this.#parent.trace_id, span_id: span, parent_span_id: this.#parent.span_id,
      request_id: requestId, outcome: success ? "success" : "phase_failure",
      error_code: success ? undefined : "dependency_failure",
      duration_ms_bucket: bucket(Math.min(duration, 3_600_000)),
      occurred_at_ms: Math.max(0, Date.now() - duration), duration_ms: duration,
    };
  }

  #record(event: Event, root = false): void {
    if (this.#events.length < (root ? 128 : 127) && decodeMailTraceRecord(event)
      && new TextEncoder().encode(JSON.stringify(event)).length <= 1024) this.#events.push(event);
  }

  exit(requestId: string, status: number): void {
    const duration = elapsed(this.#start);
    this.#record({
      schema_version: 1, event_id: crypto.randomUUID(), service: "mail_api", operation: this.#operation,
      phase: "request_exit", trace_id: this.#parent.trace_id, span_id: this.#parent.span_id,
      parent_span_id: this.#remote, request_id: requestId, outcome: outcome(status), error_code: errorCode(status),
      http_status_class: Math.floor(status / 100), duration_ms_bucket: bucket(Math.min(duration, 3_600_000)),
      occurred_at_ms: this.#start, duration_ms: duration, request_bytes_bucket: this.#bytes,
    }, true);
  }

  scheduledExit(requestId: string, success: boolean): void {
    const event = this.#phase(requestId, "scheduled_exit", success, elapsed(this.#start), this.#parent.span_id);
    event.parent_span_id = undefined;
    event.occurred_at_ms = this.#start;
    this.#record(event, true);
  }

  phase(requestId: string, phase: Phase, success: boolean, durationMs: number): void {
    this.#record(this.#phase(requestId, phase, success, durationMs));
  }

  routingCreate(requestId: string, success: boolean, status: number | undefined, code: number | undefined, durationMs: number): void {
    const event = this.#phase(requestId, "routing_create", success, durationMs);
    event.provider_http_status = status;
    event.provider_error_code = code;
    this.#record(event);
  }

  warning(requestId: string, code: DiagnosticCode): void {
    this.#record({
      ...diagnostic(code), operation: this.#operation, request_id: requestId,
      trace_id: this.#parent.trace_id, parent_span_id: this.#parent.span_id,
    });
  }

  client(attempt: ClientEvent): void {
    const failed = attempt.phase !== undefined && attempt.phase !== "complete";
    const requestId = attempt.correlation_id;
    this.#record({
      schema_version: 1, event_id: crypto.randomUUID(), service: "mail_cli",
      operation: attempt.operation, phase: "operation_exit",
      trace_id: attempt.trace_id, span_id: attempt.span_id,
      request_id: requestId?.length === 36 && /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(requestId)
        ? requestId : undefined,
      outcome: failed ? "phase_failure" : outcome(attempt.status), error_code: failed ? "dependency_failure" : undefined,
      http_status_class: Math.floor(attempt.status / 100), duration_ms_bucket: bucket(attempt.duration_ms),
      response_bytes_bucket: bucket(attempt.bytes_bucket),
      occurred_at_ms: attempt.started_at_ms, duration_ms: attempt.elapsed_ms,
      http_status: attempt.phase !== undefined ? attempt.status : undefined,
      client_phase: attempt.phase, client_error_kind: attempt.error_kind,
    });
  }

  takeEvents(): Event[] {
    return this.#events.splice(0);
  }
}

export async function flushTrace(env: Env, events: Event[]): Promise<void> {
  const queue = env.TRACE_EVENTS;
  if (!queue) return;
  try {
    for (let i = 0; i < events.length; i += 100) {
      await queue.sendBatch(events.slice(i, i + 100).map((body) => ({ body, contentType: "json" })));
    }
  } catch {
    // Queue enqueue ambiguity is not authority to replay.
  }
}

export async function flushMaintenanceTrace(env: Env, events: Event[], codes: readonly DiagnosticCode[], deadline: number): Promise<void> {
  const queue = env.TRACE_EVENTS;
  if (!queue || deadline <= Date.now()) return;
  const records = [...events, ...Array.from(codes, diagnostic)];
  if (records.length === 0 || records.length > 27 || records.some((record) => !decodeMailTraceRecord(record))) return;
  const sizes = records.map((record) => new TextEncoder().encode(JSON.stringify(record)).length);
  const charge = sizes.reduce((sum, size) => sum + size + 513, 4097);
  if (sizes.some((size) => size > 1024) || charge > 240_000) return;
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    await Promise.race([
      queue.sendBatch(records.map((body) => ({ body, contentType: "json" }))),
      new Promise<void>((resolve) => { timer = setTimeout(resolve, Math.max(0, deadline - Date.now())); }),
    ]);
  } catch {
    // A timeout or rejection does not distinguish accepted from undelivered.
  } finally {
    if (timer !== undefined) clearTimeout(timer);
  }
}
