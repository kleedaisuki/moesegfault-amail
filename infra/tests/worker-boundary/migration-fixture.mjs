/** Apply the production migrations to isolated test D1 in filename order. */
import assert from "node:assert/strict";
import { readFile, readdir } from "node:fs/promises";
import path from "node:path";
import { stripSqlLineComments } from "./sql-comments.mjs";
import { migrationSource } from "./runtime-entry.mjs";

/** Frame this repository's migrations as one-line statements for D1.exec(). */
export function migrationStatements(sql) {
  const statements = [];
  let lines = [];
  let trigger = false;
  for (const raw of sql.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line) continue;
    if (lines.length === 0) trigger = /^CREATE\s+TRIGGER\b/i.test(line);
    lines.push(line);
    const semicolon = line.indexOf(";");
    if (!trigger && semicolon >= 0) {
      assert.equal(semicolon, line.length - 1,
        "unsupported multiple or quoted semicolons in one migration line");
    }
    const complete = trigger ? /^END;$/i.test(line) : semicolon >= 0;
    if (!complete) continue;
    statements.push(lines.join(" "));
    lines = [];
  }
  assert.equal(lines.length, 0, "migration ended with an incomplete statement");
  assert.ok(statements.length > 0, "migration has no SQL statements");
  return statements;
}

/** Apply all history, or a contiguous slice for actual old-schema upgrade fixtures. */
export async function applyMigrations(db, migrationsDir, { from = 1, through } = {}) {
  migrationsDir = migrationSource(migrationsDir);
  const names = (await readdir(migrationsDir)).filter((name) => /^\d{4}_.*\.sql$/.test(name)).sort();
  assert.ok(names.length >= 8, "address scheduling migration is required");
  const last = through ?? names.length;
  assert.ok(Number.isInteger(from) && Number.isInteger(last) && from >= 1 && from <= last && last <= names.length,
    "migration range must select contiguous production history");
  for (let n = 0; n < names.length; n++) {
    const name = names[n];
    assert.equal(name.slice(0, 4), String(n + 1).padStart(4, "0"), "migrations must be contiguous");
    if (n + 1 < from || n + 1 > last) continue;
    const sql = await readFile(path.join(migrationsDir, name), "utf8");
    // D1.exec splits on newlines, not SQL statement boundaries.
    for (const statement of migrationStatements(stripSqlLineComments(sql))) {
      await db.exec(statement);
    }
  }
}

/** Explicit fixture-only Free owner initialization; never bypass resource guards. */
export async function seedResourceAccount(db, issuer, subject) {
  await db.prepare("INSERT OR IGNORE INTO resource_accounts(owner_iss,owner_sub) VALUES(?1,?2)")
    .bind(issuer, subject).run();
  await db.prepare("INSERT OR IGNORE INTO resource_periods(owner_iss,owner_sub,period_start,period_end,accounted_at) VALUES(?1,?2,unixepoch('now','start of month'),unixepoch('now','start of month','+1 month'),unixepoch())")
    .bind(issuer, subject).run();
}

/** Synthetic-only consent setup for tests whose purpose is provider processing. */
export async function seedSemanticConsent(db, issuer, subject) {
  await db.prepare("INSERT INTO semantic_preferences(owner_iss,owner_sub,enabled,generation) VALUES(?1,?2,1,1)")
    .bind(issuer, subject).run();
}
