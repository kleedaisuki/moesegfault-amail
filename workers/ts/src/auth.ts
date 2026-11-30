import { AppError, asObject, fromBase64Url, utf8 } from "./common";
import type { Env, Principal } from "./common";
import { rejectDuplicateFields } from "./json-wire";

const issuers = new Set([
  "https://identity.moesegfault.dev",
  "https://identity-staging.moesegfault.dev",
]);
const cacheMs = 300_000;
const headerStrings = ["kid", "typ", "cty", "jku", "x5u", "x5t", "x5t#S256", "enc", "zip", "url", "nonce"];
const headerLists = ["x5c", "crit"];
const headerFields = new Set(["alg", "jwk", ...headerStrings, ...headerLists]);
const claimFields = new Set(["iss", "sub", "aud", "exp", "nbf", "token_use"]);

interface SigningKey {
  kid: string;
  n: string;
  e: string;
  kty: string;
  alg?: string | null;
  use?: string | null;
  key_ops?: string[] | null;
}

interface Jwks {
  expires: number;
  keys: SigningKey[];
}

const cache = new Map<string, Jwks>();

function rejected(): AppError {
  return new AppError(401, "unauthorized");
}

function isSigningKey(input: unknown): input is SigningKey {
  const key = asObject(input);
  if (!key) return false;
  return ["kid", "n", "e", "kty"].every((field) => typeof key[field] === "string")
    && (key.alg == null || typeof key.alg === "string")
    && (key.use == null || typeof key.use === "string")
    && (key.key_ops == null || (Array.isArray(key.key_ops) && key.key_ops.every((op) => typeof op === "string")));
}

function compatible(key: SigningKey, kid: string): boolean {
  return key.kid === kid && key.kty === "RSA"
    && (key.alg == null || key.alg === "RS256") && (key.use == null || key.use === "sig")
    && (key.key_ops == null || key.key_ops.includes("verify"));
}

async function jwks(issuer: string, force: boolean): Promise<SigningKey[]> {
  const now = Date.now();
  const hit = cache.get(issuer);
  if (!force && hit && hit.expires > now) return hit.keys;
  const discoveryResponse = await fetch(`${issuer}/.well-known/openid-configuration`);
  if (discoveryResponse.status !== 200) throw rejected();
  const discovery = asObject(await discoveryResponse.json());
  if (discovery?.issuer !== issuer || typeof discovery.jwks_uri !== "string") throw rejected();
  const url = new URL(discovery.jwks_uri);
  if (url.protocol !== "https:" || url.hostname !== new URL(issuer).hostname) throw rejected();
  const keyResponse = await fetch(url);
  if (keyResponse.status !== 200) throw rejected();
  const keys = asObject(await keyResponse.json())?.keys;
  if (!Array.isArray(keys) || keys.length > 32 || !keys.every(isSigningKey)) throw rejected();
  cache.set(issuer, { expires: now + cacheMs, keys });
  return keys;
}

function objectFromSegment(segment: string, fields: ReadonlySet<string>): Record<string, unknown> {
  const raw = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(fromBase64Url(segment));
  const value = asObject(JSON.parse(raw));
  if (!value) throw rejected();
  rejectDuplicateFields(raw, fields);
  return value;
}

function audiencesMatch(aud: unknown, clientId: string): boolean {
  return aud === clientId || (Array.isArray(aud)
    && aud.every((value) => typeof value === "string")
    && aud.includes(clientId));
}

function validNotBefore(claims: Record<string, unknown>, now: number): boolean {
  if (!Object.hasOwn(claims, "nbf")) return true;
  const value = claims.nbf;
  return typeof value === "number" && Number.isFinite(value)
    && value >= 0 && Math.round(value) <= now + 30;
}

function verifyHeader(metadata: Record<string, unknown>): string {
  if (metadata.alg !== "RS256" || typeof metadata.kid !== "string"
    || headerStrings.some((key) => metadata[key] != null && typeof metadata[key] !== "string")
    || headerLists.some((key) => {
      const value = metadata[key];
      return value != null && (!Array.isArray(value) || !value.every((item) => typeof item === "string"));
    })
    || (metadata.jwk != null && !asObject(metadata.jwk))
    || Object.entries(metadata).some(([key, value]) => !headerFields.has(key) && typeof value !== "string")) {
    throw rejected();
  }
  return metadata.kid;
}

export async function authenticate(request: Request, env: Env): Promise<Principal> {
  try {
    const issuer = env.IDENTITY_ISSUER;
    const clientId = env.OIDC_CLIENT_ID;
    if (!issuer || !issuers.has(issuer) || !clientId || clientId === "UNCONFIGURED") throw rejected();
    const authorization = request.headers.get("authorization");
    if (!authorization?.startsWith("Bearer ") || authorization.length > 8199) throw rejected();
    const segments = authorization.slice(7).split(".");
    if (segments.length !== 3) throw rejected();
    const [header, payload, signature] = segments;
    const kid = verifyHeader(objectFromSegment(header, headerFields));
    const matches = (key: SigningKey) => compatible(key, kid);
    const jwk = (await jwks(issuer, false)).find(matches) ?? (await jwks(issuer, true)).find(matches);
    if (!jwk) throw rejected();
    const key = await crypto.subtle.importKey("jwk", {
      kty: "RSA", n: jwk.n, e: jwk.e,
    }, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"]);
    if (!await crypto.subtle.verify("RSASSA-PKCS1-v1_5", key, fromBase64Url(signature), utf8.encode(`${header}.${payload}`))) throw rejected();
    const claims = objectFromSegment(payload, claimFields);
    const now = Math.floor(Date.now() / 1000);
    if (claims.iss !== issuer || typeof claims.sub !== "string" || !claims.sub
      || claims.token_use !== "access" || !audiencesMatch(claims.aud, clientId)
      || typeof claims.exp !== "number" || !Number.isInteger(claims.exp) || claims.exp > 0xffff_ffff || claims.exp < now - 30
      || !validNotBefore(claims, now)) {
      throw rejected();
    }
    return { iss: issuer, sub: claims.sub, profile: null, enrollment_fence: false };
  } catch {
    throw rejected();
  }
}
