import { WorkerEntrypoint } from "cloudflare:workers";
import { authenticate } from "./auth";
import { AppError, jsonBody, problem } from "./common";
import type { Env, Principal } from "./common";
import { dispatchProfile, isProfileRoute, resolveProfile } from "./profiles";
import { addAddress, deleteAddress, listAddresses } from "./addresses";
import { getMessage, getArchive, markMessage, deleteMessage } from "./messages";
import { dispatchSemantic, isSemanticRoute } from "./semantic";
import { pollSearch, search } from "./search-jobs";
import { sendMessage } from "./send";
import { events, outcomes, sendReceipt, sendingStatus } from "./feedback";
import {
  billingDeviceNavigation, billingStatus, createBillingSession, pollBillingSession, refreshBilling,
} from "./billing";
import { handleInbound } from "./inbound";
import { acceptTelemetry } from "./telemetry";
import { Trace, flushTrace } from "./trace";
import type { Operation } from "./trace";

const apiVersion = "2";
const serviceVersion = "0.3.1";

interface Call {
  request: Request;
  url: URL;
  env: Env;
  user: Principal;
  requestId: string;
  trace: Trace;
  parts: string[];
}

interface Route {
  readonly method: string;
  readonly pattern: readonly string[];
  readonly operation: Operation;
  readonly handle: (call: Call) => Response | Promise<Response>;
  readonly refreshBilling?: boolean;
}

function limit(url: URL): number | undefined {
  const raw = url.searchParams.get("limit");
  if (!raw || !/^\+?[0-9]+(?![\s\S])/.test(raw)) return;
  const value = Number(raw);
  return value <= 0xffff_ffff ? value : undefined;
}

const routes: readonly Route[] = [
  { method: "GET", pattern: ["v1", "billing"], operation: "billing_status",
    handle: ({ env, user, requestId, trace }) => billingStatus(env, user, requestId, trace) },
  { method: "POST", pattern: ["v1", "billing", "sessions"], operation: "billing_session_create",
    handle: ({ request, env, user, requestId, trace }) => createBillingSession(request, env, user, requestId, trace) },
  { method: "GET", pattern: ["v1", "billing", "sessions", ":id"], operation: "billing_session_status",
    handle: ({ env, user, parts, requestId, trace }) => pollBillingSession(env, user, parts[3], requestId, trace) },
  { method: "GET", pattern: ["v1", "addresses"], operation: "addresses_list",
    handle: ({ env, user, requestId }) => listAddresses(env, user, requestId) },
  { method: "POST", pattern: ["v1", "addresses"], operation: "addresses_add", refreshBilling: true,
    handle: ({ request, env, user, requestId, trace }) => addAddress(request, env, user, requestId, trace) },
  { method: "DELETE", pattern: ["v1", "addresses"], operation: "addresses_delete",
    handle: ({ request, env, user, requestId }) => deleteAddress(request, env, user, requestId) },
  { method: "GET", pattern: ["v1", "messages"], operation: "messages_list",
    handle: ({ url, env, user, requestId }) => search(env, user, {
      limit: limit(url), cursor: url.searchParams.get("cursor") ?? undefined,
    }, requestId) },
  { method: "POST", pattern: ["v1", "messages", "search"], operation: "messages_search",
    handle: async ({ request, env, user, requestId }) => search(env, user, await jsonBody(request), requestId) },
  { method: "GET", pattern: ["v1", "messages", "search", "jobs", ":id"], operation: "search_poll",
    handle: ({ env, user, parts, requestId }) => pollSearch(env, user, parts[4], requestId) },
  { method: "POST", pattern: ["v1", "messages", "send"], operation: "messages_send", refreshBilling: true,
    handle: ({ request, env, user, requestId, trace }) => sendMessage(request, env, user, requestId, trace) },
  { method: "GET", pattern: ["v1", "sends", ":key"], operation: "messages_get",
    handle: ({ env, user, parts, requestId }) => sendReceipt(env, user, parts[2], requestId) },
  { method: "GET", pattern: ["v1", "sending", "status"], operation: "messages_get",
    handle: ({ env, user, requestId }) => sendingStatus(env, user, requestId) },
  { method: "GET", pattern: ["v1", "events"], operation: "messages_get",
    handle: ({ request, env, user, requestId }) => events(request, env, user, null, requestId) },
  { method: "GET", pattern: ["v1", "messages", ":id", "events"], operation: "messages_get",
    handle: ({ request, env, user, parts, requestId }) => events(request, env, user, parts[2], requestId) },
  { method: "GET", pattern: ["v1", "messages", ":id", "outcomes"], operation: "messages_get",
    handle: ({ env, user, parts, requestId }) => outcomes(env, user, parts[2], requestId) },
  { method: "GET", pattern: ["v1", "messages", ":id"], operation: "messages_get",
    handle: ({ env, user, parts, requestId }) => getMessage(env, user, parts[2], requestId) },
  { method: "GET", pattern: ["v1", "messages", ":id", "archive"], operation: "messages_archive",
    handle: ({ env, user, parts }) => getArchive(env, user, parts[2]) },
  { method: "PATCH", pattern: ["v1", "messages", ":id"], operation: "messages_mark",
    handle: ({ request, env, user, parts, requestId }) => markMessage(request, env, user, parts[2], requestId) },
  { method: "DELETE", pattern: ["v1", "messages", ":id"], operation: "messages_delete",
    handle: ({ env, user, parts }) => deleteMessage(env, user, parts[2]) },
];

