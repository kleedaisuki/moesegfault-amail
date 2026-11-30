import type {ChildNode, Element} from "domhandler";
import {eastAsianWidth} from "get-east-asian-width";
import {parse, type ParserOptions} from "parse5";
import {adapter, type Htmlparser2TreeAdapterMap} from "parse5-htmlparser2-tree-adapter";

const columns = 80;
const maxDepth = 512;
const invisible = new Set(["head", "script", "style", "meta", "link", "input", "hr"]);
const marks: ReadonlyMap<string, string> = new Map([["b", "**"], ["strong", "**"], ["em", "*"], ["code", "`"], ["dt", "*"]]);
const whitespace = /\p{White_Space}/u;
const ignorable = /[\p{Mn}\p{Me}\p{Cf}\p{Cc}]/u;
const emoji = /\p{Emoji_Presentation}/u;
const joiners = /[\u200d\ufe0f\u20e3\u{1f1e6}-\u{1f1ff}\u{1f3fb}-\u{1f3ff}]/u;
const emojiSequence = /\p{Extended_Pictographic}|[\u20e3\u{1f1e6}-\u{1f1ff}]/u;
const graphemes = new Intl.Segmenter("und", {granularity: "grapheme"});
const html: ParserOptions<Htmlparser2TreeAdapterMap> = {treeAdapter: adapter};

function cellWidth(char: string): number {
  const cp = char.codePointAt(0)!;
  if (cp < 127) return cp < 32 ? 0 : 1;
  if (ignorable.test(char)) return 0;
  return emoji.test(char) ? 2 : eastAsianWidth(cp);
}

function width(text: string): number {
  let result = 0;
  if (joiners.test(text)) {
    for (const {segment} of graphemes.segment(text)) {
      if (joiners.test(segment) && emojiSequence.test(segment)) result += 2;
      else for (const char of segment) result += cellWidth(char);
    }
  } else {
    for (const char of text) result += cellWidth(char);
  }
  return result;
}

function* splitLine(text: string, limit: number): Iterable<string> {
  let line = "", used = 0;
  for (const char of text) {
    const size = cellWidth(char);
    if (used !== 0 && used + size > limit) {
      yield line;
      line = "";
      used = 0;
    }
    line += char;
    used += size;
  }
  yield line;
}

const UP = 1, DOWN = 2, LEFT = 4, RIGHT = 8, HORIZONTAL = LEFT | RIGHT;
const rules = [" ", "│", "│", "│", "─", "┘", "┐", "┤", "─", "└", "┌", "├", "─", "┴", "┬", "┼"];

class Border {
  #segments: number[];
  #holes = new Map<number, {text: string; width: number}>();

  constructor(length: number) {
    this.#segments = Array<number>(length).fill(HORIZONTAL);
  }

