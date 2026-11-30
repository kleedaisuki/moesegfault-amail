using System.Net.Http.Headers;
using System.Numerics;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading.Channels;
using Microsoft.Data.Sqlite;
using static SQLitePCL.raw;

namespace Amail;

internal sealed class Telemetry(
    RuntimeConfig config,
    bool enabled,
    bool machine,
    TextWriter stderr,
    Func<CancellationToken, ValueTask<string>> ownerToken)
{
    private const string CapabilityHeader = "x-amail-telemetry";
    private const string AttemptsCapability = "attempts-v1";
    private const long FreshMs = 300_000;
    private const int AckLimit = 4096;
    private const long MaxSafeInteger = 9_007_199_254_740_991;
    private static readonly Lazy<ChannelWriter<UploadWork>> UploadQueue = new(StartUploader);
    private static readonly string[] EventColumns =
        ["span_id", "command_id", "started_at_ms", "elapsed_ms", "phase", "error_kind"];

    public static bool EnabledFromEnvironment => Environment.GetEnvironmentVariable("AMAIL_TELEMETRY") != "off";

    public void Initialize()
    {
        if (!enabled)
            return;
        try
        {
            using var db = Open();
            db.Transaction(() => TelemetryDelivery.Prune(db));
            if (TelemetryDelivery.Report(db) is not { } summary)
                return;
            if (machine)
                Machine.DiagnosticEvent(stderr, "diagnostic_status", summary);
            else
                Machine.Diagnostic(stderr, $"amail: telemetry diagnostic {summary.ToJsonString()}");
        }
        catch (Exception error) when (IsLocalError(error))
        {
            ReportLoss("initialize", error);
        }
    }

    public void Observe(MailHttpObservation observation)
    {
        if (!enabled)
            return;
        try
        {
            using var db = Open();
            var elapsed = (long)Math.Clamp(observation.DurationMilliseconds, 0, long.MaxValue);
            var bytes = observation.Bytes <= 0 ? 0 : 1L << Math.Min(30, 32 - BitOperations.LeadingZeroCount((uint)observation.Bytes - 1));
            db.Transaction(() =>
            {
                db.Execute("""
                    INSERT INTO events(operation,status,duration_ms,bytes_bucket,trace_id,span_id,correlation_id,
                        started_at_ms,elapsed_ms,phase,error_kind,command_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                    """, observation.Operation, observation.HttpStatus, Math.Min(elapsed, 120_000), bytes,
                    observation.TraceId, observation.SpanId, observation.Correlation,
                    observation.StartedAtMs >= 0 ? observation.StartedAtMs : (long?)null, elapsed,
                    observation.Phase, observation.ErrorKind, OperationJournal.ActiveId?.ToString("D"));
                TelemetryDelivery.Prune(db);
            });
            if (observation.ResponseUrl is not null)
            {
                StoreObservedCapability(db, observation.ResponseUrl, observation.HttpStatus,
                    observation.TelemetryCapabilities, observation.HeadersAtMs);
            }
            if (TelemetryDelivery.Schedule(db) is { } scheduled && !UploadQueue.Value.TryWrite(new(config, ownerToken, scheduled)))
            {
                TelemetryDelivery.AdmissionFailed(db, scheduled);
                throw new IOException("bounded telemetry uploader unavailable");
            }
        }
        catch (Exception error) when (IsLocalError(error))
        {
            ReportLoss("record_or_schedule", error);
        }
    }

    public async Task FlushAsync(Guid? scheduled = null, CancellationToken cancellation = default)
    {
        if (!enabled)
            return;
        using var db = Open();
        if (TelemetryDelivery.Begin(db, scheduled) is not { } attempt)
            return;

        List<StoredEvent> selected;
        try
        {
            selected = db.Transaction(() =>
            {
                TelemetryDelivery.Prune(db);
                return db.Query("""
                    SELECT id,operation,status,duration_ms,bytes_bucket,trace_id,span_id,correlation_id,
                        started_at_ms,elapsed_ms,phase,error_kind
                    FROM events WHERE uploaded=0 ORDER BY id LIMIT 20
                    """, StoredEvent.Read);
            });
        }
        catch (Exception error) when (IsLocalError(error))
        {
            attempt.Finish(db, [], "failed", "journal", "journal_read");
            return;
        }
        var ids = selected.Select(e => e.Id).ToArray();
        attempt.BatchCount(db, ids.Length);
        if (ids.Length == 0)
        {
            attempt.Finish(db, ids, "empty", "complete");
            return;
        }

        attempt.Phase(db, "auth");
        string token;
        try
        {
            token = await ownerToken(cancellation).ConfigureAwait(false);
        }
        catch (Exception error) when (error is not OperationCanceledException || !cancellation.IsCancellationRequested)
        {
            attempt.Finish(db, ids, "failed", "auth", "credential_unavailable");
            return;
        }

        HttpClient http;
        try
        {
            http = MailApi.SharedHttp;
        }
        catch (Exception error) when (IsLocalError(error))
        {
            attempt.Finish(db, ids, "failed", "transport", "request");
            return;
        }
        bool attempts = false;
        try
        {
            attempts = LoadCapability(db);
        }
        catch (Exception error) when (IsLocalError(error))
        {
            ReportLoss("capability_read", error);
        }

        await SendAsync(db, attempt, ids, selected, http, token, attempts, cancellation).ConfigureAwait(false);
    }

    private async Task SendAsync(DiagnosticDatabase db, TelemetryDelivery.Attempt attempt, long[] ids,
        List<StoredEvent> selected, HttpClient http, string token, bool attempts, CancellationToken cancellation)
    {
        var events = new JsonArray();
        foreach (var item in selected)
            events.Add((JsonNode)item.ToWire(attempts));
        var path = attempts ? "/v1/telemetry/attempts" : "/v1/telemetry";
        using var message = new HttpRequestMessage(HttpMethod.Post, HttpAddress.Parse(config.ApiBase + path));
        using var deadline = CancellationTokenSource.CreateLinkedTokenSource(cancellation);
        deadline.CancelAfter(TimeSpan.FromSeconds(5));
        attempt.Phase(db, "transport");

        HttpResponseMessage response;
        try
        {
            message.Headers.Authorization = new AuthenticationHeaderValue("Bearer", token);
            message.Headers.Add("x-amail-api-version", "2");
            message.Content = new StringContent(new JsonObject { ["events"] = events }.ToJsonString(),
                Encoding.UTF8, "application/json");
            response = await http.SendAsync(message, HttpCompletionOption.ResponseHeadersRead, deadline.Token).ConfigureAwait(false);
        }
        catch (Exception error) when (error is ArgumentException or FormatException or InvalidOperationException)
        {
            attempt.Finish(db, ids, "failed", "transport", "request");
            return;
        }
        catch (Exception error) when (error is HttpRequestException or IOException or OperationCanceledException)
        {
            attempt.Finish(db, ids, "unknown", "transport", TransportKind(error));
            return;
        }
        using (response)
        {
            long? observed = TelemetryDelivery.UtcMs();
            int status = (int)response.StatusCode;
            string? correlation = Correlation(response.Headers);
            if (attempts && status == 404)
                UpdateCapability(db, false, observed);
            else if (response.RequestMessage?.RequestUri is { } responseUri)
                StoreObservedCapability(db, responseUri, status, HeaderValues(response.Headers, CapabilityHeader), observed);

            if (!response.IsSuccessStatusCode)
            {
                attempt.Finish(db, ids, "failed", "response_headers", status: status, correlation: correlation);
                return;
            }
            attempt.Phase(db, "response_body", status, correlation);
            var (phase, problem) = await CheckAckAsync(response.Content, ids.Length, deadline.Token).ConfigureAwait(false);
            attempt.Finish(db, ids, problem is null ? "accepted" : "unknown", phase, problem, status, correlation);
        }
    }

    private static async Task<(string Phase, string? Problem)> CheckAckAsync(
        HttpContent body, int count, CancellationToken cancellation)
    {
        if (body.Headers.ContentLength > AckLimit)
            return ("acknowledgement", "ack_oversize");
        byte[] bytes = new byte[AckLimit + 1];
        int size = 0;
        try
        {
            using var input = await body.ReadAsStreamAsync(cancellation).ConfigureAwait(false);
            while (size < bytes.Length)
            {
                int read = await input.ReadAsync(bytes.AsMemory(size), cancellation).ConfigureAwait(false);
                if (read == 0)
                    break;
                size += read;
            }
        }
        catch (OperationCanceledException)
        {
            return ("response_body", "timeout");
        }
        catch (Exception error) when (error is IOException or HttpRequestException)
        {
            return ("response_body", "body");
        }
        if (size > AckLimit)
            return ("acknowledgement", "ack_oversize");
        try
        {
            using var json = JsonDocument.Parse(bytes.AsMemory(0, size));
            if (json.RootElement.ValueKind == JsonValueKind.Object
                && json.RootElement.TryGetProperty("accepted", out var accepted)
                && accepted.ValueKind == JsonValueKind.Number
                && accepted.TryGetUInt64(out ulong number) && number == (ulong)count)
            {
                return ("complete", null);
            }
        }
        catch (JsonException)
        {
            // An undecodable acknowledgement must not mark a selected row uploaded.
        }
        return ("acknowledgement", "ack_invalid");
    }

    private static string TransportKind(Exception error) => error switch
    {
        OperationCanceledException => "timeout",
        HttpRequestException { HttpRequestError: HttpRequestError.ConnectionError or HttpRequestError.NameResolutionError } => "connect",
        HttpRequestException { HttpRequestError: HttpRequestError.InvalidResponse or HttpRequestError.ResponseEnded } => "body",
        HttpIOException => "body",
        _ => "other",
    };

    private sealed record UploadWork(
        RuntimeConfig Config, Func<CancellationToken, ValueTask<string>> TokenSource, Guid Scheduled);

    private static ChannelWriter<UploadWork> StartUploader()
    {
        var channel = Channel.CreateBounded<UploadWork>(new BoundedChannelOptions(1)
        {
            SingleReader = true,
        });
        if (ExecutionContext.IsFlowSuppressed())
            _ = Task.Run(() => RunUploadsAsync(channel.Reader));
        else
            using (ExecutionContext.SuppressFlow())
                _ = Task.Run(() => RunUploadsAsync(channel.Reader));
        return channel.Writer;
    }

    private static async Task RunUploadsAsync(ChannelReader<UploadWork> reader)
    {
        await foreach (var work in reader.ReadAllAsync().ConfigureAwait(false))
        {
            var telemetry = new Telemetry(work.Config, true, false, Console.Error, work.TokenSource);
            try
            {
                await telemetry.FlushAsync(work.Scheduled).ConfigureAwait(false);
            }
            catch (Exception error) when (IsLocalError(error))
            {
                // The scheduled receipt remains unresolved when the result cannot be persisted.
            }
        }
    }

    private string Origin => HttpAddress.Origin(HttpAddress.Parse(config.ApiBase));

    private bool LoadCapability(DiagnosticDatabase db)
    {
        if (TelemetryDelivery.UtcMs() is not { } now)
            return false;
        return db.Query("""
            SELECT supported=1 AND observed_at_ms IS NOT NULL
              AND observed_at_ms<=?4 AND observed_at_ms>=?4-?5 FROM journal_capability
            WHERE id=1 AND api_origin=?1 AND issuer=?2 AND client_id=?3
            """, row => sqlite3_column_int(row, 0) == 1,
            Origin, config.Issuer, config.ClientId, now, FreshMs).SingleOrDefault();
    }

    private void StoreObservedCapability(DiagnosticDatabase db, Uri responseUrl, int status,
        string[]? capabilities, long? observed)
    {
        bool supported = status != 401 && capabilities is [AttemptsCapability]
            && HttpAddress.Origin(responseUrl) == Origin;
        UpdateCapability(db, supported, observed);
    }

    private void UpdateCapability(DiagnosticDatabase db, bool supported, long? observed)
    {
        try
        {
            db.Execute("""
                INSERT INTO journal_capability(id,api_origin,issuer,client_id,supported,observed_at_ms)
                VALUES(1,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET api_origin=excluded.api_origin,
                    issuer=excluded.issuer,client_id=excluded.client_id,supported=excluded.supported,
                    observed_at_ms=excluded.observed_at_ms
                """, Origin, config.Issuer, config.ClientId, supported, observed);
        }
        catch (Exception error) when (IsLocalError(error))
        {
            ReportLoss("capability_update", error);
        }
    }

    private static string[]? HeaderValues(HttpResponseHeaders headers, string name) =>
        headers.TryGetValues(name, out var values) ? values.ToArray() : null;

    private static string? Correlation(HttpResponseHeaders headers)
    {
        var values = HeaderValues(headers, "x-amail-request-id")
            ?? HeaderValues(headers, "x-moesegfault-correlation-id");
        return values is [var value] ? TelemetryDelivery.CanonicalId(value) : null;
    }

    private static bool IsLocalError(Exception error) =>
        error is SqliteException or IOException or UnauthorizedAccessException or InvalidDataException
            or ArgumentException or InvalidOperationException or UriFormatException or OverflowException;

    private void ReportLoss(string stage, Exception error)
    {
        if (machine)
            Machine.DiagnosticEvent(stderr, "diagnostic_unavailable", new JsonObject { ["stage"] = stage });
        else if (error is SqliteException sqlite)
            Machine.Diagnostic(stderr, $"amail: telemetry unavailable stage={stage} sqlite_code={SqliteCode(sqlite.SqliteErrorCode)} extended_code={sqlite.SqliteExtendedErrorCode}");
        else if (error is IOException)
            Machine.Diagnostic(stderr, $"amail: telemetry unavailable stage={stage} io_kind=Other");
        else
            Machine.Diagnostic(stderr, $"amail: telemetry unavailable stage={stage}");
    }

    private static string SqliteCode(int code) => (code & 255) switch
    {
        5 => "DatabaseBusy", 6 => "DatabaseLocked", 7 => "OutOfMemory", 8 => "ReadOnly",
        10 => "SystemIoFailure", 11 => "DatabaseCorrupt", 13 => "DiskFull", 14 => "CannotOpen",
        19 => "ConstraintViolation", 26 => "NotADatabase", _ => "Unknown",
    };

    private DiagnosticDatabase Open()
    {
        var db = new DiagnosticDatabase(config.StateHome);
        try
        {
            db.Script("""
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, operation TEXT NOT NULL, status INTEGER NOT NULL,
                    duration_ms INTEGER NOT NULL, bytes_bucket INTEGER NOT NULL,
                    trace_id TEXT NOT NULL, correlation_id TEXT, uploaded INTEGER NOT NULL DEFAULT 0,
                    span_id TEXT, command_id TEXT, started_at_ms INTEGER, elapsed_ms INTEGER, phase TEXT, error_kind TEXT
                );
                CREATE INDEX IF NOT EXISTS events_pending ON events(uploaded, id);
                CREATE TABLE IF NOT EXISTS journal_state (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS journal_capability (
                    id INTEGER PRIMARY KEY CHECK(id=1), api_origin TEXT NOT NULL, issuer TEXT NOT NULL,
                    client_id TEXT NOT NULL, supported INTEGER NOT NULL, observed_at_ms INTEGER
                );
                """);
            EnsureEventColumns(db);
            TelemetryDelivery.EnsureSchema(db);
            return db;
        }
        catch
        {
            db.Dispose();
            throw;
        }
    }

    private static void EnsureEventColumns(DiagnosticDatabase db)
    {
        static List<string> Names(DiagnosticDatabase database) =>
            database.Query("PRAGMA table_info(events)", row => DiagnosticDatabase.Text(row, 1));
        var present = Names(db);
        if (EventColumns.All(present.Contains))
            return;
        db.Transaction(() =>
        {
            var current = Names(db);
            foreach (string field in EventColumns)
                if (!current.Contains(field))
                    db.Script($"ALTER TABLE events ADD COLUMN {field} {(field is "started_at_ms" or "elapsed_ms" ? "INTEGER" : "TEXT")}");
        });
    }

    private sealed record StoredEvent(long Id, string Operation, int Status, ulong Duration, ulong Bytes,
        string Trace, string? Span, string? CorrelationId, long? Started, long? Elapsed, string? Phase, string? Error)
    {
        public static StoredEvent Read(SQLitePCL.sqlite3_stmt row) => new(
            sqlite3_column_int64(row, 0), DiagnosticDatabase.Text(row, 1), checked((ushort)sqlite3_column_int64(row, 2)),
            checked((ulong)sqlite3_column_int64(row, 3)), checked((ulong)sqlite3_column_int64(row, 4)),
            DiagnosticDatabase.Text(row, 5), DiagnosticDatabase.OptionalText(row, 6), DiagnosticDatabase.OptionalText(row, 7),
            DiagnosticDatabase.OptionalInteger(row, 8), DiagnosticDatabase.OptionalInteger(row, 9),
            DiagnosticDatabase.OptionalText(row, 10), DiagnosticDatabase.OptionalText(row, 11));

        public JsonObject ToWire(bool attempts)
        {
            var wire = new JsonObject
            {
                ["operation"] = Operation, ["status"] = Status, ["duration_ms"] = Duration,
                ["bytes_bucket"] = Bytes, ["trace_id"] = Trace, ["correlation_id"] = CorrelationId,
            };
            if (Span is not null)
                wire["span_id"] = Span;
            if (attempts && HasAttempt())
            {
                if (Started is not null)
                    wire["started_at_ms"] = Started.Value;
                wire["elapsed_ms"] = Elapsed!.Value;
                wire["phase"] = Phase;
                if (Error is not null)
                    wire["error_kind"] = Error;
            }
            return wire;
        }

        private bool HasAttempt()
        {
            if (Started is < 0 or > MaxSafeInteger || Elapsed is not (>= 0 and <= MaxSafeInteger))
                return false;
            bool transportError = Error is "timeout" or "connect" or "body" or "decode" or "request" or "other";
            return Phase switch
            {
                "auth" => Status == 0 && Error == "credential_unavailable",
                "transport" => Status == 0 && transportError,
                "response_body" => Status is >= 100 and <= 599 && transportError,
                "complete" => Status is >= 100 and <= 599 && Error is null,
                _ => false,
            };
        }
    }
}
