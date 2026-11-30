export const RESERVED_LOCAL_PARTS = new Set([
  "admin", "administrator", "amail", "moesegfault", "mail", "login", "identity", "account",
  "api", "auth", "support", "security", "postmaster", "abuse", "noreply",
  "no-reply", "billing", "status", "cdn", "www", "root", "hostmaster", "webmaster", "help", "contact",
]);

export function asciiLowerCase(value: string): string {
  return value.replace(/[A-Z]/g, (letter) => letter.toLowerCase());
}

export function canonicalLocalPart(raw: string): string | null {
  const part = asciiLowerCase(raw);
  if (part.length < 3 || part.length > 32 || /[^a-z0-9.-]/.test(part) ||
      /^[.-]/.test(part) || /[.-]$/.test(part) || part.includes("..") || RESERVED_LOCAL_PARTS.has(part)) {
    return null;
  }
  return part;
}

export function validRoutingAddress(value: string): boolean {
  if (value.length > 254 || /[^\x21-\x7e]|[<>"(),;\\]/.test(value)) return false;
  const parts = value.split("@");
  if (parts.length !== 2) return false;
  const [local, domain] = parts as [string, string];
  if (local.length === 0 || local.length > 64 || !local.split(".").every(isAtom) || !domain.includes(".")) {
    return false;
  }
  // email_address 0.2.9 admits dtext literals and atext labels, not just DNS syntax.
  if (domain.startsWith("[") && domain.endsWith("]")) return !/[^\x21-\x5a\x5e-\x7e]/.test(domain.slice(1, -1));
  return domain.split(".").every((label) => label.length <= 63 && /^[a-zA-Z0-9]/.test(label) &&
    /[a-zA-Z0-9]$/.test(label) && isAtom(label));
}

function isAtom(value: string): boolean {
  return value.length > 0 && !/[^A-Za-z0-9!#$%&'*+\-/=?^_`{|}~]/.test(value);
}
