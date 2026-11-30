/** Closed allowlists for the existing Mail and reserved-role Queue wire schemas. */
const encoder = new TextEncoder();
const uuidV4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const hex = /^[0-9a-f]+$/;
const isUuid = (value: unknown): boolean => typeof value === "string" && value.length === 36 && uuidV4.test(value);
const isHex = (value: unknown, size: number): boolean =>
  typeof value === "string" && value.length === size && hex.test(value) && /[^0]/.test(value);
const integer = (value: unknown, cap: number): value is number =>
  typeof value === "number" && Number.isSafeInteger(value) && value >= 0 && value <= cap;
const bucket = (value: unknown, cap: number): boolean =>
  integer(value, cap) && (value === 0 || Number.isInteger(Math.log2(value)));
const oneOf = (value: unknown, choices: readonly string[]): boolean =>
  typeof value === "string" && choices.includes(value);

const clientOperations = ["addresses_list", "addresses_add", "addresses_delete", "messages_list",
  "messages_search", "search_poll", "semantic_status", "semantic_change", "messages_send",
  "messages_get", "messages_archive", "messages_mark", "messages_delete", "billing_status",
  "billing_session_create", "billing_session_status"];
const operations = [...clientOperations, "health", "inbound", "telemetry_upload", "unknown", "maintenance"];
const maintenancePhases = ["maintenance_addresses", "maintenance_outbound", "maintenance_embeddings",
  "maintenance_storage", "maintenance_deleted", "maintenance_orphans", "maintenance_search",
  "maintenance_abuse", "maintenance_billing"];
const phases = ["request_exit", "operation_exit", "d1_read", "d1_write", "r2_write", "provider_send",
  "routing_list", "routing_create", "billing_http", "scheduled_exit", "maintenance", ...maintenancePhases];
const clientStatusErrors = ["invalid_request", "unauthorized", "forbidden", "not_found", "conflict",
  "rate_limited", "other_client"];
const serverStatusErrors = ["service_unavailable", "other_server"];
const errorCodes = [...clientStatusErrors, ...serverStatusErrors, "dependency_failure", "resource_deferred"];
const clientPhases = ["auth", "transport", "response_body", "complete"];
const clientErrors = ["credential_unavailable", "timeout", "connect", "body", "decode", "request", "other"];
const deferred = ["maintenance_budget_deferred", "maintenance_deadline_deferred"];
const diagnosticCodes = ["routing_reconciliation_failed", "outbound_reconciliation_failed",
  "semantic_index_retry_failed", "storage_ledger_reconciliation_failed", "deleted_message_cleanup_failed",
  "orphan_object_cleanup_failed", "search_job_cleanup_failed", "abuse_data_cleanup_failed",
  "address_reconciliation_batch_full", "non_enabled_committed_routing_rule",
  "non_enabled_provisioning_routing_rule", "semantic_document_quarantined", "semantic_provider_cooldown",
  "storage_ledger_state_deferred", "billing_reconciliation_failed", ...deferred];
const outcomes = ["success", "client_error", "server_error", "phase_failure"];
const mailFields = ["schema_version", "event_id", "service", "operation", "phase", "trace_id", "span_id",
  "parent_span_id", "linked_trace_id", "linked_span_id", "request_id", "outcome", "error_code",
  "http_status_class", "occurred_at_ms", "duration_ms", "http_status", "client_phase", "client_error_kind",
  "duration_ms_bucket", "request_bytes_bucket", "response_bytes_bucket", "provider_http_status",
  "provider_error_code", "diagnostic_code"];

export const roles = ["apex_abuse", "apex_postmaster", "mail_abuse", "mail_postmaster", "staging_probe"] as const;
export type RoleKind = typeof roles[number];
export const rolePhases = ["digest_accepted", "digest_failed", "destination_failed", "routes_failed", "lease_failed"] as const;
export type RolePhase = typeof rolePhases[number];
const roleRoots = ["email_rejected", "email_accepted", "email_failed", "monitor_failed", "monitor_healthy"] as const;
export type RoleRoot = typeof roleRoots[number];
const roleFields = ["schema_version", "service", "event_id", "trace_id", "span_id", "parent_span_id",
  "code", "role", "count_bucket"];

interface RoleBase {
  schema_version: 1;
  service: "role_monitor";
  event_id: string;
  trace_id: string;
  span_id: string;
  parent_span_id?: string;
  code: RolePhase | RoleRoot;
  role?: RoleKind;
  count_bucket?: number;
}
export type RoleTraceRecord = RoleBase;
type Data = Record<string, unknown>;

