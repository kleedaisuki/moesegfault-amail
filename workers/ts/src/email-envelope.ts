const encoder = new TextEncoder();

export function asciiLower(value: string): string {
  return value.replace(/[A-Z]/g, (character) => character.toLowerCase());
}

export function utf8Length(value: string): number {
  return encoder.encode(value).length;
}

export function requiredString(value: unknown): string {
  if (typeof value !== "string") throw new Error("missing string binding");
  return value;
}

/** The provider size is only a hint; enforce the same bound while reading. */
export async function readMime(
  message: ForwardableEmailMessage,
  limit: number,
): Promise<Uint8Array<ArrayBuffer> | null> {
  const size = message.rawSize;
  if (!Number.isFinite(size) || size < 0 || size > limit) return null;

  let bytes = new Uint8Array(Math.trunc(size));
  let used = 0;
  const reader = message.raw.getReader();
  try {
    for (;;) {
      const chunk = await reader.read();
      if (chunk.done) return bytes.subarray(0, used);
      const length = used + chunk.value.byteLength;
      if (length > limit) {
        // A cancellation failure does not change the permanent size rejection.
        void reader.cancel().catch(() => undefined);
        return null;
      }
      if (length > bytes.length) {
        const grown = new Uint8Array(Math.min(limit, Math.max(length, 2 * bytes.length)));
        grown.set(bytes);
        bytes = grown;
      }
      bytes.set(chunk.value, used);
      used = length;
    }
  } finally {
    reader.releaseLock();
  }
}
