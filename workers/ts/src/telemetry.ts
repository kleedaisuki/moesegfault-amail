import { AppError, asObject, jsonBody } from "./common";
import { validHexId } from "./trace";
import { rejectDuplicateFields } from "./json-wire";
import type { ClientErrorKind, ClientEvent, ClientPhase, Operation, Trace } from "./trace";

const operations: Readonly<Record<string, Operation>> = {
  "addresses.list": "addresses_list", "addresses.add": "addresses_add", "addresses.delete": "addresses_delete",
  "messages.list": "messages_list", "messages.search": "messages_search", "messages.search.poll": "search_poll",
  "messages.get": "messages_get", "messages.archive": "messages_archive", "messages.mark": "messages_mark",
  "messages.delete": "messages_delete", "messages.send": "messages_send", "semantic.status": "semantic_status",
  "semantic.change": "semantic_change", "billing.status": "billing_status", "billing.session.create": "billing_session_create",
  "billing.session.status": "billing_session_status",
};
const stringFields = ["span_id", "correlation_id", "phase", "error_kind"];
const numberFields = ["started_at_ms", "elapsed_ms"];
const fields = new Set(["operation", "status", "duration_ms", "bytes_bucket", "trace_id", ...stringFields, ...numberFields]);
const phases = new Set<ClientPhase>(["auth", "transport", "response_body", "complete"]);
const errors = new Set<ClientErrorKind>(["credential_unavailable", "timeout", "connect", "body", "decode", "request", "other"]);

function integer(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0;
}

async function exactJson(request: Request): Promise<unknown> {
  if (!request.body) throw AppError.bad("invalid_json");
  const reader = request.body.getReader();
  let failed = true;
  try {
    const output: string[] = [];
    const text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });
    let size = 0;
    for (;;) {
      const data = await reader.read();
      if (data.done) break;
      if (data.value.byteLength > 256 * 1024 - size) throw AppError.bad("invalid_telemetry");
      size += data.value.byteLength;
      output.push(text.decode(data.value, { stream: true }));
    }
    output.push(text.decode());
    const raw = output.join("");
    const result: unknown = JSON.parse(raw);
    rejectDuplicateFields(raw);
    failed = false;
    return result;
  } catch (error) {
    throw error instanceof AppError ? error : AppError.bad("invalid_json");
  } finally {
    if (failed) {
      // Reader rejection must not block the response or become detached rejection.
      void reader.cancel().catch(() => {});
    }
    reader.releaseLock();
  }
}

function clientShape(value: unknown, strict: boolean) {
  const data = asObject(value);
  if (!data || (strict && Object.keys(data).some((field) => !fields.has(field)))) {
    throw AppError.bad("invalid_json");
  }
  const { operation, trace_id, status, duration_ms, bytes_bucket, phase, error_kind } = data;
  if (typeof operation !== "string" || typeof trace_id !== "string" || !integer(status) || status > 65535
    || !integer(duration_ms) || !integer(bytes_bucket)
    || stringFields.some((field) => data[field] != null && typeof data[field] !== "string")
    || numberFields.some((field) => data[field] != null && !integer(data[field]))
    || (phase != null && !phases.has(phase as ClientPhase))
    || (error_kind != null && !errors.has(error_kind as ClientErrorKind))) {
    throw AppError.bad("invalid_json");
  }
  return {
    operation, trace_id, status, duration_ms, bytes_bucket,
    span_id: (data.span_id ?? undefined) as string | undefined,
    correlation_id: (data.correlation_id ?? undefined) as string | undefined,
    started_at_ms: (data.started_at_ms ?? undefined) as number | undefined,
    elapsed_ms: (data.elapsed_ms ?? undefined) as number | undefined,
    phase: (phase ?? undefined) as ClientPhase | undefined,
    error_kind: (error_kind ?? undefined) as ClientErrorKind | undefined,
  };
}

function clientBoundary({ phase, error_kind, started_at_ms, elapsed_ms, status }: Omit<ClientEvent, "operation">): boolean {
  if (phase === undefined && error_kind === undefined && started_at_ms === undefined && elapsed_ms === undefined) return true;
  if (started_at_ms !== undefined && !Number.isSafeInteger(started_at_ms)) return false;
  if (elapsed_ms === undefined || !Number.isSafeInteger(elapsed_ms)) return false;
  const hadResponse = status >= 100 && status <= 599;
  switch (phase) {
    case "auth": return status === 0 && error_kind === "credential_unavailable";
    case "transport": return status === 0 && error_kind !== undefined && error_kind !== "credential_unavailable";
    case "response_body": return hadResponse && error_kind !== undefined && error_kind !== "credential_unavailable";
    case "complete": return hadResponse && error_kind === undefined;
    default: return false;
  }
}

export async function acceptTelemetry(request: Request, requestId: string, trace: Trace, strict: boolean): Promise<Response> {
  const data = asObject(strict ? await exactJson(request) : await jsonBody(request));
  if (!data || !Array.isArray(data.events) || (strict && Object.keys(data).some((field) => field !== "events"))) {
    throw AppError.bad("invalid_json");
  }
  const events = data.events.map((event: unknown) => clientShape(event, strict));
  if (events.length > 100 || events.some((event) =>
    !Object.hasOwn(operations, event.operation) || event.trace_id.length > 64 || /[^a-fA-F0-9-]/.test(event.trace_id)
    || (event.span_id !== undefined && !validHexId(event.span_id, 16))
    || (event.correlation_id !== undefined && (event.correlation_id.length > 64 || /[^a-zA-Z0-9-]/.test(event.correlation_id)))
    || event.duration_ms > 3_600_000 || event.bytes_bucket > 2 ** 31 || !clientBoundary(event)
  )) {
    throw AppError.bad("invalid_telemetry");
  }
  for (const event of events) {
    if (validHexId(event.trace_id, 32) && (event.status === 0 || (event.status >= 100 && event.status <= 599))) {
      trace.client({ ...event, operation: operations[event.operation] });
    }
  }
  return Response.json({ accepted: events.length, request_id: requestId }, { status: 202 });
}
