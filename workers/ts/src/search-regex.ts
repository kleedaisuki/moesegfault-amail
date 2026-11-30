import { RE2JS } from "re2js";
import { extraCaseFolds, isUnicodeWord, perlClass, scalarRanges, unicodeClass, type Range } from "./unicode16";

export type Predicate = (value: string) => boolean;

const whitespace = /\p{White_Space}/u;
const asciiClasses = new Set("alnum alpha ascii blank cntrl digit graph lower print punct space upper word xdigit".split(" "));
const hex = /^[0-9a-f]+$/i;
const asciiWord = (point: number): boolean =>
  point >= 48 && point <= 57 || point >= 65 && point <= 90 || point === 95 || point >= 97 && point <= 122;


// re2js 2.10 has a linear-time compiler and fast DFA for ordinary patterns.
// Its instruction representation is checked here before interpreting only
// the patterns that need Rust assertions outside the stock RE2 alphabet.
const enum Op {
  Alt = 1, AltMatch, Capture, Empty, Fail, Match, Nop, Rune, Rune1, Any, AnyNotNl,
}
interface Instruction {
  op: Op;
  out: number;
  arg: number;
  runes: Int32Array;
  matchRune(point: number): boolean;
}
interface Program {
  start: number;
  inst: Instruction[];
}

function program(compiled: RE2JS): Program {
  const prog = compiled.re2().prog as Program;
  if (!Array.isArray(prog.inst) || !Number.isInteger(prog.start) || !prog.inst.every(inst => inst.op >= Op.Alt && inst.op <= Op.AnyNotNl)) {
    throw new Error("unexpected re2js instruction layout");
  }
  const cost = prog.inst.reduce((size, inst) => size + 32 + (inst.op === Op.Rune && inst.runes.length > 2 ? inst.runes.byteLength : 0), 0);
  if (cost > 1 << 20) throw new Error("regex program exceeds limit");
  return prog;
}

function boundedDfa(compiled: RE2JS): Predicate {
  const re2 = compiled.re2();
  const getDfa = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(re2), "dfa")?.get;
  if (!getDfa) throw new Error("unsupported re2js lazy DFA");
  let initialized = false;
  // Preserve native RE2's fast literal, prefilter and one-pass choices.
  // Bound only the DFA actually used by the pattern, not an eager duplicate.
  Object.defineProperty(re2, "dfa", {
    get(): typeof re2.dfa {
      const dfa = getDfa.call(re2) as typeof re2.dfa;
      if (!initialized) {
        dfa.maxMem = dfa.stateBudget = dfa.memBudget = 1 << 20;
        initialized = true;
      }
      return dfa;
    },
  });
  return value => compiled.test(value);
}

function consume(inst: Instruction, point: number): boolean {
  if (point < 0) return false;
  switch (inst.op) {
    case Op.Rune: return inst.matchRune(point);
    case Op.Rune1: return point === inst.runes[0];
    case Op.Any: return true;
    case Op.AnyNotNl: return point !== 10;
    default: return false;
  }
}

function emptyContext(previous: number, next: number): number {
  return (previous < 0 ? 5 : previous === 10 ? 1 : 0) | (next < 0 ? 10 : next === 10 ? 2 : 0);
}

type Boundary = (previous: number, next: number) => boolean;
interface Expression { text: string; instructions: number; repeatProduct: number }
const compose = (text: string, instructions: number, repeatProduct = 1): Expression => {
  // RE2's own syntax cap is much larger than the mail API contract. Bound
  // expansions before handing them to its compiler; the compiled-byte check
  // above still decides admission at the normal threshold.
  if (instructions > 65_536) throw new Error("regex program exceeds limit");
  return { text, instructions, repeatProduct };
};

