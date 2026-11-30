import assert from "node:assert/strict";
import test from "node:test";
import {build} from "esbuild";
import {strToU8, unzipSync, zipSync} from "fflate";
import {parse as parseToml} from "smol-toml";

const compiled = await build({entryPoints: ["src/archive.ts"], bundle: true, write: false, format: "esm", platform: "browser"});
const {inboundArchive, parseDraft} = await import(`data:text/javascript;base64,${Buffer.from(compiled.outputFiles[0].contents).toString("base64")}`);
const text = (bytes) => Buffer.from(bytes).toString("utf8");

test("empty multipart containers retain legacy child defaults without phantom container assets", async () => {
  for (const kind of ["mixed", "alternative", "related", "digest"]) {
    for (const preamble of ["", "Preamble\r\n"]) {
      const source = `Content-Type: multipart/${kind}; boundary=test\r\n\r\n${preamble}--test--\r\n`;
      const result = await inboundArchive(strToU8(source), "empty-part", "2026-10-03T00:00:00Z");
      const files = unzipSync(result.archive);
      assert.equal(result.bodyText, "", kind);
      assert.equal(result.hasText, true, kind);
      assert.equal(result.hasHtml, false, kind);
      assert.equal(text(files["body.txt"]), "", kind);
      const manifest = parseToml(text(files["manifest.toml"]));
      assert.deepEqual(manifest.assets.map(asset => ({...asset})), result.metadata.attachments.map(({cid, ...asset}) =>
        cid === null ? asset : {...asset, cid}), kind);
      if (kind === "digest") {
        assert.equal(result.metadata.attachments.length, 1);
        assert.equal(result.metadata.attachments[0].content_type, "message/rfc822");
        assert.equal(files["assets/1-part-1"].length, 0);
      } else {
        assert.deepEqual(result.metadata.attachments, []);
        assert.deepEqual(Object.keys(files), ["manifest.toml", "body.txt"]);
      }
    }
  }
  const eof = await inboundArchive(strToU8("Content-Type: multipart/mixed; boundary=test\r\n\r\n--test--"),
    "delimiter-eof", "2026-10-03T00:00:00Z");
  assert.equal(eof.metadata.attachments[0].content_type, "multipart/mixed", "no LF means no child was opened");
});

test("MIME base64 requires padded quanta while retaining concatenated strings and trailing bits", async () => {
  const decode = (body) => inboundArchive(strToU8("Content-Type: text/plain; charset=utf-8\r\n" +
    "Content-Transfer-Encoding: base64\r\n\r\n" + body), "encoded-body", "2026-10-03T00:00:00Z");
  for (const [body, expected] of [
    ["", ""], ["SGVsbG8=", "Hello"], ["QUJD", "ABC"], ["QR==", "A"], ["QUJ=", "AB"],
    ["QQ==Qg==", "AB"], ["QQ==QkNE", "ABCD"], ["QUI=Qw==", "ABC"],
    ["QQ==\r\nQg==", "AB"], ["SGVs\t\n\f\r bG8=", "Hello"],
  ]) {
    const result = await decode(body);
    assert.equal(result.bodyText, expected, JSON.stringify(body));
    assert.equal(text(unzipSync(result.archive)["body.txt"]), expected);
    assert.deepEqual(result.metadata.attachments, []);
  }
  for (const body of ["SGVsbG8", "QQ", "QQ=", "Q", "QQ===", "=QQ=", "====", "Q=JD", "SGVs\vbG8=", "SGVs!bG8="]) {
    await assert.rejects(decode(body), undefined, JSON.stringify(body));
  }
});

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

test("archived MIME removes leading header padding and preserves bare quoted recipients", async () => {
  const recipient = '"person, family"@example.org';
  const mime = strToU8([
    'From:\tSender <author@example.org>', `To:\t${recipient}`,
    'Subject:\tQuarterly report', '\twith figures', '', 'text',
  ].join("\r\n"));
  const result = await inboundArchive(mime, "receipt-4", "2026-10-03T00:00:00Z");
  const manifest = parseToml(text(unzipSync(result.archive)["manifest.toml"]));
  assert.equal(result.sender, "Sender <author@example.org>");
  assert.equal(result.subject, "Quarterly report with figures");
  assert.deepEqual(result.to, [recipient]);
  assert.equal(manifest.from, result.sender);
  assert.equal(manifest.subject, result.subject);
  assert.deepEqual(manifest.to, result.to);
});