  grow(length: number): void {
    while (this.#segments.length < length) this.#segments.push(HORIZONTAL);
  }

  join(position: number, direction: typeof UP | typeof DOWN): void {
    this.grow(position + 1);
    const segment = this.#segments[position];
    const across = segment & HORIZONTAL;
    const opposite = direction === UP ? DOWN : UP;
    if (across === HORIZONTAL || (across !== 0 && (segment & opposite) !== 0)) {
      this.#segments[position] |= direction;
    }
  }

  merge(border: Border, position: number, direction: typeof UP | typeof DOWN): void {
    for (let i = 0; i < border.#segments.length; i++) {
      const mask = border.#segments[i];
      if ((mask & (UP | DOWN)) !== 0 && (mask & HORIZONTAL) === HORIZONTAL) this.join(position + i, direction);
    }
  }

  hole(position: number, length: number, text: string): void {
    this.#holes.set(position, {text, width: length});
    if (position > 0 && (this.#segments[position - 1] & (UP | DOWN)) !== 0) {
      this.#segments[position - 1] &= ~RIGHT;
    }
    const end = position + length;
    if (end < this.#segments.length && (this.#segments[end] & (UP | DOWN)) !== 0) {
      this.#segments[end] &= ~LEFT;
    }
  }

  extendAbove(): string {
    return this.#segments.map(mask => mask & UP ? "│" : " ").join("");
  }

  toString(): string {
    let line = "";
    for (let i = 0; i < this.#segments.length;) {
      const hole = this.#holes.get(i);
      if (hole) { line += hole.text; i += hole.width; }
      else line += rules[this.#segments[i++]];
    }
    return line;
  }
}

type Line = string | Border;

class Lines {
  #lines: Line[] = [];
  #inline = "";
  #space = false;
  #blockEnded = false;
  #content = false;
  strike = 0;

  constructor(readonly width: number, readonly preformatted = false) {}

  text(value: string): void {
    if (this.#blockEnded) {
      if (!this.preformatted && /^\p{White_Space}*$/u.test(value)) return;
      this.startBlock();
    }
    for (const char of value) {
      if (this.preformatted) {
        if (char === "\n") { this.break(); continue; }
        if (char === "\u200b") continue;
        if (char === "\t") {
          this.#inline += " ".repeat(8 - width(this.#inline) % 8);
          continue;
        }
      } else if (char !== "\u00a0" && whitespace.test(char) && !this.strike) {
        this.#space = this.#inline.length > 0;
        continue;
      }
      if (this.#space) this.#inline += " ";
      this.#space = false;
      this.#inline += this.strike ? char + "\u0336" : char;
    }
  }

  startBlock(): void {
    this.flush();
    if (this.#content) this.add("");
    this.#blockEnded = false;
  }

  endBlock(): void { this.#blockEnded = true; }

  break(): void { if (!this.flush()) this.add(""); }

  add(line: Line): void {
    this.#lines.push(line);
    this.#content ||= typeof line !== "string" || line.length > 0;
  }

  finish(): Line[] {
    this.flush();
    return this.#lines;
  }

  flush(): boolean {
    if (!this.#inline) return false;
    const source = this.#inline;
    this.#inline = "";
    this.#space = false;
    if (this.preformatted) {
      for (const line of splitLine(source, this.width)) this.add(line);
      return true;
    }

    let line = "", used = 0, separator = 0;
    const addWord = (word: string) => {
      if (!word) return;
      const size = width(word);
      if (used && used + separator + size > this.width) {
        this.add(line);
        line = "";
        used = 0;
      }
      if (size > this.width) {
        for (const piece of splitLine(word, this.width)) {
          if (line) this.add(line);
          line = piece;
        }
        used = width(line);
      } else {
        if (line && separator) { line += " "; used++; }
        line += word;
        used += size;
      }
    };
    let start = 0;
    for (const boundary of source.matchAll(/[ \u200b]+/g)) {
      addWord(source.slice(start, boundary.index));
      separator = Number(boundary[0].includes(" "));
      start = boundary.index + boundary[0].length;
    }
    addWord(source.slice(start));
    if (line) this.add(line);
    return true;
  }
}

const isElement = (node: ChildNode): node is Element =>
  node.type === "tag" || node.type === "script" || node.type === "style";

interface Cell {node: Element; horizontal: number; vertical: number}
interface Slot {cell: Cell; left: number; right: number; continued: boolean}
interface RowCell {x: number; size: number; remaining: number; lines: Line[]; index: number; padding?: string}
type Estimate = readonly [size: number, minimum: number];

function span(raw: string | undefined): number {
  if (!raw || !/^\+?\d+$/.test(raw)) return 1;
  const value = Number(raw);
  return Number.isSafeInteger(value) ? value : 1;
}

function rows(table: Element): Cell[][] {
  return table.children.flatMap(group => {
    if (!isElement(group) || (group.name !== "thead" && group.name !== "tbody")) return [];
    const grouped = group.children.filter((row): row is Element => isElement(row) && row.name === "tr").map(row =>
      row.children.filter((cell): cell is Element => isElement(cell) && (cell.name === "th" || cell.name === "td"))
        .map(node => ({node, horizontal: span(node.attribs.colspan), vertical: Math.max(1, span(node.attribs.rowspan))})));
    const rowWidths = grouped.map(row => row.reduce((n, cell) => n + Math.max(1, cell.horizontal), 0));
    const widest = rowWidths.reduce((a, b) => Math.max(a, b), 1);
    for (let i = 0; i < grouped.length; i++) for (const cell of grouped[i]) {
      if (!cell.horizontal) cell.horizontal = widest - rowWidths[i] + 1;
    }
    return grouped;
  });
}

function slots(matrix: Cell[][]): {grid: Slot[][]; count: number} {
  const boundaries = new Set([0]);
  const grid: Slot[][] = [];
  let carry: {at: number; expires: number; cell: Cell}[] = [];
  // A physical allocation per colspan lets huge spans consume the isolate.
  // Only the places where a cell actually starts or ends affect rendering.
  for (let i = 0; i < matrix.length; i++) {
    const row: Slot[] = [];
    const next: typeof carry = [];
    let column = 0, previous = 0;
    const place = (cell: Cell, continued: boolean) => {
      const right = column + cell.horizontal;
      row.push({cell, left: column, right, continued});
      boundaries.add(right);
      column = right;
    };
    const overhang = (item: typeof carry[number]) => {
      place(item.cell, true);
      if (item.expires > i + 1) next.push(item);
    };
    for (const cell of matrix[i]) {
      while (previous < carry.length && carry[previous].at <= column) overhang(carry[previous++]);
      if (cell.vertical > 1) next.push({at: column, expires: i + cell.vertical, cell});
      place(cell, false);
    }
    while (previous < carry.length) overhang(carry[previous++]);
    grid.push(row);
    carry = next;
  }

  const compressed = new Map([...boundaries].sort((a, b) => a - b).map((v, i) => [v, i]));
  for (const row of grid) for (const cell of row) {
    cell.left = compressed.get(cell.left)!;
    cell.right = compressed.get(cell.right)!;
  }
  return {grid, count: boundaries.size - 1};
}

function allocate(sizes: number[], minima: number[], width: number): number[] {
  const total = sizes.reduce((a, b) => a + b, 0);
  if (total === 0) return sizes;
  const widths = sizes.map((size, i) => Math.min(size, Math.max(Math.trunc(size * width / total), minima[i])));
  let remaining = widths.reduce((a, b) => a + b, 0) + widths.length - 1 - width;
  while (remaining-- > 0) {
    let widest = 0;
    const spare = (i: number) => Math.max(0, widths[i] - minima[i]);
    for (let i = 1; i < widths.length; i++) {
      if (spare(i) > spare(widest) || (spare(i) === spare(widest) && widths[i] > widths[widest])) widest = i;
    }
    widths[widest]--;
  }
  return widths;
}

function pad(line: Line | undefined, size: number): string {
  if (line instanceof Border) line.grow(size);
  const text = line?.toString() ?? "";
  return text + " ".repeat(Math.max(0, size - width(text)));
}

class Renderer {
  #links: string[] = [];
  #estimates = new WeakMap<ChildNode, Estimate>();
  #layouts = new WeakMap<Element, ReturnType<typeof slots>>();

  render(body: Element): string {
    const output = new Lines(columns);
    this.#children(body, output, 0);
    const lines = output.finish().map(line => line.toString());
    if (this.#links.length) {
      if (lines.length) lines.push("");
      for (let i = 0; i < this.#links.length; i++) {
        const note = `[${i + 1}]: ${this.#links[i].replaceAll("\n", " ")}`;
        for (const piece of splitLine(note, columns)) lines.push(piece);
      }
    }
    return lines.length ? lines.join("\n") + "\n" : "";
  }

  #children(node: Element, lines: Lines, depth: number): void {
    for (const child of node.children) this.#visit(child, lines, depth);
  }

  #prefixed(element: Element, lines: Lines, depth: number, prefix: string, rest: string, block = false): void {
    const child = new Lines(Math.max(1, lines.width - width(prefix)));
    this.#children(element, child, depth);
    const content = child.finish();
    if (!content.length) return;
    if (block) lines.startBlock();
    else lines.flush();
    for (let i = 0; i < content.length; i++) lines.add((i ? rest : prefix) + content[i].toString());
    if (block) lines.endBlock();
  }

  #list(node: Element, lines: Lines, depth: number): void {
    const items = node.children.filter((item): item is Element => isElement(item) && item.name === "li");
    if (!items.length) return;
    const raw = node.attribs.start;
    const start = raw && /^[+-]?\d+$/.test(raw) ? BigInt.asIntN(64, BigInt(raw)) : 1n;
    const prefix = (i: number) => node.name === "ul" ? "* " : `${BigInt.asIntN(64, start + BigInt(i))}. `;
    const prefixWidth = Math.max(prefix(0).length, prefix(items.length - 1).length);
    for (let i = 0; i < items.length; i++) {
      this.#prefixed(items[i], lines, depth, prefix(i).padEnd(prefixWidth), " ".repeat(prefixWidth));
    }
  }

  #estimate(node: ChildNode, depth: number): Estimate {
    const prior = this.#estimates.get(node);
    if (prior) return prior;
    if (node.type === "text") {
      const size = width(node.data.trim().replace(/\p{White_Space}+/gu, " ")) + Number(whitespace.test(node.data[0] ?? ""));
      return [size, Math.min(3, size)];
    }
    if (depth > maxDepth || !isElement(node) || invisible.has(node.name)) return [0, 0];
    if (node.name === "br") return [1, 1];
    if (node.name === "table") {
      const {grid, count} = this.#layout(node);
      const [sizes, minima] = this.#dimensions(grid, count, depth + 1, "sum");
      const separators = Math.max(0, count - 1);
      const result: Estimate = [sizes.reduce((a, b) => a + b, separators), minima.reduce((a, b) => a + b, separators)];
      this.#estimates.set(node, result);
      return result;
    }

    let size = 0, minimum = 0;
    for (const child of node.children) {
      const [childSize, childMin] = this.#estimate(child, depth + 1);
      size += childSize;
      minimum = Math.max(minimum, childMin);
    }
    const prefix = node.name === "img" && node.attribs.src && node.attribs.alt ? width(node.attribs.alt) + 2
      : node.name === "a" && node.attribs.href !== undefined ? 5
      : node.name === "dd" || node.name === "blockquote" || node.name === "ul" ? 2
      : node.name === "ol" ? 3 : /^h[1-6]$/.test(node.name) ? Number(node.name[1]) + 1 : 0;
    const result: Estimate = [size + prefix, minimum + Math.min(5, prefix)];
    this.#estimates.set(node, result);
    return result;
  }

  #layout(table: Element): ReturnType<typeof slots> {
    let layout = this.#layouts.get(table);
    if (!layout) this.#layouts.set(table, layout = slots(rows(table)));
    return layout;
  }

  #dimensions(grid: Slot[][], count: number, depth: number, mode: "max" | "sum"): [number[], number[]] {
    const sizes = Array<number>(count).fill(0), minima = sizes.slice();
    for (const row of grid) for (const slot of row) {
      if (slot.continued) continue;
      const [estimate, minimum] = this.#estimate(slot.cell.node, depth);
      const span = slot.right - slot.left;
      const size = Math.trunc(estimate / span), min = Math.trunc(minimum / span);
      for (let i = slot.left; i < slot.right; i++) {
        sizes[i] = mode === "sum" ? sizes[i] + size : Math.max(sizes[i], size);
        minima[i] = Math.max(minima[i], min);
      }
    }
    return [sizes, minima];
  }

  #row(cells: Slot[], prefixWidths: number[], active: Map<Cell, RowCell>, depth: number): RowCell[] {
    const content: RowCell[] = [];
    let x = 0;
    for (const slot of cells) {
      const cellWidth = prefixWidths[slot.right] - prefixWidths[slot.left];
      if (!cellWidth) continue;
      const size = cellWidth + slot.right - slot.left - 1;
      let cell = active.get(slot.cell);
      if (!cell) {
        const sub = new Lines(size);
        if (!slot.continued) this.#children(slot.cell.node, sub, depth);
        cell = {x, size, remaining: slot.continued ? 1 : slot.cell.vertical, lines: sub.finish(), index: 0};
        if (cell.remaining > 1) active.set(slot.cell, cell);
      }
      content.push(cell);
      x += size + 1;
    }
    return content;
  }

