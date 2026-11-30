/** Run the same boundary assertions against legacy source or checked TS bundles. */
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "../../..");
const artifact = process.env.AMAIL_WORKER_CANDIDATE;
const aliases = {
  api: "legacy/crates/mail-worker/entry/api.mjs",
  maintenance: "legacy/crates/mail-worker/entry/maintenance.mjs",
  events: "legacy/workers/mail-events/entry/queue.mjs",
  "trace-sink": "legacy/workers/trace-sink/entry/queue.mjs",
};
const wrapperRoles = {
  "accepted-race-entry.mjs": ["api", "maintenance"],
  "accepted-race-maintenance-entry.mjs": ["api", "maintenance"],
  "r2-archive-observer.mjs": ["maintenance"],
  "trace-sink-entry.mjs": ["trace-sink"],
};

export function boundaryRoot(legacyRoot) {
  return artifact ? ROOT : legacyRoot;
}

export function runtimeEntry(role) {
  return artifact ? path.resolve(artifact, `${role}.mjs`) : path.resolve(ROOT, aliases[role]);
}

export function runtimeWrapper(name) {
  const wrapper = path.join(HERE, name);
  if (!artifact) return { modules: true, scriptPath: wrapper };
  const files = [{ type: "ESModule", path: wrapper }];
  if (name === "accepted-race-maintenance-entry.mjs") {
    files.push({ type: "ESModule", path: path.join(HERE, "accepted-race-entry.mjs") });
  }
  for (const role of wrapperRoles[name]) {
    // The wrapper's imports resolve to the candidate bytes, not legacy source.
    files.push({ type: "ESModule", path: path.resolve(ROOT, aliases[role]),
      contents: readFileSync(runtimeEntry(role), "utf8") });
  }
  return { modules: files, scriptPath: undefined };
}

export function migrationSource(legacy) {
  return artifact ? path.resolve(artifact, "mail-migrations") : legacy;
}
