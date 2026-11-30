const minI64 = -(1n << 63n);
const maxU64 = (1n << 64n) - 1n;

/** Preserve the original Queue structured-clone-to-JSON boundary and its failure cases. */
export function queueJson(value: unknown): unknown {
  return convert(value, new Set<object>());
}

function convert(value: unknown, seen: Set<object>): unknown {
  if (value == null) return null;
  switch (typeof value) {
    case "boolean":
    case "string":
      return value;
    case "number":
      return Number.isFinite(value) ? value : null;
    case "bigint":
      if (value >= minI64 && value <= maxU64) return Number(value);
      break;
    case "object":
      if (seen.has(value)) break;
      seen.add(value);
      try {
        return convertObject(value, seen);
      } finally {
        seen.delete(value);
      }
  }
  throw new TypeError("queue body is not representable as JSON");
}

function convertObject(value: object, seen: Set<object>): unknown {
  if (Array.isArray(value)) return Array.from(value, (entry) => convert(entry, seen));
  if (value instanceof ArrayBuffer || value instanceof Uint8Array
      || (Symbol.iterator in value && !(value instanceof Map))) {
    throw new TypeError("queue body is not representable as JSON");
  }
  const object: Record<string, unknown> = Object.create(null);
  const entries: Iterable<[unknown, unknown]> = value instanceof Map ? value : Object.entries(value);
  for (const [key, entry] of entries) {
    if (typeof key !== "string") throw new TypeError("queue object keys must be strings");
    object[key] = convert(entry, seen);
  }
  return object;
}