  #table(table: Element, output: Lines, depth: number): void {
    const {grid, count} = this.#layout(table);
    if (!count) return;
    const [sizes, minima] = this.#dimensions(grid, count, depth, "max");
    output.startBlock();
    if (minima.reduce((a, b) => a + b, 0) + count - 1 > output.width) {
      output.add(new Border(output.width));
      for (const row of grid) {
        for (let i = 0; i < row.length; i++) {
          if (i) output.add("/".repeat(output.width));
          const child = new Lines(output.width);
          if (!row[i].continued) this.#children(row[i].cell.node, child, depth);
          child.finish().forEach(line => output.add(line));
        }
        output.add(new Border(output.width));
      }
      return;
    }
    const widths = allocate(sizes, minima, output.width);
    const prefixWidths = [0];
    for (const size of widths) prefixWidths.push(prefixWidths[prefixWidths.length - 1] + size);
    const total = prefixWidths[count] + Math.max(0, widths.filter(size => size > 0).length - 1);
    if (!total) return;

    const active = new Map<Cell, RowCell>();
    let prior = new Border(total);
    output.add(prior);
    for (const row of grid) {
      const cells = this.#row(row, prefixWidths, active, depth);
      if (!cells.length || (!row.some(slot => slot.continued) && !cells.some(cell => cell.lines.length))) continue;
      const last = cells[cells.length - 1];
      const next = new Border(last.x + last.size);
      prior.grow(last.x + last.size);
      for (const cell of cells.slice(0, -1)) {
        prior.join(cell.x + cell.size, DOWN);
        next.join(cell.x + cell.size, UP);
      }
      for (const cell of cells) {
        const top = cell.lines[cell.index];
        if (top instanceof Border) { prior.merge(top, cell.x, DOWN); cell.index++; }
        const bottom = cell.lines[cell.lines.length - 1];
        if (bottom instanceof Border && cell.index < cell.lines.length) {
          next.merge(bottom, cell.x, UP);
          cell.padding = bottom.extendAbove();
          cell.lines.pop();
        }
      }
      const height = cells.reduce((max, cell) => Math.max(max,
        Math.floor((cell.lines.length - cell.index) / cell.remaining)), 0);
      for (let i = 0; i < height; i++) {
        output.add(cells.map(cell => pad(cell.lines[cell.index + i] ?? cell.padding, cell.size)).join("│"));
      }
      for (const slot of row) {
        const cell = active.get(slot.cell);
        if (!cell) continue;
        cell.remaining--;
        if (!cell.remaining) active.delete(slot.cell);
        else {
          next.hole(cell.x, cell.size, pad(cell.lines[cell.index + height] ?? cell.padding, cell.size));
          cell.index += height + 1;
        }
      }
      output.add(next);
      prior = next;
    }
  }

  #visit(node: ChildNode, lines: Lines, depth: number): void {
    if (node.type === "text") { lines.text(node.data); return; }
    if (!isElement(node) || invisible.has(node.name)) return;
    if (depth >= maxDepth) throw new Error("html_text_depth");
    depth++;

    switch (node.name) {
      case "p":
        if (!node.children.some(child => linkProjection(child, depth) !== "absent")) return;
        lines.startBlock();
        this.#children(node, lines, depth);
        lines.endBlock();
        return;
      case "div":
        lines.flush();
        this.#children(node, lines, depth);
        lines.flush();
        return;
      case "br": lines.break(); return;
      case "wbr": lines.text("\u200b"); return;
      case "pre": {
        const child = new Lines(lines.width, true);
        this.#children(node, child, depth);
        lines.startBlock();
        child.finish().forEach(line => lines.add(line));
        lines.endBlock();
        return;
      }
      case "blockquote": this.#prefixed(node, lines, depth, "> ", "> ", true); return;
      case "ul": case "ol": this.#list(node, lines, depth); return;
      case "dl":
        if (!node.children.some(child => linkProjection(child, depth) !== "absent")) return;
        lines.startBlock();
        for (const child of node.children) {
          if (isElement(child) && (child.name === "dt" || child.name === "dd")) this.#visit(child, lines, depth);
        }
        return;
      case "dd": this.#prefixed(node, lines, depth, "  ", "  "); return;
      case "dt": lines.flush(); break;
      case "table": this.#table(node, lines, depth); return;
      case "a": this.#link(node, lines, depth); return;
      case "img":
        if (node.attribs.src && node.attribs.alt) lines.text(`[${node.attribs.alt}]`);
        return;
      case "s": case "del":
        lines.strike++;
        this.#children(node, lines, depth);
        lines.strike--;
        return;
      case "sup": {
        const [child] = node.children;
        if (node.children.length === 1 && child.type === "text" && /^\d+$/.test(child.data)) {
          lines.text(child.data.replace(/\d/g, (n) => "⁰¹²³⁴⁵⁶⁷⁸⁹"[Number(n)]));
        } else {
          lines.text("^{");
          this.#children(node, lines, depth);
          lines.text("}");
        }
        return;
      }
    }
    if (/^h[1-6]$/.test(node.name)) {
      const prefix = "#".repeat(Number(node.name[1])) + " ";
      this.#prefixed(node, lines, depth, prefix, prefix, true);
      return;
    }
    const mark = marks.get(node.name);
    if (mark) lines.text(mark);
    this.#children(node, lines, depth);
    if (mark) lines.text(mark);
  }

  #link(node: Element, lines: Lines, depth: number): void {
    const href = node.attribs.href;
    if (href === undefined) {
      this.#children(node, lines, depth);
      return;
    }
    if (!node.children.some(child => linkProjection(child, depth) === "content")) return;
    const number = this.#links.push(href);
    lines.text("[");
    this.#children(node, lines, depth);
    lines.text(`][${number}]`);
  }
}