function routeFor(method: string, parts: readonly string[]): Route | undefined {
  return routes.find((route) => method === route.method && parts.length === route.pattern.length
    && route.pattern.every((segment, i) => segment.startsWith(":") || segment === parts[i]));
}

async function dispatch(request: Request, env: Env, requestId: string, trace: Trace): Promise<Response> {
  const url = new URL(request.url);
  const path = url.pathname;
  const method = request.method;
  if (method === "GET" && path === "/health") {
    trace.operation("health");
    return Response.json({ status: "ok", request_id: requestId, version: serviceVersion, api_version: apiVersion });
  }
  if (path === "/billing/device" && (method === "GET" || method === "POST")) {
    return await billingDeviceNavigation(request, env);
  }
  if (path === "/internal/inbound" && method === "POST") {
    return await handleInbound(request, env, requestId, trace);
  }
  if (path.startsWith("/v1/") && request.headers.get("x-amail-api-version") !== apiVersion) {
    throw new AppError(426, "required_client_version");
  }

  const user = await authenticate(request, env);
  trace.authenticated();
  trace.acceptParent(request.headers.get("traceparent"));
  const parts = path.replace(/^\/+|\/+$/g, "").split("/");
  if (method === "POST" && parts[0] === "v1" && parts[1] === "telemetry"
    && (parts.length === 2 || (parts.length === 3 && parts[2] === "attempts"))) {
    trace.operation("telemetry_upload");
    const strict = parts.length === 3;
    if (strict && !env.TRACE_EVENTS) throw new AppError(503, "service_unavailable");
    return await acceptTelemetry(request, requestId, trace, strict);
  }
  const route = routeFor(method, parts);
  const profileRoute = isProfileRoute(method, path);
  const semanticRoute = isSemanticRoute(method, path);
  const semanticOperation = parts.length === 2 && parts[0] === "v1" && parts[1] === "semantic";
  trace.operation(route?.operation ?? (semanticOperation && method === "GET" ? "semantic_status"
    : semanticOperation && method === "POST" ? "semantic_change" : "unknown"));
  if (!route && !profileRoute && !semanticRoute) throw AppError.notFound();
  if (profileRoute) return await dispatchProfile(request, env, user, path);
  const profile = await resolveProfile(request, env.MAIL_DB, user);
  const enrolled = { ...user, profile, enrollment_fence: true } satisfies Principal;
  if (semanticRoute) return await dispatchSemantic(request, env.MAIL_DB, enrolled);
  if (!route) throw AppError.notFound();
  if (route.refreshBilling) await refreshBilling(env, enrolled, requestId, trace);
  return await route.handle({ request, url, env, user: enrolled, requestId, trace, parts });
}

export default class MailApi extends WorkerEntrypoint<Env> {
  async fetch(request: Request): Promise<Response> {
    const requestId = crypto.randomUUID();
    const trace = new Trace();
    let response: Response;
    try {
      response = await dispatch(request, this.env, requestId, trace);
    } catch (error) {
      response = problem(requestId, error instanceof AppError ? error : new AppError(503, "service_unavailable"));
    }
    const headers = new Headers(response.headers);
    headers.set("x-amail-request-id", requestId);
    headers.set("cache-control", "no-store");
    headers.set("x-amail-api-version", apiVersion);
    if (trace.canAnnounce(!!this.env.TRACE_EVENTS)) headers.set("x-amail-telemetry", "attempts-v1");
    trace.exit(requestId, response.status);
    this.ctx.waitUntil(flushTrace(this.env, trace.takeEvents()));
    return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
  }
}
