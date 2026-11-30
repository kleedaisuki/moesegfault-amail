import assert from "node:assert/strict";
import test from "node:test";
import {build} from "esbuild";
import {strToU8, unzipSync} from "fflate";
import {parse as parseToml} from "smol-toml";

const compiled = await build({entryPoints: ["src/archive.ts"], bundle: true, write: false, format: "esm", platform: "browser"});
const {inboundArchive} = await import(`data:text/javascript;base64,${Buffer.from(compiled.outputFiles[0].contents).toString("base64")}`);

test("inbound archive preserves Rust encoded-word boundaries, folded whitespace, and charset labels", async () => {
  const cases = [
    ["folded adjacent words", "=?UTF-8?B?U2FsdXQ=?=  \r\n \t =?UTF-8?Q?_r=C3=A9union_?=", "Salut réunion "],
    ["folded ordinary text", "=?utf-8?Q?news?=  \r\n \t continuation ", "news   continuation "],
    ["ordinary whitespace-only fold", "one\r\n \r\n \tthree", "one  three"],
    ["literal malformed suffix", "=?utf-8?Q?notes?=report", "=?utf-8?Q?notes?=report"],
    ["literal bracketed word", "Notice: [=?UTF-8?Q?R=C3=A9union?=]", "Notice: [=?UTF-8?Q?R=C3=A9union?=]"],
    ["comma boundary", "=?utf-8?Q?meeting?=, notes", "meeting, notes"],
    ["malformed adjacent words", "=?utf-8?Q?meeting?==?utf-8?Q?notes?=", "meeting?==?utf-8?Q?notes"],
    ["quoted-printable incomplete octet", "=?UTF-8?Q?one==?=", "one=="],
    ["unpadded base64 remains literal", "=?UTF-8?B?Kys?=", "=?UTF-8?B?Kys?="],
    ["mail charset alias", "=?iso8859_1?Q?=80=E9?=", "€é"],
    ["unrecognized charset remains literal", "=?X-not-registered?Q?caf=E9?=", "=?X-not-registered?Q?caf=E9?="],
    ["byte-order mark stays in a word", "=?UTF-8?Q?=EF=BB=BFhello?=", "\uFEFFhello"],
    ["multibyte legacy boundary", "例🙂 =?UTF-8?Q?R=C3=A9union?=", "例🙂 =?UTF-8?Q?R=C3=A9union?="],
  ];
  for (const [name, subject, expected] of cases) {
    const raw = strToU8(`From: =?utf-8?Q?Caf=C3=A9?= <author@example.test>\r\nSubject: ${subject}\r\n\r\nbody`);
    const result = await inboundArchive(raw, "fixture", "2026-11-30T17:00:00Z");
    assert.equal(result.subject, expected, name);
    assert.equal(result.sender, "Café <author@example.test>", name);
    const manifest = parseToml(Buffer.from(unzipSync(result.archive)["manifest.toml"]).toString("utf8"));
    assert.equal(manifest.subject, expected, name);
    assert.equal(manifest.from, result.sender, name);
  }
});