test("inbound recipient lists preserve the archived Rust projection and whole-field fallback", async () => {
  const fixtures = [
    ['Team: reader@example.org, "Named" <other@example.org>;', ["reader@example.org", "other@example.org"]],
    ["Undisclosed recipients:;", []],
    ['"family, operations"@example.invalid, reader@example.org', null],
    ['reader@example.org, "family, operations"@example.invalid', null],
    ['Team: "family, operations"@example.invalid;', null],
    ['Team: "family, operations"@example.invalid, <owned@example.org>;', ["owned@example.org"]],
    ['"Reader, Example" <"local space"@example.org>, other@example.org',
      ['"local space"@example.org', "other@example.org"]],
    ["a(note)@example.org, b@example.org", ["a@example.org", "b@example.org"]],
    ["name< spaced@example.org > (comment),another@example.org", [" spaced@example.org ", "another@example.org"]],
  ];
  for (const [to, addresses] of fixtures) {
    const mime = strToU8(`From: author@example.org\r\nTo: ${to}\r\nSubject: Compatibility\r\n\r\nbody`);
    const result = await inboundArchive(mime, "recipients", "2026-10-03T00:00:00Z");
    const manifest = parseToml(text(unzipSync(result.archive)["manifest.toml"]));
    assert.deepEqual(result.to, addresses ?? [to], to);
    assert.deepEqual(manifest.to, result.to, to);
  }
});

