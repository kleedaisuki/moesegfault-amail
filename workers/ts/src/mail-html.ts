import {selectAll} from "css-select";
import type {CssNode, Selector} from "css-tree";
import generate from "css-tree/generator";
import parseCss from "css-tree/parser";
import type {ChildNode, Element} from "domhandler";
import {convert, type FormatCallback} from "html-to-text";
import {parse as parseHtml, serialize} from "parse5";
import {adapter, type Htmlparser2TreeAdapterMap} from "parse5-htmlparser2-tree-adapter";

// Preserve the established Ammonia HTML allowlists and Mail's CID/CSS additions.
const tags = new Set("a abbr acronym area article aside b bdi bdo blockquote br caption center cite code col colgroup data dd del details dfn div dl dt em figcaption figure footer h1 h2 h3 h4 h5 h6 header hgroup hr i img ins kbd li map mark nav ol p pre q rp rt rtc ruby s samp small span strike strong sub summary sup table tbody td th thead time tr tt u ul var wbr".split(" "));
const removeContent = new Set(["script", "style"]);
const tableAlign = ["align", "char", "charoff"];
const tagAttrs: Record<string, ReadonlySet<string>> = Object.fromEntries(Object.entries({
  a: ["href", "hreflang"],
  bdo: ["dir"],
  blockquote: ["cite"],
  col: [...tableAlign, "span"],
  colgroup: [...tableAlign, "span"],
  del: ["cite", "datetime"],
  hr: ["align", "size", "width"],
  img: ["align", "alt", "height", "src", "width"],
  ins: ["cite", "datetime"],
  ol: ["start"],
  q: ["cite"],
  table: [...tableAlign, "summary"],
  tbody: tableAlign,
  td: [...tableAlign, "colspan", "headers", "rowspan"],
  tfoot: tableAlign,
  th: [...tableAlign, "colspan", "headers", "rowspan", "scope"],
  thead: tableAlign,
  tr: tableAlign,
}).map(([name, attrs]) => [name, new Set(attrs)]));
const allowedStyles = new Set("color background-color font-family font-size font-style font-weight text-align text-decoration line-height width height padding margin border border-color border-style border-width display vertical-align".split(" "));
const urlAttrs = new Set(["href", "src", "cite"]);
const schemes = new Set("bitcoin cid ftp ftps geo http https im irc ircs magnet mailto mms mx news nntp openpgp4fpr sip sms smsto ssh tel url webcal wtai xmpp".split(" "));
const isElement = (node: ChildNode): node is Element =>
  node.type === "tag" || node.type === "script" || node.type === "style";

function urlAllowed(value: string): boolean {
  // WHATWG URL preprocessing trims C0 edges and removes ASCII tab/newline, not middle spaces.
  const normalized = value.replace(/^[\x00-\x20]+|[\x00-\x20]+$/g, "").replace(/[\t\n\r]/g, "");
  const scheme = /^([a-z][a-z0-9+.-]*):/i.exec(normalized)?.[1];
  return scheme === undefined || schemes.has(scheme.toLowerCase());
}

type Specificity = [number, number, number, number, number];
const difference = (a: Specificity, b: Specificity): number => {
  for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return a[i] - b[i];
  return 0;
};

interface Style {
  property: string;
  value: string;
  important: boolean;
}
function declaration(node: CssNode): Style[] {
  if (node.type !== "Declaration" || node.value.type === "Raw") return [];
  const property = node.property.toLowerCase();
  if (!allowedStyles.has(property)) return [];
  const value = generate(node.value);
  return value.length === 0 ? [] : [{property, value, important: node.important === true}];
}

function declarations(node: CssNode): Style[] {
  if (node.type !== "Block" && node.type !== "DeclarationList") return [];
  return node.children.toArray().flatMap(declaration);
}

function specificity(selector: Selector): Specificity {
  const spec: Specificity = [0, 0, 0, 0, 0];
  for (const node of selector.children) {
    switch (node.type) {
      case "IdSelector": spec[2]++; break;
      case "ClassSelector": case "AttributeSelector": spec[3]++; break;
      case "TypeSelector":
        if (node.name.split("|").at(-1) !== "*") spec[4]++;
        break;
      case "PseudoElementSelector": spec[4]++; break;
      case "PseudoClassSelector": {
        if (node.name === "where") break;
        if (!["is", "not", "has"].includes(node.name)) spec[3]++;
        let max: Specificity = [0, 0, 0, 0, 0];
        for (const child of node.children ?? []) {
          const list = child.type === "SelectorList" ? child : child.type === "Nth" ? child.selector : null;
          if (list?.type !== "SelectorList") continue;
          for (const choice of list.children) {
            if (choice.type !== "Selector") continue;
            const weight = specificity(choice);
            if (difference(weight, max) > 0) max = weight;
          }
        }
        for (let i = 2; i < 5; i++) spec[i] += max[i];
        break;
      }
    }
  }
  return spec;
}

