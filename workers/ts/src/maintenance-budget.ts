import type { MailDatabase } from "./common";

export const phases = [
  "addresses", "outbound", "embeddings", "storage", "deleted", "orphans", "search", "abuse", "billing",
] as const;

export type MaintenancePhase = (typeof phases)[number];
type Deferral = "budget" | "deadline";

const grants = {
  addresses: 170, outbound: 380, embeddings: 90, storage: 2, deleted: 65,
  orphans: 65, search: 5, abuse: 5, billing: 16,
} satisfies Record<MaintenancePhase, number>;

export class MaintenanceDeferred extends Error {
  constructor(readonly kind: Deferral) {
    super(kind === "budget" ? "maintenance_statement_budget_deferred" : "maintenance_deadline_deferred");
  }
}

class MeteredStatement implements D1PreparedStatement {
  readonly #inner: D1PreparedStatement;
  readonly #meter: PhaseDatabase;

  constructor(inner: D1PreparedStatement, meter: PhaseDatabase) {
    this.#inner = inner;
    this.#meter = meter;
  }

  bind(...values: unknown[]): D1PreparedStatement {
    return this.#meter.statement(this.#inner.bind(...values));
  }

  async first<T = unknown>(column?: string): Promise<T | null> {
    this.#meter.debit(1);
    return column === undefined ? this.#inner.first<T>() : this.#inner.first<T>(column);
  }

  async run<T = Record<string, unknown>>(): Promise<D1Result<T>> {
    this.#meter.debit(1);
    return this.#inner.run<T>();
  }

  async all<T = Record<string, unknown>>(): Promise<D1Result<T>> {
    this.#meter.debit(1);
    return this.#inner.all<T>();
  }

  async raw<T = unknown[]>(options: { columnNames: true }): Promise<[string[], ...T[]]>;
  async raw<T = unknown[]>(options?: { columnNames?: false }): Promise<T[]>;
  async raw<T = unknown[]>(options?: { columnNames?: boolean }): Promise<T[] | [string[], ...T[]]> {
    this.#meter.debit(1);
    return options?.columnNames ? this.#inner.raw<T>({ columnNames: true }) : this.#inner.raw<T>();
  }
}

export class PhaseDatabase implements MailDatabase {
  readonly #statements = new WeakMap<D1PreparedStatement, D1PreparedStatement>();
  #spent = 0;

  readonly #binding: MailDatabase;
  readonly #grant: number;
  readonly #global: { spent: number };

  constructor(binding: MailDatabase, grant: number, global: { spent: number }) {
    this.#binding = binding;
    this.#grant = grant;
    this.#global = global;
  }

  ensureRemaining(count: number): void {
    if (!Number.isSafeInteger(count) || count < 0 || count > this.#grant - this.#spent
      || count > 800 - this.#global.spent) throw new MaintenanceDeferred("budget");
  }

  debit(count: number): void {
    this.ensureRemaining(count);
    this.#spent += count;
    this.#global.spent += count;
  }

  statement(inner: D1PreparedStatement): D1PreparedStatement {
    const statement = new MeteredStatement(inner, this);
    this.#statements.set(statement, inner);
    return statement;
  }

  prepare(sql: string): D1PreparedStatement {
    return this.statement(this.#binding.prepare(sql));
  }

  async batch<T = unknown>(statements: D1PreparedStatement[]): Promise<D1Result<T>[]> {
    const prepared = statements.map((statement) => {
      const inner = this.#statements.get(statement);
      if (!inner) throw new Error("maintenance_batch_scope_mismatch");
      return inner;
    });
    this.debit(prepared.length);
    return this.#binding.batch<T>(prepared);
  }
}

const slotMs = 300_000;
const cutoffMs = 115_000;
const headroomMs = 60_000;
const sliceMs = 15_000;

export function phaseOrder(scheduledTime: number): MaintenancePhase[] {
  const start = Number.isFinite(scheduledTime) && scheduledTime >= 0
    ? Math.floor(scheduledTime / slotMs) % phases.length : 0;
  return [...phases.slice(start), ...phases.slice(0, start)];
}

function hasHeadroom(phase: MaintenancePhase, elapsed: number): boolean {
  return phase === "outbound" || phase === "addresses" ? elapsed <= cutoffMs - headroomMs : elapsed < cutoffMs;
}

export class MaintenanceTurn {
  readonly #global = { spent: 0 };
  readonly #entered = Date.now();
  #elapsed = 0;

  time(): number {
    const delta = Date.now() - this.#entered;
    this.#elapsed = Number.isFinite(delta) ? Math.max(this.#elapsed, delta) : Infinity;
    return this.#elapsed;
  }

  enter(phase: MaintenancePhase, binding: MailDatabase): { db: PhaseDatabase; turn: PhaseTurn } {
    const elapsed = this.time();
    if (!hasHeadroom(phase, elapsed)) throw new MaintenanceDeferred("deadline");
    return { db: new PhaseDatabase(binding, grants[phase], this.#global), turn: new PhaseTurn(this, phase, elapsed) };
  }

  absoluteDeadline(cutoff: number): number {
    return Date.now() + cutoff - this.time();
  }
}

export class PhaseTurn {
  #first = true;
  readonly #invocation: MaintenanceTurn;
  readonly #phase: MaintenancePhase;
  readonly #entered: number;

  constructor(invocation: MaintenanceTurn, phase: MaintenancePhase, entered: number) {
    this.#invocation = invocation;
    this.#phase = phase;
    this.#entered = entered;
  }

  admit(): void {
    const elapsed = this.#invocation.time();
    if (!this.#first && (elapsed - this.#entered >= sliceMs || !hasHeadroom(this.#phase, elapsed))) {
      throw new MaintenanceDeferred("deadline");
    }
    this.#first = false;
  }

  routingDeadline(): number {
    return this.#invocation.absoluteDeadline(Math.min(this.#entered + headroomMs, cutoffMs));
  }

  archiveDeadline(): number {
    return this.routingDeadline();
  }

  embeddingExchangeMs(): number {
    const remaining = cutoffMs - this.#invocation.time();
    if (remaining <= 0) throw new MaintenanceDeferred("deadline");
    return Math.min(10_000, remaining);
  }
}
