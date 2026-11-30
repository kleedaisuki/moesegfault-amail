using System.Diagnostics;
using System.Net.Http;

namespace Amail;

internal enum CommandKind
{
    Config, BillingStatus, BillingSubscribe, BillingManage, BillingSession, Pack, Unpack,
    AuthLogin, AuthStatus, AuthLogout, AddressList, AddressAdd, AddressDelete, Sync, Search,
    Get, Read, Mark, Delete, Send,
}

internal enum JournalPhase
{
    Command, AccessToken, Discovery, TokenExchange, TokenRefresh, Jwks, Revocation,
}

internal sealed class OperationJournal(string home, bool enabled, TextWriter stderr)
{
    private const int Limit = 200;
    private static readonly AsyncLocal<Scope?> Current = new();

    public async Task<T> RunAsync<T>(CommandKind? command, Func<Guid?, Task<T>> work)
    {
        var parent = Current.Value;
        Scope? scope = enabled && command is { } kind ? new Scope(kind, Guid.NewGuid()) : null;
        Current.Value = scope;
        var span = Start(JournalPhase.Command);
        bool ok = false;
        try
        {
            var value = await work(scope?.Id).ConfigureAwait(false);
            ok = true;
            return value;
        }
        finally
        {
            Current.Value = parent;
            span.Finish(ok);
            if (scope is not null)
                Persist(scope);
        }
    }

    public static Guid? ActiveId => Current.Value?.Id;

    public static Span Start(JournalPhase phase) => new(Current.Value, phase);

    public static string DependencyCode(Exception error) => error switch
    {
        OperationCanceledException => "timeout",
        HttpIOException => "body",
        System.Text.Json.JsonException => "decode",
        HttpRequestException { StatusCode: not null } => "http_status",
        HttpRequestException { HttpRequestError: HttpRequestError.ConnectionError or HttpRequestError.NameResolutionError } => "connect",
        HttpRequestException { HttpRequestError: HttpRequestError.InvalidResponse or HttpRequestError.ResponseEnded } => "body",
        InvalidOperationException or ArgumentException => "request",
        _ => "transport",
    };

    private void Persist(Scope scope)
    {
        var (records, dropped) = scope.Complete();
        if (records.Length == 0)
            return;
        try
        {
            using var db = new DiagnosticDatabase(home);
            db.Script("""
                CREATE TABLE IF NOT EXISTS command_spans (
                    id INTEGER PRIMARY KEY, command_id TEXT NOT NULL, command TEXT NOT NULL, phase TEXT NOT NULL,
                    started_at_ms INTEGER NOT NULL, ended_at_ms INTEGER NOT NULL,
                    elapsed_ms INTEGER NOT NULL CHECK(elapsed_ms >= 0),
                    outcome TEXT NOT NULL CHECK(outcome IN ('success','failure')),
                    http_status INTEGER, dependency_code TEXT
                );
                CREATE TABLE IF NOT EXISTS command_journal_state (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), discarded_count INTEGER NOT NULL
                );
                INSERT OR IGNORE INTO command_journal_state VALUES(1,0);
                """);
            db.Transaction(() =>
            {
                foreach (var record in records)
                {
                    db.Execute("""
                        INSERT INTO command_spans(command_id,command,phase,started_at_ms,ended_at_ms,
                            elapsed_ms,outcome,http_status,dependency_code) VALUES(?,?,?,?,?,?,?,?,?)
                        """, scope.Id.ToString("D"), CommandLabel(scope.Kind), PhaseLabel(record.Phase),
                        record.Started, record.Ended, record.Elapsed, record.Success ? "success" : "failure",
                        record.Status, record.DependencyCode);
                }
                var pruned = db.Execute("""
                    DELETE FROM command_spans WHERE id NOT IN
                        (SELECT id FROM command_spans ORDER BY id DESC LIMIT 200)
                    """);
                var total = dropped > long.MaxValue - pruned ? long.MaxValue : dropped + pruned;
                db.Execute("""
                    UPDATE command_journal_state SET discarded_count =
                        CASE WHEN discarded_count > ? THEN 9223372036854775807 ELSE discarded_count + ? END
                        WHERE singleton=1
                    """, long.MaxValue - total, total);
            });
        }
        catch (Exception error) when (error is Microsoft.Data.Sqlite.SqliteException or IOException or UnauthorizedAccessException)
        {
            Machine.Diagnostic(stderr, "amail: local diagnostic records lost");
        }
    }

    private static string CommandLabel(CommandKind kind) => kind switch
    {
        CommandKind.Config => "config",
        CommandKind.BillingStatus => "billing_status",
        CommandKind.BillingSubscribe => "billing_subscribe",
        CommandKind.BillingManage => "billing_manage",
        CommandKind.BillingSession => "billing_session",
        CommandKind.Pack => "pack",
        CommandKind.Unpack => "unpack",
        CommandKind.AuthLogin => "auth_login",
        CommandKind.AuthStatus => "auth_status",
        CommandKind.AuthLogout => "auth_logout",
        CommandKind.AddressList => "address_list",
        CommandKind.AddressAdd => "address_add",
        CommandKind.AddressDelete => "address_delete",
        CommandKind.Sync => "sync",
        CommandKind.Search => "search",
        CommandKind.Get => "get",
        CommandKind.Read => "read",
        CommandKind.Mark => "mark",
        CommandKind.Delete => "delete",
        CommandKind.Send => "send",
        _ => throw new ArgumentOutOfRangeException(nameof(kind)),
    };

    private static string PhaseLabel(JournalPhase phase) => phase switch
    {
        JournalPhase.Command => "command",
        JournalPhase.AccessToken => "access_token",
        JournalPhase.Discovery => "discovery",
        JournalPhase.TokenExchange => "token_exchange",
        JournalPhase.TokenRefresh => "token_refresh",
        JournalPhase.Jwks => "jwks",
        JournalPhase.Revocation => "revocation",
        _ => throw new ArgumentOutOfRangeException(nameof(phase)),
    };

    internal readonly record struct Record(
        JournalPhase Phase, long Started, long Ended, long Elapsed, bool Success, int? Status, string? DependencyCode);

    internal sealed class Scope(CommandKind kind, Guid id)
    {
        private readonly Queue<Record> pending = new();
        private long dropped;
        private bool closed;
        public Guid Id { get; } = id;
        public CommandKind Kind { get; } = kind;

        public void Add(Record value)
        {
            lock (pending)
            {
                if (closed)
                    return;
                if (pending.Count == Limit)
                {
                    pending.Dequeue();
                    if (dropped < long.MaxValue)
                        dropped++;
                }
                pending.Enqueue(value);
            }
        }

        public (Record[] Records, long Dropped) Complete()
        {
            lock (pending)
            {
                closed = true;
                return (pending.ToArray(), dropped);
            }
        }
    }

    internal sealed class Span(Scope? scope, JournalPhase phase)
    {
        private readonly long startedUtc = scope is null ? 0 : DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        private readonly long started = scope is null ? 0 : Stopwatch.GetTimestamp();
        private Scope? active = scope;

        public void Finish(bool success, int? status = null, string? dependencyCode = null)
        {
            var owner = Interlocked.Exchange(ref active, null);
            if (owner is null)
                return;
            owner.Add(new(phase, startedUtc, DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(),
                (long)Stopwatch.GetElapsedTime(started).TotalMilliseconds, success, status, dependencyCode));
        }
    }
}