function thompson(prog: Program, assertions: Map<number, Boundary>): Predicate {
  return (text: string): boolean => {
    const seen = new Uint32Array(prog.inst.length);
    let current: number[] = [];
    let following: number[] = [];
    let previous = -1;
    let stamp = 0;
    for (let offset = 0; offset <= text.length;) {
      const next = text.codePointAt(offset) ?? -1;
      const context = emptyContext(previous, next);
      ++stamp;
      current.push(prog.start);
      while (current.length > 0) {
        const pc = current.pop()!;
        if (seen[pc] === stamp) continue;
        seen[pc] = stamp;
        const inst = prog.inst[pc];
        if (inst.op === Op.Match) return true;
        if (inst.op === Op.Alt || inst.op === Op.AltMatch) current.push(inst.out, inst.arg);
        else if (inst.op === Op.Nop) current.push(inst.out);
        else if (inst.op === Op.Empty && (inst.arg & context) === inst.arg) current.push(inst.out);
        else if (inst.op === Op.Capture && (assertions.get(inst.arg)?.(previous, next) ?? true)) current.push(inst.out);
        else if (consume(inst, next)) following.push(inst.out);
      }
      if (next < 0) break;
      offset += next > 0xffff ? 2 : 1;
      previous = next;
      [current, following] = [following, current];
    }
    return false;
  };
}

const ASCII: Range[] = [[0, 127]];
function union(ranges: Range[]): Range[] {
  ranges.sort(([a], [b]) => a - b);
  const merged: Range[] = [];
  for (const [from, to] of ranges) {
    const last = merged.at(-1);
    if (!last || last[1] + 1 < from) merged.push([from, to]);
    else if (last[1] < to) merged[merged.length - 1] = [last[0], to];
  }
  return merged;
}

function intersect(a: Range[], b: Range[]): Range[] {
  const ranges: Range[] = [];
  for (let i = 0, j = 0; i < a.length && j < b.length;) {
    const [loA, hiA] = a[i];
    const [loB, hiB] = b[j];
    const from = Math.max(loA, loB), to = Math.min(hiA, hiB);
    if (from <= to) ranges.push([from, to]);
    if (hiA <= hiB) ++i;
    else ++j;
  }
  return ranges;
}

function difference(a: Range[], b: Range[]): Range[] {
  const ranges: Range[] = [];
  let j = 0;
  for (const [from, to] of a) {
    let cursor = from;
    while (j < b.length && b[j][1] < cursor) ++j;
    while (cursor <= to && j < b.length && b[j][0] <= to) {
      if (cursor < b[j][0]) ranges.push([cursor, b[j][0] - 1]);
      cursor = Math.max(cursor, b[j][1] + 1);
      if (b[j][1] <= to) ++j;
    }
    if (cursor <= to) ranges.push([cursor, to]);
  }
  return ranges;
}

function emitRanges(ranges: Range[]): string {
  if (!ranges.length) return "[^\\x{0}-\\x{10ffff}]";
  const char = (point: number): string => `\\x{${point.toString(16)}}`;
  return `(?-i:[${ranges.map(([from, to]) => from === to ? char(from) : `${char(from)}-${char(to)}`).join("")}])`;
}

interface Mode {
  fold: boolean;
  unicode: boolean;
  multiline: boolean;
  dotAll: boolean;
  crlf: boolean;
  extended: boolean;
}

const settings = {
  i: "fold", u: "unicode", m: "multiline", s: "dotAll", R: "crlf", x: "extended",
} satisfies Record<string, keyof Mode>;

function foldedAscii(ranges: Range[]): Range[] {
  return union([...ranges,
    ...intersect(ranges, [[65, 90]]).map(([a, b]): Range => [a + 32, b + 32]),
    ...intersect(ranges, [[97, 122]]).map(([a, b]): Range => [a - 32, b - 32]),
  ]);
}

function folded(ranges: Range[], mode: Mode): Range[] {
  const sorted = union([...ranges]);
  if (!mode.unicode) return mode.fold ? foldedAscii(sorted) : sorted;
  const codepoints = intersect(sorted, scalarRanges);
  return mode.fold ? union([...codepoints, ...codepoints.flatMap(([from, to]) => extraCaseFolds(from, to))]) : codepoints;
}

function readClass(source: string, mode: Mode): Range[] {
  const compiled = RE2JS.compile(`[${source}]`);
  const inst = program(compiled).inst.find(i => i.op >= Op.Rune && i.op <= Op.AnyNotNl);
  if (!inst) return [];
  const ranges: Range[] = [];
  for (let i = 0; i < inst.runes.length; i += 2) {
    ranges.push([inst.runes[i], inst.runes[i + 1] ?? inst.runes[i]]);
  }
  return folded(ranges, mode);
}

