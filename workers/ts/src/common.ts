export type { Trace } from "./trace";

export type MailDatabase = Pick<D1Database, "prepare" | "batch">;

export interface Env {
  MAIL_DB: MailDatabase;
  MAIL_BODIES: R2Bucket;
  IDENTITY_ISSUER?: string;
  OIDC_CLIENT_ID?: string;
  MAIL_DOMAIN?: string;
  MAIL_TMP_DOMAIN?: string;
  CF_ZONE_ID?: string;
  CF_EMAIL_ROUTING_TOKEN?: string;
  INGRESS_SECRET?: string;
  EMAIL_INGRESS_WORKER_NAME?: string;
  ADDRESS_DIAGNOSTICS?: string;
  OPENROUTER_EMBEDDING_MODEL?: string;
  OPENROUTER_API_KEY?: string;
  BILLING_BASE_URL?: string;
  BILLING_SUBSCRIBE_ORIGIN?: string;
  BILLING_RETURN_URL?: string;
  BILLING_SERVICE_KEY?: string;
  EMAIL?: SendEmail;
  OFFICIAL_EMAIL?: SendEmail;
  TRACE_EVENTS?: Queue;
  VERSION_METADATA?: WorkerVersionMetadata;
}

export type InboundSenderRule = { default: "allow" | "forbid"; from: readonly string[] };

export interface Session {
  kind?: "profile" | "lease";
  profile_id: string;
  name: string;
  session_token: string;
  is_user: boolean;
  expires_at: number;
  lease_tokens: Record<string, string>;
  lease_generations?: Record<string, string>;
  inbound_policy?: Readonly<Record<string, InboundSenderRule>>;
}

export interface Principal {
  readonly iss: string;
  readonly sub: string;
  readonly profile?: Session | null;
  readonly enrollment_fence: boolean;
}

export class AppError extends Error {
  constructor(readonly status: number, readonly code: string) {
    super(code);
  }

  static bad(code: string): AppError {
    return new AppError(400, code);
  }

  static conflict(code: string): AppError {
    return new AppError(409, code);
  }

  static notFound(): AppError {
    return new AppError(404, "not_found");
  }
}

export function problem(requestId: string, error: AppError): Response {
  const { status, code } = error;
  return Response.json({
    type: "about:blank", title: code, status, code, detail: code, request_id: requestId,
  }, {
    status,
    headers: { "content-type": "application/problem+json" },
  });
}

export function asObject(value: unknown): Record<string, unknown> | undefined {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : undefined;
}

export async function jsonBody<T = unknown>(request: Request): Promise<T> {
  try {
    return await request.json<T>();
  } catch {
    throw AppError.bad("invalid_json");
  }
}

export function iso(ms: number): string {
  return new Date(ms).toISOString();
}

export function parseDate(input: string): number | undefined {
  const ms = Date.parse(input);
  return Number.isFinite(ms) ? ms : undefined;
}

export const utf8 = new TextEncoder();

export function hex(bytes: Uint8Array): string {
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function validUuid(input: string): boolean {
  return /^(?:[a-fA-F0-9]{32}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}|\{[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}\}|urn:uuid:[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12})(?![\s\S])/.test(input);
}

export function fromBase64Url(value: string): Uint8Array<ArrayBuffer> {
  const rem = value.length % 4;
  const last = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_".indexOf(value.at(-1) ?? "");
  if (/[^A-Za-z0-9_-]/.test(value) || rem === 1
    || (rem === 2 && (last & 15) !== 0) || (rem === 3 && (last & 3) !== 0)) throw new TypeError("invalid base64url");
  return Uint8Array.from(atob(value.replace(/-/g, "+").replace(/_/g, "/")), (char) => char.charCodeAt(0));
}