function inlineStyles(root: Htmlparser2TreeAdapterMap["document"]): void {
  const computed = new Map<Element, Map<string, Style & {priority: Specificity}>>();
  const apply = (node: Element, style: Style, weight: Specificity) => {
    let current = computed.get(node);
    if (!current) computed.set(node, current = new Map());
    const priority: Specificity = [Number(style.important), weight[1], weight[2], weight[3], weight[4]];
    const previous = current.get(style.property);
    if (!previous || difference(priority, previous.priority) >= 0) current.set(style.property, {...style, priority});
  };
  for (const sheet of selectAll<ChildNode, Element>("style", root.children)) {
    if (sheet.attribs["data-css-inline"] === "ignore") continue;
    const css = sheet.children.map(node => node.type === "text" ? node.data : "").join("");
    const stylesheet = parseCss(css);
    if (stylesheet.type !== "StyleSheet") continue;
    for (const rule of stylesheet.children) {
      if (rule.type !== "Rule" || rule.prelude.type !== "SelectorList") continue;
      const styles = declarations(rule.block);
      if (styles.length === 0) continue;
      for (const selector of rule.prelude.children) {
        if (selector.type !== "Selector") continue;
        try {
          const weight = specificity(selector);
          for (const node of selectAll<ChildNode, Element>(generate(selector), root.children)) {
            if (node.attribs["data-css-inline"] === "ignore") continue;
            for (const style of styles) apply(node, style, weight);
          }
        } catch {
          // No remote stylesheets, selector extensions, or dynamic pseudo-classes are evaluated.
        }
      }
    }
  }
  for (const node of selectAll<ChildNode, Element>("[style]", root.children)) {
    const value = parseCss(node.attribs.style, {context: "declarationList"});
    for (const style of declarations(value)) apply(node, style, [0, 1, 0, 0, 0]);
    delete node.attribs.style;
  }
  for (const [node, styles] of computed) {
    node.attribs.style = Array.from(styles.values(), s =>
      `${s.property}:${s.value}${s.important ? " !important" : ""}`).join(";");
  }
}

function clean(nodes: ChildNode[]): ChildNode[] {
  const cleaned: ChildNode[] = [];
  // Traverse iteratively: an untrusted deeply nested message must not consume the JS stack.
  const stack = [{nodes, output: cleaned, index: 0}];
  while (stack.length > 0) {
    const top = stack[stack.length - 1];
    if (top.index === top.nodes.length) { stack.pop(); continue; }
    const node = top.nodes[top.index++];
    if (node.type === "text") {
      top.output.push(node);
      continue;
    }
    if (!isElement(node) || removeContent.has(node.name)) continue;
    if (!tags.has(node.name)) {
      stack.push({nodes: node.children, output: top.output, index: 0});
      continue;
    }
    const attrs = node.attribs;
    for (const [name, value] of Object.entries(attrs)) {
      if ((name !== "lang" && name !== "title" && name !== "style" && !tagAttrs[node.name]?.has(name)) ||
          (urlAttrs.has(name) && !urlAllowed(value))) delete attrs[name];
    }
    if (node.name === "a") attrs.rel = "noopener noreferrer";
    const children = node.children;
    const output: ChildNode[] = [];
    node.children = output;
    top.output.push(node);
    stack.push({nodes: children, output, index: 0});
  }
  return cleaned;
}

export function sanitizeHtml(source: string): string {
  const document = parseHtml<Htmlparser2TreeAdapterMap>(source, {treeAdapter: adapter});
  inlineStyles(document);
  document.children = clean(document.children);
  return serialize(document, {treeAdapter: adapter});
}

export function htmlToText(html: string): string {
  const links: string[] = [];
  const heading: FormatCallback = (node, walk, builder) => {
    const prefix = "#".repeat(Number(node.name?.at(-1))) + " ";
    builder.openBlock({leadingLineBreaks: 2, reservedLineLength: prefix.length});
    walk(node.children ?? [], builder);
    builder.closeBlock({trailingLineBreaks: 2, blockTransform: text =>
      text ? prefix + text.replace(/\n/g, "\n" + " ".repeat(prefix.length)) : ""});
  };
  const anchor: FormatCallback = (node, walk, builder) => {
    const href = node.attribs?.href;
    if (!href || !node.children?.length) { walk(node.children ?? [], builder); return; }
    links.push(href);
    const number = links.length;
    builder.addInline("[");
    walk(node.children, builder);
    builder.addInline(`][${number}]`);
  };
  const image: FormatCallback = (node, _walk, builder) => {
    if (node.attribs?.src && node.attribs.alt) builder.addInline(`[${node.attribs.alt}]`);
  };
  const strike: FormatCallback = (node, walk, builder) => {
    builder.pushWordTransform(text => Array.from(text, c => /\s/u.test(c) ? c : c + "\u0336").join(""));
    walk(node.children ?? [], builder);
    builder.popWordTransform();
  };
  try {
    const text = convert(html, {
      wordwrap: 80, limits: {maxInputLength: 25 * 1024 * 1024},
      formatters: {mailHeading: heading, mailAnchor: anchor, mailImage: image, mailStrike: strike},
      selectors: [
        ...[1, 2, 3, 4, 5, 6].map(n => ({selector: `h${n}`, format: "mailHeading"})),
        {selector: "a", format: "mailAnchor"}, {selector: "img", format: "mailImage"},
        {selector: "s", format: "mailStrike"}, {selector: "strike", format: "mailStrike"},
        {selector: "ul", options: {itemPrefix: "* "}},
      ],
    });
    if (!text) return "";
    const footnotes = links.length ? "\n\n" + links.map((link, i) => `[${i + 1}]: ${link}`).join("\n") : "";
    return text + footnotes + "\n";
  } catch {
    return "";
  }
}