class Translator {
  private index = 0;
  private readonly boundaries = new Map<string, Boundary>();
  private readonly prefix: string;
  private readonly names = new Set<string>();

  constructor(private readonly pattern: string, private readonly fold: boolean) {
    let prefix = "amail_boundary_";
    while (pattern.includes(prefix)) prefix += "_";
    this.prefix = prefix;
  }

  compile(): Predicate {
    const source = this.group({
      fold: this.fold, unicode: true, extended: false, multiline: false, dotAll: false, crlf: false,
    }, 0);
    const compiled = RE2JS.compile(source.text);
    const prog = program(compiled);
    if (this.boundaries.size === 0) return boundedDfa(compiled);
    const ids = new Map<number, Boundary>();
    for (const [name, predicate] of this.boundaries) {
      const id = compiled.re2().namedGroups[name];
      if (id) ids.set(id * 2, predicate);
    }
    return thompson(prog, ids);
  }

  private assert(predicate: Boundary): string {
    const name = this.prefix + this.boundaries.size;
    this.boundaries.set(name, predicate);
    return `(?P<${name}>)`;
  }

  private skip(mode: Mode): void {
    if (!mode.extended) return;
    while (this.index < this.pattern.length) {
      const character = this.pattern[this.index];
      if (whitespace.test(character)) ++this.index;
      else if (character === "#") {
        const end = this.pattern.indexOf("\n", this.index);
        this.index = end < 0 ? this.pattern.length : end + 1;
      } else break;
    }
  }

  private mode(flags: string, base: Mode): Mode {
    const result = { ...base };
    const seen = new Set<string>();
    let on = true;
    for (const flag of flags) {
      if (seen.has(flag)) throw new Error("duplicate regex flag");
      seen.add(flag);
      if (flag === "-") on = false;
      else if (flag !== "U") result[settings[flag as keyof typeof settings]] = on;
    }
    return result;
  }

