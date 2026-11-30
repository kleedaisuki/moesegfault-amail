using System.Diagnostics;
using System.Text.Json.Nodes;
using static SQLitePCL.raw;

namespace Amail;

internal static class TelemetryDelivery
{
    public static void EnsureSchema(DiagnosticDatabase db) => db.Script("""
        CREATE TABLE IF NOT EXISTS journal_health (
            id INTEGER PRIMARY KEY CHECK(id=1), pending_evicted INTEGER NOT NULL DEFAULT 0,
            history_pruned INTEGER NOT NULL DEFAULT 0, upload_failed INTEGER NOT NULL DEFAULT 0,
            upload_unknown INTEGER NOT NULL DEFAULT 0, last_pruned_at_ms INTEGER,
            reported_evicted INTEGER NOT NULL DEFAULT 0, reported_failed INTEGER NOT NULL DEFAULT 0,
            reported_unknown INTEGER NOT NULL DEFAULT 0, reported_receipt TEXT
        );
        INSERT OR IGNORE INTO journal_health(id) VALUES(1);
        CREATE TABLE IF NOT EXISTS journal_upload (
            id INTEGER PRIMARY KEY CHECK(id=1), attempt_id TEXT NOT NULL,
            scheduled_at_ms INTEGER, started_at_ms INTEGER, finished_at_ms INTEGER,
            elapsed_ms INTEGER, outcome TEXT NOT NULL, phase TEXT NOT NULL,
            error_kind TEXT, http_status INTEGER, correlation_id TEXT, batch_count INTEGER NOT NULL,
            os_error_code INTEGER
        );
        """);

    public static void Prune(DiagnosticDatabase db)
    {
        int evicted = db.Execute("""
            DELETE FROM events WHERE uploaded=0 AND id NOT IN (
                SELECT id FROM events WHERE uploaded=0 ORDER BY id DESC LIMIT 1000)
            """);
        int history = db.Execute("""
            DELETE FROM events WHERE uploaded=1 AND id NOT IN (
                SELECT id FROM events WHERE uploaded=1 ORDER BY id DESC LIMIT 200)
            """);
        if (evicted != 0 || history != 0)
        {
            db.Execute("""
                UPDATE journal_health SET
                    pending_evicted=pending_evicted+MIN(?,9223372036854775807-pending_evicted),
                    history_pruned=history_pruned+MIN(?,9223372036854775807-history_pruned),
                    last_pruned_at_ms=? WHERE id=1
                """, evicted, history, UtcMs());
        }
    }

    public static Guid? Schedule(DiagnosticDatabase db)
    {
        long now = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
        return db.Transaction<Guid?>(() =>
        {
            if (db.Execute("""
                INSERT INTO journal_state(key,value) VALUES('last_flush',?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE value < excluded.value-30
                """, now) == 0)
            {
                return null;
            }
            Guid attempt = Guid.NewGuid();
            db.Execute("""
                INSERT INTO journal_upload(id,attempt_id,scheduled_at_ms,outcome,phase,batch_count)
                VALUES(1,?,?,'scheduled','spawn',0) ON CONFLICT(id) DO UPDATE SET
                  attempt_id=excluded.attempt_id,scheduled_at_ms=excluded.scheduled_at_ms,
                  started_at_ms=NULL,finished_at_ms=NULL,elapsed_ms=NULL,outcome='scheduled',phase='spawn',
                  error_kind=NULL,http_status=NULL,correlation_id=NULL,batch_count=0,os_error_code=NULL
                """, attempt.ToString("D"), UtcMs());
            return attempt;
        });
    }

    public static void AdmissionFailed(DiagnosticDatabase db, Guid id) => db.Transaction(() =>
    {
        db.Execute("""
            UPDATE journal_health SET upload_failed=upload_failed+
                MIN(1,9223372036854775807-upload_failed) WHERE id=1
            """);
        db.Execute("""
            UPDATE journal_upload SET finished_at_ms=?,outcome='failed',error_kind='spawn_io',os_error_code=NULL
            WHERE id=1 AND attempt_id=? AND outcome='scheduled'
            """, UtcMs(), id.ToString("D"));
    });

