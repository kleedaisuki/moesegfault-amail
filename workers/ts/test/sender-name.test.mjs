import assert from "node:assert/strict";
import test from "node:test";
import {fileURLToPath} from "node:url";
import {build} from "esbuild";
import {strToU8, zipSync} from "fflate";

const compiled = await build({
  stdin: {
    contents: 'export {parseDraft} from "./src/archive"; export {sendProvider, validateDraft, outboundMetadata} from "./src/mail-format";',
    resolveDir: fileURLToPath(new URL("..", import.meta.url)),
  },
  bundle: true, write: false, format: "esm", platform: "browser",
});
const source = Buffer.from(compiled.outputFiles[0].contents).toString("base64");
const {parseDraft, sendProvider, validateDraft, outboundMetadata} = await import(`data:text/javascript;base64,${source}`);
const address = "author@example.org";
const recipient = "reader@example.org";

const draft = async (name, from = address) => {
  const optionalName = name === undefined ? "" : `from_name=${JSON.stringify(name)}\n`;
  return await parseDraft(zipSync({
    "manifest.toml": strToU8(`version=1\nfrom='${from}'\n${optionalName}to=['${recipient}']\nsubject='Demo'\n`),
    "body.txt": strToU8("Hello"),
  }));
};

test("sending keeps the envelope address separate and preserves exact multilingual display names", async () => {
  for (const name of [undefined, "", '発行, "Équipe" — 实验 e\u0301 🐾', "海".repeat(170)]) {
    const message = await draft(name);
    validateDraft(message);
    assert.equal(message.manifest.from, address);
    const binding = {
      async send(input) {
        assert.deepEqual(input.from, name ? {email: address, name} : address);
        assert.deepEqual(input.to, [recipient]);
        return {messageId: "provider-id"};
      },
    };
    assert.equal(await sendProvider(binding, message), "provider-id");
    assert.equal(outboundMetadata(message, "provider-id").from_name, name || undefined);
  }
});

test("invalid header text and angle-address spellings are rejected independently of delivery", async () => {
  for (const name of [" \u00a0", "a\r\nBcc: other@example.org", "a\u2028b", "a\u0085b", "海".repeat(171)]) {
    const message = await draft(name);
    assert.throws(() => validateDraft(message), {code: "invalid_from_name"});
  }
  const injectedAddress = await draft("Name", `Name <${address}>`);
  assert.throws(() => validateDraft(injectedAddress), {code: "invalid_mail_fields"});
});