test("Reply-To is projected only from a single legacy-recognized non-group mailbox", async () => {
  const fixtures = [
    ['"family, operations"@example.invalid, Reader <reader@example.org>', "reader@example.org"],
    ["<reader@example.org> stray-word", undefined],
    [", reader@example.org", undefined],
    ["Team: reader@example.org;", undefined],
    ["Empty:; reader@example.org", undefined],
    ["reader@example.org (Reader)", "reader@example.org"],
  ];
  for (const [reply, expected] of fixtures) {
    const mime = strToU8(`From: author@example.org\r\nReply-To: ${reply}\r\n\r\nbody`);
    const result = await inboundArchive(mime, "reply", "2026-10-03T00:00:00Z");
    const manifest = parseToml(text(unzipSync(result.archive)["manifest.toml"]));
    assert.equal(result.metadata.reply_to, expected, reply);
    assert.equal(manifest.reply_to, expected, reply);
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

test("HTML-only MIME preserves the released Worker plain-text layout", async () => {
  const shortTable = "<table><tr><td>A</td><td>B</td></tr><tr><td>one</td><td>two</td></tr></table>";
  const spans = "<table><tr><th colspan='2'>Header</th></tr><tr><td rowspan='2'>L</td>" +
    "<td>one</td></tr><tr><td>two</td></tr></table>";
  const overhang = "<table><tr><td rowspan=3>A<br>B<br>C<br>D</td><td colspan=2>one</td></tr>" +
    "<tr><td>two</td><td>three</td></tr><tr><td>four</td><td>five</td></tr><tr><td colspan=3>bottom</td></tr></table>";
  const leftWord = "a".repeat(66) + "b".repeat(8), rightWord = "c".repeat(20);
  const longLink = "https://example.org/" + "x".repeat(100);
  const footnote = "[1]: " + longLink;
  const fixtures = [
    ["list", "<h1>Report</h1><p>Done &amp; posted.</p><ul><li>A</li><li>B</li></ul>",
      "# Report\n\nDone & posted.\n* A\n* B\n"],
    ["quote", "<p>Before</p><blockquote><p>Quote <code>x</code></p><p>Another</p></blockquote><p>After</p>",
      "Before\n\n> Quote `x`\n> \n> Another\n\nAfter\n"],
    ["pre", "<pre>A  B\n\n\tC</pre><pre></pre><div>Next<br><br>Last</div>",
      "A  B\n\n        C\n\n\nNext\n\nLast\n"],
    ["table", shortTable, "───┬───\nA  │B  \n───┼───\none│two\n───┴───\n"],
    ["spans", spans, "───────\nHeader \n───┬───\nL  │one\n   ├───\n   │two\n───┴───\n"],
    ["overhang", overhang, [
      "───────┬──────────", "A      │one       ", "B      ├────┬─────", "C      │two │three",
      "D      ├────┼─────", "       │four│five ", "───────┴────┴─────", "bottom            ",
      "──────────────────", "",
    ].join("\n")],
    ["nested", "<table><tr><td>" + shortTable + "</td><td>side</td></tr></table>", [
      "───┬─────┬────", "A  │B    │side", "───┼─────│    ", "one│two  │    ", "───┴─────┴────", "",
    ].join("\n")],
    ["word break", "<p>" + leftWord + "<wbr>" + rightWord + "</p>", leftWord + "\n" + rightWord + "\n"],
    ["footnote", `<p><a href='${longLink}'>Link</a> done.</p>`,
      "[Link][1] done.\n\n" + footnote.slice(0, 80) + "\n" + footnote.slice(80) + "\n"],
    ["wide", "<p>" + "界🙂 abc ".repeat(22) + "</p>",
      [9, 9, 4].map(n => Array(n).fill("界🙂 abc").join(" ") + "\n").join("")],
  ];
  for (const [name, html, expected] of fixtures) {
    const mime = strToU8("Content-Type: text/html; charset=utf-8\r\n\r\n" + html);
    const result = await inboundArchive(mime, name, "2026-10-03T00:00:00Z");
    assert.equal(result.bodyText, expected, name);
    assert.equal(result.hasHtml, true, name);
    assert.equal(result.hasText, false, name);
  }
});

test("HTML-only links preserve Rust shallow anchor projection and whitespace", async () => {
  const href = "https://example.test";
  const footnote = `\n\n[1]: ${href}\n`;
  const fixtures = [
    ["ascii", `<p>A<a href='${href}'> \n </a>B</p>`, "AB\n"],
    ["no href", "<p>A<a> \n </a>B</p>", "A B\n"],
    ["nbsp", `<p>A<a href='${href}'>&nbsp;</a>B</p>`, "AB\n"],
    ["unicode whitespace", `<p>A<a href='${href}'>&#x2003;</a>B</p>`, "AB\n"],
    ["BOM is not whitespace", `<p>A<a href='${href}'>&#xfeff;</a>B</p>`, `A[\ufeff][1]B${footnote}`],
    ["nested whitespace", `<p>A<a href='${href}'><span> \n </span></a>B</p>`, `A[ ][1]B${footnote}`],
    ["nested emphasis", `<p>A<a href='${href}'><em> </em></a>B</p>`, `A[* *][1]B${footnote}`],
    ["empty emphasis", `<p>A<a href='${href}'><em></em></a>B</p>`, `A[**][1]B${footnote}`],
    ["empty strong", `<p>A<a href='${href}'><strong></strong></a>B</p>`, `A[****][1]B${footnote}`],
    ["empty code", `<p>A<a href='${href}'><code></code></a>B</p>`, "A[``][1]B" + footnote],
    ["empty unmarked container", `<p>A<a href='${href}'><span></span></a>B</p>`, "AB\n"],
    ["line break only", `<p>A<a href='${href}'><br></a>B</p>`, "AB\n"],
    ["word break", `<p>A<a href='${href}'><wbr></a>B</p>`, `A[][1]B${footnote}`],
    ["nested line break", `<p>A<a href='${href}'><span><br></span></a>B</p>`, `A[\n][1]B${footnote}`],
    ["visible nested text", `<p>A<a href='${href}'><em>V</em></a>B</p>`, `A[*V*][1]B${footnote}`],
    ["image", `<p>A<a href='${href}'><img src='cid:x' alt='X'></a>B</p>`, `A[[X]][1]B${footnote}`],
    ["empty image", `<p>A<a href='${href}'><img src='cid:x' alt=''></a>B</p>`, "AB\n"],
    ["formatting", `<p><em>A</em><a href='${href}'> \n </a><strong>B</strong></p>`, "*A***B**\n"],
    ["preformatted", `<pre>A<a href='${href}'> \n </a>B</pre>`, "AB\n"],
  ];
  for (const [name, html, expected] of fixtures) {
    const mime = strToU8("Content-Type: text/html; charset=utf-8\r\n\r\n" + html);
    const result = await inboundArchive(mime, name, "2026-10-03T00:00:00Z");
    assert.equal(result.bodyText, expected, name);
    assert.ok(unzipSync(result.archive)["body.html"], name);
  }
});

test("HTML-only block projection drops empty paragraphs and filters description-list children", async () => {
  const href = "https://example.test";
  const fixtures = [
    ["reconstructed ordered list", `<p>A<a href='${href}'><ol>text</ol></a>B</p>`, "A\n\nB\n"],
    ["reconstructed description list", `<p>A<a href='${href}'><dl>text</dl></a>B</p>`, "A\n\nB\n"],
    ["empty paragraph", "<p>A</p><p></p>B<p></p>", "A\n\nB\n"],
    ["hidden paragraph", "<p>A</p><p><script>hidden</script></p>B", "A\n\nB\n"],
    ["whitespace paragraph", "<p>A</p><p> </p>B", "A\n\n\nB\n"],
    ["empty description list", "<p>A</p><dl></dl>B", "A\n\nB\n"],
    ["filtered description list", "<p>A</p><dl>text</dl>B", "A\n\nB\n"],
    ["mixed description list", "<p>A</p><dl>bad<dt>Term</dt>lost<dd>Value</dd></dl>B",
      "A\n\n*Term*\n  Value\nB\n"],
  ];
  for (const [name, html, expected] of fixtures) {
    const mime = strToU8("Content-Type: text/html; charset=utf-8\r\n\r\n" + html);
    assert.equal((await inboundArchive(mime, name, "2026-10-03T00:00:00Z")).bodyText, expected, name);
  }
});

test("HTML sanitization reparses the inlined document with the legacy fragment table rules", async () => {
  const href = "https://example.test";
  const source = `<p>A<a href='${href}'><table></table></a>B</p>`;
  const expected = `<p>A<a href="${href}" rel="noopener noreferrer"></a></p><table></table>B<p></p>`;
  const mime = strToU8("Content-Type: text/html; charset=utf-8\r\n\r\n" + source);
  const result = await inboundArchive(mime, "fragment-table", "2026-10-03T00:00:00Z");
  assert.equal(result.bodyText, "A\n\nB\n");
  assert.equal(text(unzipSync(result.archive)["body.html"]), expected);

  const orphaned = "<tbody><tr><td>A</td></tr></tbody>B";
  const fragment = await inboundArchive(strToU8("Content-Type: text/html\r\n\r\n" + orphaned), "fragment-orphan", "2026-10-03T00:00:00Z");
  assert.equal(text(unzipSync(fragment.archive)["body.html"]), "AB");

  const styled = "<html><head><style>body p {color:red} html p {font-weight:bold}</style></head>" +
    "<body><p>Body</p></body></html>";
  const compiled = await inboundArchive(strToU8("Content-Type: text/html\r\n\r\n" + styled), "fragment-css", "2026-10-03T00:00:00Z");
  assert.equal(text(unzipSync(compiled.archive)["body.html"]), '<p style="color:red;font-weight:bold">Body</p>');

  const nested = `<style>p table {color:red}</style><p>A<table></table>B</p>`;
  const repaired = await inboundArchive(strToU8("Content-Type: text/html\r\n\r\n" + nested), "fragment-nesting", "2026-10-03T00:00:00Z");
  assert.equal(text(unzipSync(repaired.archive)["body.html"]), '<p>A</p><table style="color:red"></table>B<p></p>');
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