type LinkProjection = "absent" | "empty" | "content";

function linkProjection(node: ChildNode, depth: number): LinkProjection {
  if (node.type === "text") return /^\p{White_Space}*$/u.test(node.data) ? "empty" : "content";
  if (!isElement(node) || invisible.has(node.name)) return "absent";
  if (depth >= maxDepth) throw new Error("html_text_depth");
  if (node.name === "br") return "empty";
  if (node.name === "wbr") return "content";
  if (node.name === "img") {
    if (!node.attribs.src) return "absent";
    return /^\p{White_Space}*$/u.test(node.attribs.alt ?? "") ? "empty" : "content";
  }
  // Their established text decorations survive even without text children.
  if (node.name === "em" || node.name === "strong" || node.name === "b" || node.name === "code") return "content";
  const children = node.children.map(child => linkProjection(child, depth + 1));
  if (node.name === "a" && node.attribs.href !== undefined) {
    return children.includes("content") ? "content" : "absent";
  }
  const exists = children.some(child => child !== "absent");
  // html2text tests render nodes shallowly: a container around whitespace is
  // content even though its text child is empty. Do not recurse for visibility.
  if (node.name === "ol" || node.name === "dl") {
    if (!exists) return "absent";
    const kinds = node.name === "ol" ? ["li"] : ["dt", "dd"];
    return node.children.some((child, i) => isElement(child) && kinds.includes(child.name) && children[i] !== "absent")
      ? "content" : "empty";
  }
  if (exists) return "content";
  return /^(?:em|i|ins|strong|b|s|del|code|h[1-6]|li|sup|pre|dt|dd)$/.test(node.name) ? "empty" : "absent";
}

export function htmlToText(source: string): string {
  try {
    const document = parse<Htmlparser2TreeAdapterMap>(source, html);
    const root = document.children.find((node): node is Element => isElement(node) && node.name === "html");
    const body = root?.children.find((node): node is Element => isElement(node) && node.name === "body");
    return body ? new Renderer().render(body) : "";
  } catch {
    return "";
  }
}