    public static Attempt? Begin(DiagnosticDatabase db, Guid? scheduled)
    {
        long clock = Stopwatch.GetTimestamp();
        var attempt = new Attempt((scheduled ?? Guid.NewGuid()).ToString("D"), clock);
        var changed = db.Transaction(() => scheduled.HasValue
            ? db.Execute("""
                UPDATE journal_upload SET started_at_ms=?,outcome='running',phase='journal',batch_count=0
                WHERE id=1 AND attempt_id=? AND outcome='scheduled'
                """, UtcMs(), attempt.Id)
            : db.Execute("""
                INSERT INTO journal_upload(id,attempt_id,started_at_ms,outcome,phase,batch_count)
                VALUES(1,?,?,'running','journal',0) ON CONFLICT(id) DO UPDATE SET
                    attempt_id=excluded.attempt_id,scheduled_at_ms=NULL,started_at_ms=excluded.started_at_ms,
                    finished_at_ms=NULL,elapsed_ms=NULL,outcome='running',phase='journal',error_kind=NULL,
                    http_status=NULL,correlation_id=NULL,batch_count=0,os_error_code=NULL
                """, attempt.Id, UtcMs()));
        return changed != 0 ? attempt : null;
    }

    internal sealed record Attempt(string Id, long Clock)
    {
        public void Phase(DiagnosticDatabase db, string phase, int? status = null, string? correlation = null) =>
            db.Execute("""
                UPDATE journal_upload SET phase=?,http_status=?,correlation_id=?
                WHERE id=1 AND attempt_id=? AND outcome='running'
                """, phase, status, correlation, Id);

        public void BatchCount(DiagnosticDatabase db, int count) =>
            db.Execute("UPDATE journal_upload SET batch_count=? WHERE id=1 AND attempt_id=?", count, Id);

        public void Finish(DiagnosticDatabase db, IReadOnlyList<long> ids, string outcome, string phase,
            string? kind = null, int? status = null, string? correlation = null)
        {
            var elapsed = (long)Stopwatch.GetElapsedTime(Clock).TotalMilliseconds;
            var finished = UtcMs();
            db.Transaction(() =>
            {
                if (outcome == "accepted")
                    foreach (long id in ids)
                        db.Execute("UPDATE events SET uploaded=1 WHERE id=?", id);
                db.Execute("""
                    UPDATE journal_health SET
                        upload_failed=upload_failed+MIN(?,9223372036854775807-upload_failed),
                        upload_unknown=upload_unknown+MIN(?,9223372036854775807-upload_unknown) WHERE id=1
                    """, outcome == "failed", outcome == "unknown");
                db.Execute("""
                    UPDATE journal_upload SET finished_at_ms=?,elapsed_ms=?,outcome=?,
                        phase=?,error_kind=?,http_status=?,correlation_id=? WHERE id=1 AND attempt_id=?
                    """, finished, elapsed, outcome, phase, kind, status, correlation, Id);
                Prune(db);
            });
        }
    }