function pick(input: Data, fields: readonly string[]): Data | undefined {
  if (Object.keys(input).some((key) => !fields.includes(key))) return;
  const result: Data = {};
  for (const field of fields) {
    if (Object.hasOwn(input, field) && input[field] != null) result[field] = input[field];
  }
  return result;
}

function baseValid(value: Data): boolean {
  return value.schema_version === 1 && isUuid(value.event_id) && isHex(value.trace_id, 32)
    && (value.span_id === undefined || isHex(value.span_id, 16))
    && (value.parent_span_id === undefined
      || (isHex(value.parent_span_id, 16) && value.parent_span_id !== value.span_id));
}

function roleRecord(value: Data): Data | undefined {
  const event = pick(value, roleFields);
  if (!event || !baseValid(event) || event.span_id === undefined
      || (!oneOf(event.code, rolePhases) && !oneOf(event.code, roleRoots))
      || oneOf(event.code, rolePhases) !== (event.parent_span_id !== undefined)
      || (event.role !== undefined && !oneOf(event.role, roles))
      || (event.count_bucket !== undefined && !bucket(event.count_bucket, 2 ** 32))) return;
  switch (event.code) {
    case "email_accepted":
      return event.role !== undefined && event.count_bucket === undefined ? event : undefined;
    case "monitor_healthy":
      return event.role === undefined && event.count_bucket !== undefined ? event : undefined;
    case "digest_accepted":
      return event.role === undefined && integer(event.count_bucket, 8) && event.count_bucket >= 1 ? event : undefined;
    default:
      return event.role === undefined && event.count_bucket === undefined ? event : undefined;
  }
}

function httpStatus(value: unknown): value is number {
  return integer(value, 599) && value >= 100;
}

function statusOutcome(value: Data, legacy: boolean): boolean {
  switch (value.http_status_class) {
    case 0: return legacy && value.outcome === "server_error";
    case 1:
    case 2:
    case 3: return value.outcome === "success";
    case 4: return value.outcome === "client_error";
    case 5: return value.outcome === "server_error";
    default: return false;
  }
}

function clientOutcome(value: Data): boolean {
  const ordinary = value.error_code === undefined && statusOutcome(value, true);
  if (value.client_phase === undefined && value.client_error_kind === undefined) return ordinary;
  if (value.duration_ms === undefined) return false;
  const failure = value.outcome === "phase_failure" && value.error_code === "dependency_failure";
  switch (value.client_phase) {
    case "auth":
      return failure && value.http_status === 0 && value.client_error_kind === "credential_unavailable";
    case "transport":
      return failure && value.http_status === 0 && value.client_error_kind !== undefined
        && value.client_error_kind !== "credential_unavailable";
    case "response_body":
      return failure && httpStatus(value.http_status) && value.client_error_kind !== undefined
        && value.client_error_kind !== "credential_unavailable";
    case "complete":
      return ordinary && httpStatus(value.http_status) && value.client_error_kind === undefined;
    default:
      return false;
  }
}

function validLink(value: Data): boolean {
  const { linked_trace_id, linked_span_id } = value;
  if (linked_trace_id === undefined && linked_span_id === undefined) return true;
  return value.service === "mail_api" && value.operation === "maintenance" && value.phase === "billing_http"
    && isHex(linked_trace_id, 32) && isHex(linked_span_id, 16)
    && !(linked_trace_id === value.trace_id && linked_span_id === value.span_id);
}

