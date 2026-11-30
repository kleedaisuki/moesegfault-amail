import assert from "node:assert/strict";
import { generateKeyPairSync, sign } from "node:crypto";
import test from "node:test";
import { build } from "esbuild";

const files = ["auth", "telemetry", "trace"];
const output = await build({
  entryPoints: files.map((file) => `src/${file}.ts`),
  bundle: true,
  write: false,
  outdir: ".",
  format: "esm",
});
const modules = Object.fromEntries(await Promise.all(output.outputFiles.map(async ({ path, contents }) => [
  path.split("/").at(-1).replace(/\.js$/, ""),
  await import(`data:text/javascript;base64,${Buffer.from(contents).toString("base64")}`),
])));
const { authenticate } = modules.auth;
const { acceptTelemetry } = modules.telemetry;
const { Trace } = modules.trace;

test("OIDC verifies signed claims against the configured realm and refreshes a missing kid once", async (t) => {
  const issuer = "https://identity-staging.moesegfault.dev";
  const clientId = "amail-cli-staging";
  const env = { IDENTITY_ISSUER: issuer, OIDC_CLIENT_ID: clientId };
  const { privateKey, publicKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
  const jwk = { ...publicKey.export({ format: "jwk" }), kid: "current", alg: "RS256", use: "sig" };
  const requests = [];
  t.mock.method(globalThis, "fetch", async (url) => {
    requests.push(String(url));
    if (String(url) === `${issuer}/.well-known/openid-configuration`) {
      return Response.json({ issuer, jwks_uri: `${issuer}/jwks` });
    }
    if (String(url) === `${issuer}/jwks`) {
      return Response.json({ keys: [requests.length === 2 ? { ...jwk, kid: "old" } : jwk] });
    }
    throw new Error("unexpected discovery egress");
  });
  const encode = (value) => Buffer.from(JSON.stringify(value)).toString("base64url");
  const request = (metadata = {}, override = {}, signInput = (value) => value, encodePayload = encode) => {
    const payload = {
      iss: issuer, sub: "synthetic-identity", aud: clientId, token_use: "access",
      exp: Math.floor(Date.now() / 1000) + 120, ...override,
    };
    const input = `${encode({ alg: "RS256", kid: "current", ...metadata })}.${encodePayload(payload)}`;
    const signature = sign("RSA-SHA256", Buffer.from(signInput(input)), privateKey).toString("base64url");
    return new Request("https://synthetic.invalid", { headers: { authorization: `Bearer ${input}.${signature}` } });
  };
  assert.deepEqual(await authenticate(request(), env), {
    iss: issuer, sub: "synthetic-identity", profile: null, enrollment_fence: false,
  });
  assert.equal(requests.length, 4);
  for (const input of [
    request({}, { aud: "another-client" }),
    request({}, { token_use: "id" }),
    request({}, { exp: 0 }),
    request({}, { exp: 4_294_967_296 }),
    request({}, { nbf: "invalid" }),
    request({}, { nbf: Math.floor(Date.now() / 1000) + 180 }),
    request({}, { iss: "https://identity.moesegfault.dev" }),
    request({ alg: "HS256" }),
    request({}, {}, (value) => `${value}tampered`),
    request({}, {}, (value) => value, (value) =>
      Buffer.from(`{"\\u0073ub":"ignored",${JSON.stringify(value).slice(1)}`).toString("base64url")),
  ]) {
    await assert.rejects(authenticate(input, env), { status: 401, code: "unauthorized" });
  }
  assert.equal(requests.length, 4, "wrong claims/signature do not consume new OIDC fetches");
});

test("strict telemetry rejects undocumented fields and only queues reconstructed phase failures", async () => {
  const trace = new Trace();
  const requestId = "00000000-0000-4000-8000-000000000001";
  const event = {
    operation: "messages.list", trace_id: "0123456789abcdef0123456789abcdef",
    span_id: "abcdef0123456789", correlation_id: requestId, status: 200,
    duration_ms: 8, bytes_bucket: 64, elapsed_ms: 14, phase: "response_body", error_kind: "decode",
  };
  const upload = (value) => new Request("https://synthetic.invalid/v1/telemetry/attempts", {
    method: "POST", body: JSON.stringify({ events: [value] }),
  });
  await assert.rejects(acceptTelemetry(upload({ ...event, custom: "rejected" }), requestId, trace, true),
    { status: 400, code: "invalid_json" });
  const repeated = new Request("https://synthetic.invalid/v1/telemetry/attempts", {
    method: "POST", body: `{"events":[],"events":[${JSON.stringify(event)}]}`,
  });
  await assert.rejects(acceptTelemetry(repeated, requestId, trace, true),
    { status: 400, code: "invalid_json" });
  assert.deepEqual(await (await acceptTelemetry(upload(event), requestId, trace, true)).json(),
    { accepted: 1, request_id: requestId });
  const [record] = trace.takeEvents();
  assert.equal(record.outcome, "phase_failure");
  assert.equal(record.client_error_kind, "decode");
  assert.equal(record.http_status, 200);
  assert.equal(record.duration_ms, 14);
  assert.equal(record.request_id, requestId);
});