    public static JsonObject? Report(DiagnosticDatabase db) => db.Transaction(() =>
    {
        var receipt = db.Query("""
            SELECT attempt_id,scheduled_at_ms,started_at_ms,finished_at_ms,
                elapsed_ms,outcome,phase,error_kind,http_status,correlation_id,batch_count,os_error_code
            FROM journal_upload WHERE id=1
            """, row => new JsonObject
            {
                ["attempt_id"] = CanonicalId(DiagnosticDatabase.Text(row, 0)) ?? "invalid_id",
                ["scheduled_at_ms"] = DiagnosticDatabase.OptionalInteger(row, 1),
                ["started_at_ms"] = DiagnosticDatabase.OptionalInteger(row, 2),
                ["finished_at_ms"] = DiagnosticDatabase.OptionalInteger(row, 3),
                ["elapsed_ms"] = DiagnosticDatabase.OptionalInteger(row, 4),
                ["outcome"] = Outcome(DiagnosticDatabase.Text(row, 5)),
                ["phase"] = Phase(DiagnosticDatabase.Text(row, 6)),
                ["error_kind"] = DiagnosticDatabase.OptionalText(row, 7) is { } error ? ErrorKind(error) : null,
                ["http_status"] = DiagnosticDatabase.OptionalInteger(row, 8),
                ["correlation_id"] = CanonicalId(DiagnosticDatabase.OptionalText(row, 9)),
                ["batch_count"] = sqlite3_column_int64(row, 10),
                ["os_error_code"] = DiagnosticDatabase.OptionalInteger(row, 11),
            }).SingleOrDefault();
        var health = db.Query("""
            SELECT pending_evicted,history_pruned,upload_failed,upload_unknown,reported_evicted,
                reported_failed,reported_unknown,reported_receipt FROM journal_health WHERE id=1
            """, row => new Health(sqlite3_column_int64(row, 0), sqlite3_column_int64(row, 1),
            sqlite3_column_int64(row, 2), sqlite3_column_int64(row, 3), sqlite3_column_int64(row, 4),
            sqlite3_column_int64(row, 5), sqlite3_column_int64(row, 6), DiagnosticDatabase.OptionalText(row, 7))).Single();

        var key = ReceiptKey(receipt);
        var unreported = receipt is not null && (string?)receipt["outcome"] is not ("accepted" or "empty")
            && key != health.Receipt;
        var loss = health.Evicted != health.ReportedEvicted || health.Failed != health.ReportedFailed
            || health.Unknown != health.ReportedUnknown;
        if (!unreported && !loss)
            return null;
        long pending = db.Query("SELECT COUNT(*) FROM events WHERE uploaded=0", row => sqlite3_column_int64(row, 0)).Single();
        db.Execute("""
            UPDATE journal_health SET reported_evicted=?,reported_failed=?,reported_unknown=?,reported_receipt=? WHERE id=1
            """, health.Evicted, health.Failed, health.Unknown, key);
        return new JsonObject
        {
            ["upload"] = receipt, ["pending_events"] = pending, ["pending_evicted"] = health.Evicted,
            ["history_pruned"] = health.HistoryPruned, ["upload_failed"] = health.Failed,
            ["upload_unknown"] = health.Unknown,
        };
    });

    private readonly record struct Health(long Evicted, long HistoryPruned, long Failed, long Unknown,
        long ReportedEvicted, long ReportedFailed, long ReportedUnknown, string? Receipt);

    private static string? ReceiptKey(JsonObject? receipt)
    {
        if (receipt is null)
            return null;
        var status = receipt["http_status"] is JsonValue code ? $"Some({code})" : "None";
        return $"{receipt["attempt_id"]}:{receipt["outcome"]}:{receipt["phase"]}:{status}";
    }

    private static string Outcome(string value) => value switch
    {
        "scheduled" or "running" or "accepted" or "failed" or "empty" or "unknown" => value,
        _ => throw new InvalidDataException("invalid telemetry upload outcome"),
    };

    private static string Phase(string value) => value switch
    {
        "spawn" or "journal" or "auth" or "transport" or "response_headers" or
            "response_body" or "acknowledgement" or "complete" => value,
        _ => "unknown",
    };

    private static string ErrorKind(string value) => value switch
    {
        "credential_unavailable" or "timeout" or "connect" or "body" or "decode" or "request" or "ack_invalid" or
            "ack_oversize" or "journal_read" or "spawn_io" or "spawn_executable" => value,
        _ => "other",
    };

    public static string? CanonicalId(string? text) => Guid.TryParseExact(text, "D", out var id)
        && id.ToString("D") == text ? text : null;

    public static long? UtcMs()
    {
        long value = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        return value >= 0 ? value : null;
    }
}