function mailCombination(value: Data): boolean {
  const hasParent = value.parent_span_id !== undefined;
  const noProvider = value.provider_http_status === undefined && value.provider_error_code === undefined;
  const noRequestBytes = value.request_bytes_bucket === undefined;
  const noResponseBytes = value.response_bytes_bucket === undefined;
  const noDiagnostic = value.diagnostic_code === undefined;
  const noClass = value.http_status_class === undefined;
  const exactClock = value.occurred_at_ms !== undefined && value.duration_ms !== undefined;

  if (value.service === "mail_cli") {
    return value.phase === "operation_exit" && oneOf(value.operation, clientOperations) && !hasParent
      && clientOutcome(value) && noRequestBytes && !noResponseBytes && noDiagnostic && noProvider;
  }

  if (value.span_id === undefined || value.request_id === undefined) return false;
  const maintenance = value.operation === "maintenance";
  const phaseResult = (value.outcome === "success" && value.error_code === undefined)
    || (value.outcome === "phase_failure" && value.error_code === "dependency_failure");

  switch (value.phase) {
    case "operation_exit":
      return false;
    case "request_exit":
      return !maintenance && noResponseBytes && noDiagnostic && noProvider && statusOutcome(value, false)
        && ((value.outcome === "success" && value.error_code === undefined)
          || (value.outcome === "client_error" && oneOf(value.error_code, clientStatusErrors))
          || (value.outcome === "server_error" && oneOf(value.error_code, serverStatusErrors)));
    case "maintenance":
      return hasParent !== maintenance && value.outcome === "phase_failure"
        && (oneOf(value.diagnostic_code, deferred)
          ? maintenance && value.error_code === "resource_deferred"
          : !noDiagnostic && value.error_code === "dependency_failure")
        && noClass && noRequestBytes && noResponseBytes && noProvider;
    case "scheduled_exit":
      return maintenance && !hasParent && exactClock && value.http_status === undefined && noClass
        && noRequestBytes && noResponseBytes && noDiagnostic && noProvider && phaseResult;
    default: {
      const maintenanceChild = oneOf(value.phase, maintenancePhases);
      const billing = value.phase === "billing_http";
      const routingCreate = value.phase === "routing_create";
      return (!maintenance || maintenanceChild || billing) && (!maintenanceChild || maintenance)
        && (!(billing || maintenanceChild) || exactClock)
        && hasParent && noClass && noRequestBytes && noResponseBytes && noDiagnostic
        && (routingCreate || billing || noProvider) && (routingCreate || value.provider_error_code === undefined)
        && phaseResult;
    }
  }
}

function mailRecord(value: Data): Data | undefined {
  const event = pick(value, mailFields);
  if (!event || !baseValid(event)
      || !oneOf(event.service, ["mail_api", "mail_cli"])
      || !oneOf(event.operation, operations) || !oneOf(event.phase, phases) || !oneOf(event.outcome, outcomes)
      || (event.request_id !== undefined && !isUuid(event.request_id)) || !validLink(event)
      || (event.occurred_at_ms !== undefined && !integer(event.occurred_at_ms, Number.MAX_SAFE_INTEGER))
      || (event.duration_ms !== undefined && !integer(event.duration_ms, Number.MAX_SAFE_INTEGER))
      || (event.error_code !== undefined && !oneOf(event.error_code, errorCodes))
      || (event.client_phase !== undefined && (event.service !== "mail_cli" || !oneOf(event.client_phase, clientPhases)))
      || (event.client_error_kind !== undefined && (event.service !== "mail_cli" || !oneOf(event.client_error_kind, clientErrors)))
      || (event.http_status !== undefined && !(httpStatus(event.http_status)
          && event.http_status_class === Math.trunc(event.http_status / 100)
          || event.http_status === 0 && event.service === "mail_cli" && event.http_status_class === 0))
      || !bucket(event.duration_ms_bucket, 2 ** 22)
      || (event.request_bytes_bucket !== undefined && !bucket(event.request_bytes_bucket, 2 ** 32))
      || (event.response_bytes_bucket !== undefined && !bucket(event.response_bytes_bucket, 2 ** 32))
      || (event.http_status_class !== undefined && !integer(event.http_status_class, 5))
      || (event.provider_http_status !== undefined && !httpStatus(event.provider_http_status))
      || (event.provider_error_code !== undefined && !integer(event.provider_error_code, 2 ** 32 - 1))
      || (event.diagnostic_code !== undefined && !oneOf(event.diagnostic_code, diagnosticCodes))) return;
  return mailCombination(event) ? event : undefined;
}

export function decodeMailTraceRecord(value: unknown): Data | undefined {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return;
  return mailRecord(value as Data);
}

export function decodeRoleTraceRecord(value: RoleTraceRecord): Data | undefined {
  if (encoder.encode(JSON.stringify(value)).length <= 1024) return roleRecord(value as unknown as Data);
}

export function decodeTraceRecord(value: unknown): Data | undefined {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return;
  try {
    if (encoder.encode(JSON.stringify(value)).length > 1024) return;
    const data = value as Data;
    return data.service === "role_monitor" ? roleRecord(data) : mailRecord(data);
  } catch {
    return undefined;
  }
}
