import { asciiLowerCase, validRoutingAddress } from "./address-format";

export const STORED_SENDER_ADDRESS = "_amail_sender_address";

type State = "initial" | "bare" | "quotedName" | "afterQuote" | "afterAngle";
type Addresses = {mailboxes: string[]; hasGroup: boolean};
const whitespace = /\p{White_Space}/u;

function bareMailbox(value: string): string {
  let end = value.length;
  while (end > 0 && whitespace.test(value[end - 1])) end--;
  return value.slice(0, end);
}

// Match mailparse 0.16.1's addrparse over an already decoded header, without
// retaining display names. This does not validate SMTP envelope addresses.
function parseAddresses(value: string): Addresses | null {
  const mailboxes: string[] = [];
  let state: State = "initial";
  let hasGroup = false;
  let inGroup = false;
  let bare = "";
  for (let i = 0; i < value.length; i++) {
    const char = value[i];
    if (state === "quotedName") {
      if (char === "\\") i++;
      else if (char === '"') state = "afterQuote";
      continue;
    }
    if (char === "<" && state !== "afterAngle") {
      const end = value.indexOf(">", i + 1);
      if (end === -1) return null;
      const address = value.slice(i + 1, end);
      if (!address.includes("@")) return null;
      mailboxes.push(address);
      state = "afterAngle";
      i = end;
      continue;
    }
    if (char === "(" && (state === "bare" || state === "afterAngle")) {
      // The legacy comment scanner ends at the first closing parenthesis.
      const end = value.indexOf(")", i + 1);
      if (end === -1) return null;
      i = end;
      continue;
    }
    switch (state) {
      case "initial":
        if (char === ";") {
          if (!inGroup) return null;
          inGroup = false;
        } else if (char === '"') {
          state = "quotedName";
        } else if (!whitespace.test(char)) {
          bare = char;
          state = "bare";
        }
        break;
      case "bare":
        if (char === "," || char === ";") {
          const address = bareMailbox(bare);
          if (!address.includes("@")) return null;
          mailboxes.push(address);
          if (char === ";") inGroup = false;
          state = "initial";
        } else if (char === ":") {
          if (inGroup) return null;
          hasGroup = true;
          inGroup = i + 1 < value.length;
          state = "initial";
        } else {
          bare += char;
        }
        break;
      case "afterQuote":
        // A quoted prefix is a display name, not a bare local part. The
        // following text may still supply an angle address (or a group name).
        if (char === ":") {
          if (inGroup) return null;
          hasGroup = true;
          inGroup = i + 1 < value.length;
          state = "initial";
        } else if (char === '"') {
          state = "quotedName";
        }
        break;
      case "afterAngle":
        if (char === ";" || char === ",") {
          if (char === ";") inGroup = false;
          state = "initial";
        } else if (!whitespace.test(char)) {
          return null;
        }
        break;
    }
  }
  if (inGroup) return null;
  if (state === "bare") {
    const address = bareMailbox(bare);
    if (!address.includes("@")) return null;
    mailboxes.push(address);
  } else if (state !== "initial" && state !== "afterAngle") {
    return null;
  }
  return {mailboxes, hasGroup};
}

export function inboundRecipients(value: string): string[] {
  return parseAddresses(value)?.mailboxes ?? [value];
}

export function singleInboundMailbox(value: string): string | undefined {
  const result = parseAddresses(value);
  return result?.hasGroup === false && result.mailboxes.length === 1 ? result.mailboxes[0] : undefined;
}


export function canonicalSenderAddress(value: string): string | null {
  const address = singleInboundMailbox(value)?.trim();
  return address && validRoutingAddress(address) ? asciiLowerCase(address) : null;
}
