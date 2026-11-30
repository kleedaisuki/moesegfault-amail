import { encodedCaseFolds, encodedProperties, encodedWord, propertyNames, propertyValues } from "./unicode16-data";

export type Range = readonly [from: number, to: number];
export const scalarRanges: Range[] = [[0, 0xd7ff], [0xe000, 0x10ffff]];

class Bytes {
  private offset = 0;
  private readonly raw: string;

  constructor(encoded: string) { this.raw = atob(encoded); }

  get eof(): boolean { return this.offset === this.raw.length; }

  take(): number {
    let shift = 0;
    let result = 0;
    while (this.offset < this.raw.length && shift < 28) {
      const byte = this.raw.charCodeAt(this.offset++);
      result += (byte & 127) << shift;
      if (byte < 128) return result;
      shift += 7;
    }
    throw new Error("invalid Unicode data");
  }
}

const lookup = <T>(data: Record<string, T> | undefined, key: string): T | undefined =>
  data && Object.hasOwn(data, key) ? data[key] : undefined;

const cachedRanges = new Map<string, Range[]>();
function decode(encoded: string): Range[] {
  const cached = cachedRanges.get(encoded);
  if (cached) return cached;
  const bytes = new Bytes(encoded);
  const ranges: Range[] = [];
  let from = -1;
  while (!bytes.eof) {
    const start = from + bytes.take() + 1;
    from = start + bytes.take();
    ranges.push([start, from]);
  }
  cachedRanges.set(encoded, ranges);
  return ranges;
}

function ranges(table: string, key: string): Range[] | undefined {
  const encoded = lookup(lookup(encodedProperties, table), key);
  return encoded === undefined ? undefined : decode(encoded);
}

export function includesPoint(sorted: Range[], point: number): boolean {
  let low = 0;
  let high = sorted.length;
  while (low < high) {
    const middle = (low + high) >>> 1;
    const [from, to] = sorted[middle];
    if (point < from) high = middle;
    else if (point > to) low = middle + 1;
    else return true;
  }
  return false;
}

const word = decode(encodedWord);
export function isUnicodeWord(point: number): boolean { return includesPoint(word, point); }

export function perlClass(shorthand: "w" | "s" | "d"): Range[] {
  if (shorthand === "w") return word;
  return (shorthand === "s" ? ranges("Binary", "White_Space") : ranges("General_Category", "Decimal_Number"))!;
}

function canonicalName(raw: string): string {
  const prefix = /^is/i.test(raw);
  const normal = (prefix ? raw.slice(2) : raw).replace(/[ _\-\u0080-\uffff]/g, "").toLowerCase();
  return prefix && normal === "c" ? "isc" : normal;
}

function categoryName(key: string): string | undefined {
  const special = { any: "Any", ascii: "ASCII", assigned: "Assigned" } as const;
  return lookup(special, key) ?? lookup(propertyValues.General_Category, key);
}

function category(name: string): Range[] | undefined {
  switch (name) {
    case "ASCII": return [[0, 127]];
    case "Any": return scalarRanges;
    case "Assigned": {
      const result: Range[] = [];
      let from = 0;
      for (const [lo, hi] of [...ranges("General_Category", "Unassigned")!, [0xd800, 0xdfff] as const].sort(([a], [b]) => a - b)) {
        if (from < lo) result.push([from, lo - 1]);
        from = Math.max(from, hi + 1);
      }
      if (from <= 0x10ffff) result.push([from, 0x10ffff]);
      return result;
    }
    default: return ranges("General_Category", name);
  }
}

const ageNumber = (version: string): number => {
  const match = /^V(\d+)_(\d+)$/.exec(version);
  return match ? 100 * Number(match[1]) + Number(match[2]) : -1;
};

function property(family: string, value: string): Range[] | undefined {
  const name = family === "General_Category" ? categoryName(value) : lookup(lookup(propertyValues, family), value);
  if (!name) return undefined;
  if (family === "General_Category") return category(name);
  if (family !== "Age") return ranges(family, name);
  const threshold = ageNumber(name);
  if (threshold < 0) return undefined;
  return Object.keys(encodedProperties.Age)
    .filter(age => ageNumber(age) <= threshold).flatMap(age => ranges("Age", age)!);
}

export function unicodeClass(raw: string): { ranges: Range[]; negate: boolean } {
  const fields = /^(.*?)(!=|=|:)(.*)$/s.exec(raw);
  if (fields) {
    const family = lookup(propertyNames, canonicalName(fields[1]));
    const result = family && property(family, canonicalName(fields[3]));
    if (result) return { ranges: result, negate: fields[2] === "!=" };
  } else {
    const key = canonicalName(raw);
    const binary = ["cf", "sc", "lc"].includes(key) ? undefined : lookup(propertyNames, key);
    if (binary) {
      const result = ranges("Binary", binary);
      if (result) return { ranges: result, negate: false };
    } else {
      const result = property("General_Category", key) ?? property("Script", key);
      if (result) return { ranges: result, negate: false };
    }
  }
  throw new Error("unknown Unicode property");
}

type Fold = readonly [source: number, equivalents: number[]];
let folds: Fold[] | undefined;

function caseFolds(): Fold[] {
  if (!folds) {
    const bytes = new Bytes(encodedCaseFolds);
    folds = [];
    let source = 0;
    while (!bytes.eof) {
      source += bytes.take();
      const count = bytes.take();
      const equivalents = Array.from({ length: count }, () => bytes.take());
      folds.push([source, equivalents]);
    }
  }
  return folds;
}

export function extraCaseFolds(first: number, last: number): Range[] {
  const mappings = caseFolds();
  let low = 0, high = mappings.length;
  while (low < high) {
    const middle = (low + high) >>> 1;
    if (mappings[middle][0] < first) low = middle + 1;
    else high = middle;
  }
  const extra: Range[] = [];
  for (let i = low; i < mappings.length && mappings[i][0] <= last; ++i) {
    for (const equivalent of mappings[i][1]) {
      if (equivalent < first || equivalent > last) extra.push([equivalent, equivalent]);
    }
  }
  return extra;
}
