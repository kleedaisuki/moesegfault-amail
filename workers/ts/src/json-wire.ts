/** JSON.parse resolves duplicate fields last-wins; serde's closed structs reject
 * duplicate declared fields. Scan tokens only after the native syntax check. */
export function rejectDuplicateFields(raw: string, topLevel?: ReadonlySet<string>): void {
  const tokens = /"(?:[^"\\]|\\.)*"|[{}\[\]]/g;
  const containers: Array<Set<string> | null> = [];
  for (const match of raw.matchAll(tokens)) {
    const token = match[0];
    switch (token) {
      case "{": containers.push(!topLevel || containers.length === 0 ? new Set() : null); break;
      case "[": containers.push(null); break;
      case "}":
      case "]": containers.pop(); break;
      default: {
        const fields = containers.at(-1);
        if (!fields) break;
        let end = match.index + token.length;
        while (raw[end] === " " || raw[end] === "\t" || raw[end] === "\n" || raw[end] === "\r") end++;
        if (raw[end] !== ":") break;
        const field = token.includes("\\") ? JSON.parse(token) as string : token.slice(1, -1);
        if (topLevel && !topLevel.has(field)) break;
        if (fields.has(field)) throw new SyntaxError("duplicate field");
        fields.add(field);
        break;
      }
    }
  }
}
