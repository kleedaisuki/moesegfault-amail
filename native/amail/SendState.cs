using System.Text.Json.Nodes;
using Microsoft.Data.Sqlite;

namespace Amail;

internal sealed class SendState(string home, string? accountScope = null, string? profileId = null, string? profileName = null)
{
    public string SendKey(string hash, string randomKey)
    {
        using var db = Open();
        db.Execute("INSERT OR IGNORE INTO send_attempts(payload_hash,attempt_key) VALUES($hash,$key)",
            ("$hash", hash), ("$key", randomKey));
        return (string)db.Value("SELECT attempt_key FROM send_attempts WHERE payload_hash=$hash",
            ("$hash", hash))!;
    }

    public void RecordAccepted(string hash, string key, JsonNode? response)
    {
        var receipt = new JsonObject
        {
            ["schema"] = "amail.send-receipt.v1",
            ["idempotency_key"] = key,
            ["id"] = response is JsonObject result ? result["id"]?.DeepClone() : null,
            ["state"] = "accepted",
            ["source"] = "local",
            ["interpretation"] = "past_api_acceptance_not_current_delivery",
        };

        using var db = Open();
        using var tx = db.BeginTransaction(deferred: true);
        db.Execute("""
            INSERT INTO send_receipts(attempt_key,receipt,accepted_at) VALUES($key,$receipt,unixepoch())
            ON CONFLICT(attempt_key) DO UPDATE SET receipt=excluded.receipt,accepted_at=excluded.accepted_at
            """, ("$key", key), ("$receipt", receipt.ToJsonString()));
        db.Execute("""
            DELETE FROM send_receipts WHERE attempt_key NOT IN
                (SELECT attempt_key FROM send_receipts ORDER BY accepted_at DESC,attempt_key DESC LIMIT 100)
            """);
        // An explicit send's success must not evict a different in-flight default intent.
        db.Execute("DELETE FROM send_attempts WHERE payload_hash=$hash AND attempt_key=$key",
            ("$hash", hash), ("$key", key));
        tx.Commit();
    }

    public JsonNode? Receipt(string key)
    {
        if (!MailJson.TryUuid(key, out _))
            throw Machine.InvalidInput("idempotency key must be a UUID");
        using var db = Open();
        var encoded = db.Value("SELECT receipt FROM send_receipts WHERE attempt_key=$key", ("$key", key));
        return encoded is string json
            ? JsonNode.Parse(json)
            : throw new InvalidOperationException("local accepted receipt not found; query send-status without --local");
    }

    public JsonObject Receipts(uint limit)
    {
        if (limit is < 1 or > 100)
            throw Machine.InvalidInput("limit must be 1..100");

        using var db = Open();
        using var command = db.Command("""
            SELECT receipt,accepted_at FROM send_receipts ORDER BY accepted_at DESC,attempt_key DESC LIMIT $limit
            """, ("$limit", (long)limit));
        using var rows = command.ExecuteReader();
        var values = new JsonArray();
        while (rows.Read())
        {
            var receipt = JsonNode.Parse(rows.GetString(0))!.AsObject();
            receipt["accepted_at"] = rows.GetInt64(1);
            values.Add((JsonNode)receipt);
        }
        return new JsonObject { ["receipts"] = values, ["retained_max"] = 100 };
    }

    public void BindAccount()
    {
        if (accountScope is null)
            return;
        using var legacy = OpenLegacy();
        OwnsLegacy(legacy, accountScope);
    }

    private SqliteConnection Open()
    {
        var db = OpenScoped();
        try
        {
            db.Execute("""
                CREATE TABLE IF NOT EXISTS send_attempts (
                    payload_hash TEXT PRIMARY KEY, attempt_key TEXT NOT NULL, accepted INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS send_receipts (
                    attempt_key TEXT PRIMARY KEY, receipt TEXT NOT NULL, accepted_at INTEGER NOT NULL
                );
                """);
            return db;
        }
        catch
        {
            db.Dispose();
            throw;
        }
    }

    private SqliteConnection OpenScoped()
    {
        if (accountScope is not null && (accountScope.Length != 64 || !accountScope.All(IsLowerHex)))
            throw new InvalidOperationException("invalid account scope");
        var accountHome = accountScope is null ? null : Path.Combine(home, "accounts", accountScope);

        var legacy = OpenLegacy();
        try
        {
            var ownsLegacy = accountScope is null || OwnsLegacy(legacy, accountScope);
            if (profileId is not null && profileName is not null && profileName != "user")
            {
                if (!MailJson.TryUuid(profileId, out var generation))
                    throw new InvalidOperationException("invalid local profile generation");
                legacy.Dispose();
                return OpenIsolated(Path.Combine(accountHome ?? home, "profiles", generation.ToString("D")));
            }
            if (ownsLegacy)
                return legacy;
            legacy.Dispose();
            return OpenIsolated(accountHome!);
        }
        catch
        {
            legacy.Dispose();
            throw;
        }
    }

    private SqliteConnection OpenLegacy() => LocalJournalDatabase.Open(Path.Combine(home, "telemetry.sqlite3"));

    private static SqliteConnection OpenIsolated(string directory)
    {
        Directory.CreateDirectory(directory);
        if (!OperatingSystem.IsWindows())
            File.SetUnixFileMode(directory, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
        var db = LocalJournalDatabase.Open(Path.Combine(directory, "sends.sqlite3"));
        try
        {
            db.Execute("PRAGMA journal_mode=WAL");
            return db;
        }
        catch
        {
            db.Dispose();
            throw;
        }
    }

    private static bool OwnsLegacy(SqliteConnection legacy, string account)
    {
        legacy.Execute("""
            CREATE TABLE IF NOT EXISTS send_state_owner (
                id INTEGER PRIMARY KEY CHECK(id=1), account_scope TEXT NOT NULL
            )
            """);
        legacy.Execute("INSERT OR IGNORE INTO send_state_owner(id,account_scope) VALUES(1,$account)",
            ("$account", account));
        return (string)legacy.Value("SELECT account_scope FROM send_state_owner WHERE id=1")! == account;
    }

    private static bool IsLowerHex(char c) => c is >= '0' and <= '9' or >= 'a' and <= 'f';

}
