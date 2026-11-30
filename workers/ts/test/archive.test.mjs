import assert from "node:assert/strict";
import test from "node:test";
import {build} from "esbuild";
import {strToU8, unzipSync, zipSync} from "fflate";
import {parse as parseToml} from "smol-toml";

const compiled = await build({entryPoints: ["src/archive.ts"], bundle: true, write: false, format: "esm", platform: "browser"});
const {inboundArchive, parseDraft} = await import(`data:text/javascript;base64,${Buffer.from(compiled.outputFiles[0].contents).toString("base64")}`);
const text = (bytes) => Buffer.from(bytes).toString("utf8");

test("inbound MIME retains first bodies and exact inline assets and validated reply context", async () => {
  const bytes = strToU8([
    'From: =?utf-8?Q?Caf=C3=A9?= <author@example.org>',
    'To: Team: reader@example.org, reader2@example.org;',
    'Subject: =?utf-8?Q?D=C3=A9mo?=', 'Message-ID: <receipt@example.org>',
    'Reply-To: Replies <reply@example.org>', 'In-Reply-To: (parent) <report@example.org>',
    'References: <root@example.org>', '\t<report@example.org>',
    'Content-Type: multipart/mixed; boundary=mail-part', '',
    '--mail-part', 'Content-Type: text/plain; charset=utf-8', 'Content-Transfer-Encoding: quoted-printable', '',
    'Caf=C3=A9',
    '--mail-part', 'Content-Type: text/plain', '', 'Second plain text',
    '--mail-part', 'Content-Type: text/html; charset=utf-8', '',
    '<style>td { color: red; position: absolute }</style><table summary="report"><tr><td><img src="cid:chart" onerror="x()"></td></tr></table>',
    '--mail-part', 'Content-Type: image/png', 'Content-Transfer-Encoding: base64', 'Content-ID: <chart>',
    'Content-Disposition: inline; filename*=utf-8\'\'caf%C3%A9.png', '', 'AAEC/w==',
    '--mail-part--', '',
  ].join("\r\n"));
  const result = await inboundArchive(bytes, "receipt-1", "2026-10-03T00:00:00Z");
  const files = unzipSync(result.archive);
  assert.equal(result.sender, "Café <author@example.org>");
  assert.deepEqual(result.to, ["reader@example.org", "reader2@example.org"]);
  assert.equal(result.subject, "Démo");
  assert.equal(result.bodyText, "Café");
  assert.equal(text(files["body.txt"]), "Café");
  const html = text(files["body.html"]);
  assert.match(html, /<table summary="report"><tbody><tr><td style="color:red">/);
  assert.match(html, /src="cid:chart"/);
  assert.doesNotMatch(html, /onerror|<style|position:absolute/);
  const manifest = parseToml(text(files["manifest.toml"]));
  assert.deepEqual(manifest.references, ["<root@example.org>", "<report@example.org>"]);
  assert.equal(manifest.rfc_message_id, "<receipt@example.org>");
  assert.equal(manifest.reply_to, "reply@example.org");
  assert.equal(manifest.in_reply_to, "<report@example.org>");
  assert.equal(manifest.read, undefined);
  assert.equal(manifest.assets.length, 2);
  assert.equal(manifest.assets[1].filename, "café.png");
  assert.equal(manifest.assets[1].cid, "chart");
  assert.equal(text(files["assets/1-part-1"]), "Second plain text");
  assert.deepEqual([...files["assets/2-caf_.png"]], [0, 1, 2, 255]);
  assert.deepEqual(result.metadata.references, manifest.references);
});

test("malformed or duplicate relations remain unknown while their legacy raw identity survives", async () => {
  const input = [
    'From: author@example.org', 'To: reader@example.org', 'Subject: Demo',
    'Message-ID: <receipt@example.org>', 'Message-ID: <ambiguous@example.org>',
    'Reply-To: Team: a@example.org;', 'In-Reply-To: <a@example.org> <b@example.org>',
    'References: <a@example.org> malformed', '', 'body',
  ].join("\r\n");
  const result = await inboundArchive(strToU8(input), "receipt-2", "2026-10-03T00:00:00Z");
  assert.equal(result.metadata.message_id, "<receipt@example.org>");
  assert.equal(result.bodyText, "body");
  for (const key of ["rfc_message_id", "reply_to", "in_reply_to", "references"]) {
    assert.equal(result.metadata[key], undefined);
  }
});

test("MIME normalizes quoted-printable transport lines and honors the legacy charset aliases", async () => {
  const input = [
    "Subject: Demo", "Content-Type: text/plain; charset=iso8859_1",
    "Content-Transfer-Encoding: quoted-printable", "", "caf=E9  ", "line= ", "two", "",
  ].join("\n");
  const result = await inboundArchive(strToU8(input), "receipt-3", "2026-10-03T00:00:00Z");
  assert.equal(result.bodyText, "café\r\nlinetwo\r\n");
});

test("draft ZIP supports deflate and validates typed manifest, ownership-independent shape and real expansion limit", async () => {
  const manifest = "version=1\nfrom='author@example.org'\nto=['reader@example.org']\nsubject='Demo'\n";
  const archive = (toml, body, extra = {}) => zipSync({"manifest.toml": strToU8(toml), "body.txt": strToU8(body), ...extra}, {level: 6});
  const body = "A text the native deflate stream should decode. ".repeat(200);
  assert.equal((await parseDraft(archive(manifest, body))).text, body);
  const html = "<h3>Report</h3><p>See <a href='https://example.org/'>details</a>.</p>";
  const htmlOnly = zipSync({"manifest.toml": strToU8(manifest), "body.html": strToU8(html)}, {level: 6});
  assert.equal((await parseDraft(htmlOnly)).text, "### Report\n\nSee [details][1].\n\n[1]: https://example.org/\n");
  await assert.rejects(parseDraft(archive(manifest.replace("=1", "=1.0"), body)), /manifest_invalid/);
  await assert.rejects(parseDraft(archive(manifest, body, {"../outside": strToU8("x")})), /invalid_path/);
  await assert.rejects(parseDraft(archive(manifest, "x".repeat(13 * 1024 * 1024))), /archive_expanded_size/);
});