  private group(start: Mode, depth: number): Expression {
    if (depth > 250) throw new Error("expression nests too deeply");
    let mode = start;
    let result = compose("", 0);
    let atom: Expression | null = null;
    const advance = () => {
      if (atom !== null) result = compose(result.text + atom.text, result.instructions + atom.instructions, Math.max(result.repeatProduct, atom.repeatProduct));
      atom = null;
    };
    while (this.index < this.pattern.length) {
      this.skip(mode);
      if (this.index === this.pattern.length) break;
      const character = this.pattern[this.index++];
      if (character === ")") {
        if (depth === 0) throw new Error("unopened regex group");
        advance();
        return result;
      }
      if ("*+?{".includes(character)) {
        if (atom === null) throw new Error("missing repetition operand");
        atom = character === "{" ? this.repetition(atom, mode)
          : compose(`(?:${atom.text})${character}`, atom.instructions + 2, atom.repeatProduct);
        if (this.pattern[this.index] === "?") ++this.index;
        continue;
      }
      advance();
      if (character === "(") {
        const remaining = this.pattern.slice(this.index);
        const option = /^\?([imsUxRu-]*)([:)])/.exec(remaining);
        if (option) {
          this.index += option[0].length;
          if ((option[1] === "" && option[2] === ")") || option[1].endsWith("-")) throw new Error("invalid flags");
          if (option[2] === ")") mode = this.mode(option[1], mode);
          else atom = this.groupAtom(this.mode(option[1], mode), depth + 1);
          continue;
        }
        const named = /^\?P?<([^<>]+)>/.exec(remaining);
        if (named) {
          const name = named[1];
          if (!/^[_\p{Alphabetic}][_.\[\]\p{Alphabetic}\p{Number}]*$/u.test(name) || this.names.has(name)) {
            throw new Error("invalid or duplicate capture name");
          }
          this.names.add(name);
          this.index += named[0].length;
        } else if (remaining.startsWith("?")) throw new Error("unsupported group syntax");
        // Search only tests existence. User captures have no observable values
        // and removing them avoids imposing RE2's narrower capture-name syntax.
        atom = this.groupAtom(mode, depth + 1);
        continue;
      }
      if (character === "[") atom = compose(emitRanges(this.class(mode, depth + 1)), 1);
      else if (character === "\\") atom = compose(this.escape(mode, false), 3);
      else if (character === ".") {
        if (!mode.unicode) throw new Error("byte wildcard permits invalid UTF-8");
        atom = compose(mode.dotAll ? "[\\x{0}-\\x{10ffff}]" : mode.crlf ? "[^\\r\\n]" : ".", 1);
      } else if (character === "^" || character === "$") atom = compose(this.anchor(character, mode), 3);
      else if (character === "|") result = compose(result.text + character, result.instructions + 1, result.repeatProduct);
      else {
        const point = this.pattern.codePointAt(this.index - 1)!;
        if (point > 0xffff) ++this.index;
        atom = compose(this.literal(point, mode, false), 1);
      }
    }
    if (depth !== 0) throw new Error("unclosed regex group");
    advance();
    return result;
  }

  private groupAtom(mode: Mode, depth: number): Expression {
    const group = this.group(mode, depth);
    return compose(`(?:${group.text})`, Math.max(1, group.instructions), group.repeatProduct);
  }

  private decimal(mode: Mode): string {
    this.skip(mode);
    while (this.index < this.pattern.length && whitespace.test(this.pattern[this.index])) ++this.index;
    let digits = "";
    while (this.index < this.pattern.length && /[0-9]/.test(this.pattern[this.index])) {
      digits += this.pattern[this.index++];
      this.skip(mode);
    }
    while (this.index < this.pattern.length && whitespace.test(this.pattern[this.index])) {
      ++this.index;
      this.skip(mode);
    }
    return digits;
  }

  private repetition(atom: Expression, mode: Mode): Expression {
    const lower = this.decimal(mode);
    if (!lower) throw new Error("invalid repetition");
    const min = Number(lower);
    let max = min;
    if (this.pattern[this.index] === ",") {
      ++this.index;
      this.skip(mode);
      if (this.pattern[this.index] === "}") max = Infinity;
      else {
        const upper = this.decimal(mode);
        if (!upper) throw new Error("invalid repetition");
        max = Number(upper);
      }
    }
    if (this.pattern[this.index++] !== "}") throw new Error("unclosed repetition");
    // Rust permits padding around counts even outside extended mode, and
    // ignores extended whitespace before a counted repetition's lazy suffix.
    this.skip(mode);
    if (min > max || min > 0xffff_ffff || max !== Infinity && max > 0xffff_ffff) throw new Error("invalid repetition");
    const instructions = max === Infinity ? (min + 1) * atom.instructions + 2
      : max * atom.instructions + max - min;
    if (instructions > 65_536) throw new Error("regex program exceeds limit");
    const upper = max === Infinity ? min : max;
    const chunkSize = Math.floor(1000 / atom.repeatProduct);
    if (upper <= chunkSize) {
      const range = min === max ? String(min) : `${min},${max === Infinity ? "" : max}`;
      return compose(`(?:${atom.text}){${range}}`, Math.max(instructions, 1), Math.max(1, upper) * atom.repeatProduct);
    }
    return compose(this.largeRepeat(atom.text, min, max, chunkSize), Math.max(instructions, 1), chunkSize * atom.repeatProduct);
  }

  private largeRepeat(atom: string, min: number, max: number, chunkSize: number): string {
    if (min > 32_768 || max !== Infinity && max > 32_768) throw new Error("regex program exceeds limit");
    let uses = 0;
    const piece = () => {
      if (uses++ === 0 || this.boundaries.size === 0) return `(?:${atom})`;
      let copied = atom;
      // Compiled instructions identify custom assertions by capture ID.
      // Keep IDs distinct when a large quantifier must duplicate an operand.
      for (const [name, predicate] of Array.from(this.boundaries)) {
        const token = `(?P<${name}>)`;
        if (copied.includes(token)) copied = copied.replaceAll(token, this.assert(predicate));
      }
      return `(?:${copied})`;
    };
    const repeat = (count: number, optional: boolean): string => {
      let text = "";
      // RE2 checks the product of nested repeats, not just individual counts.
      // Concatenation preserves the accepted lengths without exceeding it.
      for (let left = count; left > 0;) {
        const n = Math.min(left, chunkSize);
        const item = piece();
        text += n === 1 ? optional ? `${item}?` : item : `${item}{${optional ? "0," : ""}${n}}`;
        left -= n;
      }
      return text;
    };
    const required = repeat(min, false);
    const rest = max === Infinity ? `${piece()}*` : repeat(max - min, true);
    return `(?:${required}${rest})`;
  }

  private anchor(character: "^" | "$", mode: Mode): string {
    if (!mode.multiline) return character;
    if (!mode.crlf) return `(?m:${character})`;
    return character === "^"
      ? this.assert((before, after) => before < 0 || before === 10 || before === 13 && after !== 10)
      : this.assert((before, after) => after < 0 || after === 13 || after === 10 && before !== 13);
  }

  private literal(point: number, mode: Mode, inside: boolean): string {
    const escape = `\\x{${point.toString(16)}}`;
    if (inside || !mode.fold) return escape;
    if (mode.unicode) {
      const extras = extraCaseFolds(point, point);
      return extras.length > 0 ? emitRanges(union([[point, point], ...extras])) : escape;
    }
    if (point > 127) return escape;
    return emitRanges(foldedAscii([[point, point]]));
  }

  private wordBoundary(character: "b" | "B" | "<" | ">", mode: Mode): string {
    const word = mode.unicode ? isUnicodeWord : asciiWord;
    if (character === "B") return this.assert((before, after) => word(before) === word(after));
    const original = this.index;
    let suffix = character === "<" ? "start" : character === ">" ? "end" : "";
    if (character === "b" && this.pattern[this.index] === "{") {
      ++this.index;
      this.skip(mode);
      if (/^[A-Za-z-]/.test(this.pattern[this.index] ?? "")) {
        suffix = this.braced(mode);
        if (!["start", "end", "start-half", "end-half"].includes(suffix)) throw new Error("invalid word boundary");
      } else this.index = original;
    }
    switch (suffix) {
      case "start": return this.assert((before, after) => !word(before) && word(after));
      case "end": return this.assert((before, after) => word(before) && !word(after));
      case "start-half": return this.assert(before => !word(before));
      case "end-half": return this.assert((_before, after) => !word(after));
      default: return this.assert((before, after) => word(before) !== word(after));
    }
  }

  private braced(mode: Mode): string {
    let text = "";
    while (this.index < this.pattern.length) {
      this.skip(mode);
      const character = this.pattern[this.index++];
      if (character === "}") return text;
      text += character;
    }
    throw new Error("unclosed brace");
  }

  private scalar(character: "x" | "u" | "U", mode: Mode): number {
    this.skip(mode);
    let digits = "";
    const braced = this.pattern[this.index] === "{";
    if (braced) {
      ++this.index;
      while (this.index < this.pattern.length) {
        this.skip(mode);
        const character = this.pattern[this.index++];
        if (character === "}") break;
        digits += character;
      }
      if (this.pattern[this.index - 1] !== "}") throw new Error("unclosed Unicode escape");
    } else {
      const count = character === "x" ? 2 : character === "u" ? 4 : 8;
      for (let i = 0; i < count; ++i) { this.skip(mode); digits += this.pattern[this.index++]; }
    }
    if (!hex.test(digits)) throw new Error("invalid Unicode escape");
    const point = Number.parseInt(digits, 16);
    // Only the fixed-width \xNN form denotes one byte in Rust's byte mode.
    if (point > 0x10ffff || point >= 0xd800 && point <= 0xdfff
      || character === "x" && !braced && !mode.unicode && point > 127) throw new Error("invalid Unicode scalar");
    return point;
  }

  private escape(mode: Mode, inside: boolean, ranges?: (value: Range[]) => void): string {
    const esc = this.pattern[this.index++];
    if (!esc) throw new Error("incomplete regex escape");
    if (!inside && (esc === "b" || esc === "B" || esc === "<" || esc === ">")) return this.wordBoundary(esc, mode);
    if (!inside && ["A", "z"].includes(esc)) return `\\${esc}`;
    if (esc === "x" || esc === "u" || esc === "U") return this.literal(this.scalar(esc, mode), mode, inside);
    if (esc === "p" || esc === "P") {
      if (!mode.unicode) throw new Error("Unicode property in byte mode");
      this.skip(mode);
      let raw: string;
      if (this.pattern[this.index] === "{") {
        ++this.index;
        raw = this.braced(mode);
      } else {
        const point = this.pattern.codePointAt(this.index);
        if (point === undefined || point === 92) throw new Error("missing Unicode property");
        raw = String.fromCodePoint(point);
        this.index += raw.length;
      }
      const parsed = unicodeClass(raw);
      return this.emitClass(parsed.ranges, mode, (esc === "P") !== parsed.negate, ranges);
    }
    const lower = esc.toLowerCase();
    if (lower === "w" || lower === "d" || lower === "s") {
      const asciiRanges: Record<typeof lower, Range[]> = {
        w: [[48, 57], [65, 90], [95, 95], [97, 122]],
        d: [[48, 57]],
        s: [[9, 13], [32, 32]],
      };
      return this.emitClass(mode.unicode ? perlClass(lower) : asciiRanges[lower], mode, esc !== lower, ranges);
    }
    const special = { a: 7, f: 12, t: 9, n: 10, r: 13, v: 11 };
    const point = special[esc as keyof typeof special];
    if (point !== undefined) return this.literal(point, mode, inside);
    if (esc.charCodeAt(0) <= 127 && !/[a-z0-9<>]/i.test(esc)) return this.literal(esc.charCodeAt(0), mode, inside);
    throw new Error("unknown regex escape");
  }

  private emitClass(value: Range[], mode: Mode, negate: boolean, into?: (value: Range[]) => void): string {
    let result = folded(value, mode);
    if (negate) result = difference(scalarRanges, result);
    if (!mode.unicode && difference(result, ASCII).length > 0) throw new Error("byte class permits invalid UTF-8");
    if (!into) return emitRanges(result);
    into(result);
    return "";
  }

  private class(mode: Mode, depth: number): Range[] {
    if (depth > 250) throw new Error("expression nests too deeply");
    this.skip(mode);
    const negated = this.pattern[this.index] === "^";
    if (negated) ++this.index;
    let ranges: Range[] | null = null;
    let operand: Range[] = [];
    let text = "";
    let previous = "";
    let first = true;
    let afterCompound = false;
    const flushText = (beforeCompound = false) => {
      if (!text) return;
      if ((afterCompound && text.startsWith("-") && (text.length > 1 || beforeCompound))
        || (beforeCompound && text.length > 1 && text.endsWith("-"))) throw new Error("invalid character range");
      operand.push(...readClass(text, mode));
      text = "";
    };
    const apply = () => {
      flushText();
      const right = union(operand);
      operand = [];
      afterCompound = false;
      if (ranges === null) ranges = right;
      else if (previous === "&&") ranges = intersect(ranges, right);
      else if (previous === "--") ranges = difference(ranges, right);
      else ranges = union([...difference(ranges, right), ...difference(right, ranges)]);
    };
    while (this.index < this.pattern.length) {
      this.skip(mode);
      const character = this.pattern[this.index++];
      if (character === "]" && !first) {
        apply();
        const result = negated ? difference(scalarRanges, ranges ?? []) : ranges ?? [];
        if (!mode.unicode && difference(result, ASCII).length > 0) throw new Error("byte class permits invalid UTF-8");
        return result;
      }
      first = false;
      const operator = character + this.pattern[this.index];
      if (operator === "&&" || operator === "--" || operator === "~~") {
        apply();
        previous = operator;
        ++this.index;
      } else if (character === "[") {
        const ascii = /^:(\^?)([a-z]+):\]/.exec(this.pattern.slice(this.index));
        flushText(true);
        if (ascii && asciiClasses.has(ascii[2])) {
          const basic = readClass(`[:${ascii[2]}:]`, mode);
          operand.push(...(ascii[1] ? difference(scalarRanges, basic) : basic));
          this.index += ascii[0].length;
        } else operand.push(...this.class(mode, depth + 1));
        afterCompound = true;
      } else if (character === "\\") {
        const escaped = this.escape(mode, true, value => {
          flushText(true);
          operand.push(...value);
          afterCompound = true;
        });
        text += escaped;
      } else text += character === "]" ? "\\x{5d}" : character;
    }
    throw new Error("unclosed regex character class");
  }
}

export function compileText(input: string, useRegex: boolean, caseSensitive: boolean): Predicate {
  if (useRegex) return new Translator(input, !caseSensitive).compile();
  if (caseSensitive) return value => value.includes(input);
  return new Translator(RE2JS.quote(input), true).compile();
}
