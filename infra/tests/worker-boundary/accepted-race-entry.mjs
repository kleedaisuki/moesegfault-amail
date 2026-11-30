/** Test-only WorkerEntrypoint adapter; import the actual built Rust shim unchanged. */
import MailApi from "../../../legacy/crates/mail-worker/entry/api.mjs";
import MailMaintenance from "../../../legacy/crates/mail-worker/entry/maintenance.mjs";

/** Match the admission transition, independently of lifetime CASE projections. */
function isAcceptance(sql) {
  const normalized = sql.replace(/\s+/g, " ").trim();
  return normalized.startsWith("UPDATE send_requests SET state='accepted',provider_id=?1,")
    && normalized.includes("request_id=?4 WHERE owner_iss=?5 AND owner_sub=?6 AND idem_key=?7 AND state='submitting'");
}

/** Preserve native statement semantics, intercepting only a committed acceptance. */
function statement(native, sql, control, pauseClaim, nativeDatabase, values = []) {
  return new Proxy(native, {
    get(target, key) {
      if (key === "constructor") return target.constructor;
      if (key === "bind") return (...args) => statement(target.bind(...args), sql, control, pauseClaim, nativeDatabase, args);
      if ((key === "run" || key === "first") && isAcceptance(sql)) {
        return async (...args) => {
          // D1 changes includes trigger writes. Read the exact PK before/after
          // this native commit rather than mistaking total_changes for row count.
          const read = () => nativeDatabase.prepare(
            "SELECT state,provider_id FROM send_requests WHERE owner_iss=?1 AND owner_sub=?2 AND idem_key=?3",
          ).bind(values[4], values[5], values[6]).first();
          const before = await read();
          const result = await target[key](...args);
          const after = await read();
          const acknowledged = key === "first" ? result !== null : result.success;
          if (acknowledged && before?.state === "submitting") {
            if (after?.state !== "accepted" || after.provider_id !== values[0]) {
              throw new Error("synthetic committed acceptance witness mismatch");
            }
            const response = await control.fetch("https://test.invalid/after-accepted", { method: "POST" });
            if (!response.ok) throw new Error("synthetic acceptance barrier failed");
          }
          return result;
        };
      }
      if (key === "run" && pauseClaim && sql.replace(/\s+/g, " ").trim().startsWith("UPDATE send_requests SET index_projection_token=?9,index_projection_lease_until=?11")) {
        return async () => {
          const result = await target.run();
          if (result.success && result.meta?.changes === 1) {
            const response = await control.fetch("https://test.invalid/after-claim", { method: "POST" });
            if (!response.ok) throw new Error("synthetic lease barrier failed");
          }
          return result;
        };
      }
      const value = Reflect.get(target, key, target);
      return typeof value === "function" ? value.bind(target) : value;
    },
  });
}

/** Keep constructor identity and all SQL/storage execution in real local D1. */
function database(native, control, pauseClaim) {
  return new Proxy(native, {
    get(target, key) {
      if (key === "constructor") return target.constructor;
      if (key === "prepare") return sql => statement(target.prepare(sql), sql, control, pauseClaim, target);
      const value = Reflect.get(target, key, target);
      return typeof value === "function" ? value.bind(target) : value;
    },
  });
}

/** Wrap bindings identically for HTTP and Cron; native stores remain shared. */
function bindings(env) {
  return {
    ...env,
    MAIL_DB: database(env.MAIL_DB, env.TEST_CONTROL, env.RACE_CLAIM_BARRIER === "1"),
    EMAIL: {
      /** The real Rust SendEmailBuilder still crosses the JS binding boundary. */
      async send(builder) {
        if (!builder || typeof builder.subject !== "string") throw new Error("synthetic builder contract");
        const response = await env.TEST_CONTROL.fetch("https://test.invalid/send", { method: "POST" });
        if (!response.ok) throw new Error("synthetic provider failure");
        return response.json();
      },
    },
  };
}

/** HTTP barriers around the actual fetch-only production adapter. */
export default class AcceptedRaceWorker extends MailApi {
  constructor(ctx, env) { super(ctx, bindings(env)); }
}

/** Scheduled barriers around the actual scheduled-only production adapter. */
export class AcceptedRaceMaintenance extends MailMaintenance {
  constructor(ctx, env) { super(ctx, bindings(env)); }
}
