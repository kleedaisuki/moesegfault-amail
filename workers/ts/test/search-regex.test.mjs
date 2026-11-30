import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const { outputFiles } = await build({
  entryPoints: [fileURLToPath(new URL("../src/search-regex.ts", import.meta.url))],
  bundle: true,
  format: "esm",
  write: false,
  target: "es2023",
});
const { compileText } = await import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`);

test("Rust-compatible search assertions and character sets survive TypeScript compilation", () => {
  const cases = [
    [String.raw`\bкот\b`, "Кот!", "котик", false],
    [String.raw`\<кот\>`, "Кот!", "котик", false],
    [String.raw`\b{start}é\b{end}`, "!é!", "éx", true],
    [String.raw`(?-u:\w)`, "K", "K", false],
    ["[a-z&&[^aeiou]]", "B", "A", false],
    ["[a-f~~d-h]", "h", "e", true],
    [String.raw`\p{Script_Extensions=Hiragana}`, "ー", "ア", true],
    [String.raw`\p{Age=3.0}`, "a", "🫠", true],
    ["(?P<é>ñ)", "ñ", "n", true],
    ["a{1001}", "a".repeat(1001), "a".repeat(1000), true],
    ["a{4096}", "a".repeat(4096), "a", true],
    ["(?:a{128}){32}", "a".repeat(4096), "a", true],
    ["x++", "xxx", "yyy", true],
    ["(?Rm)^hello$", "x\rhello\r\n", "hello!", true],
    ["(?x) a[ b ](?-x: )# comment\nc", "ab c", "abc", true],
  ];
  for (const [source, matching, notMatching, exact] of cases) {
    const matches = compileText(source, true, exact);
    assert.equal(matches(matching), true, source);
    assert.equal(matches(notMatching), false, source);
  }
});

test("non-regex queries preserve Rust simple Unicode case folding", () => {
  assert.equal(compileText("a+b", false, false)("A+B"), true);
  assert.equal(compileText("a+b", false, false)("AAB"), false);
  assert.equal(compileText("k", false, false)("K"), true);
  assert.equal(compileText("k", false, true)("K"), false);
  assert.equal(compileText("Straße", false, false)("STRASSE"), false);
});

test("unsupported backtracking grammar still rejects rather than delegating to JS RegExp", () => {
  assert.throws(() => compileText("(?=a)a", true, true));
  assert.throws(() => compileText(String.raw`(a)\1`, true, true));
  assert.throws(() => compileText(String.raw`[a-\w]`, true, true));
  assert.throws(() => compileText("(?:a{1000}){1000}", true, true));
});
