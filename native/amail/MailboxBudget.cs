using System.Globalization;
using System.Text.Json.Nodes;
using Microsoft.Data.Sqlite;

namespace Amail;

internal static class MailboxBudget
{
    internal static void Reserve(
        string home, string? account, string mailbox, string key, string hash, string[] recipients,
        long? accountLimit, long? mailboxLimit, bool bypass, DateTimeOffset? at = null)
    {
        if (account is null)
            throw new CommandFailure("credential_unavailable", "login", "not logged in; run amail login");

        // Mail debits distinct case-insensitive addresses from the final To/Cc/Bcc envelope.
        int deliveries = recipients.Distinct(StringComparer.OrdinalIgnoreCase).Count();
        string address = mailbox.ToLowerInvariant();
        using var db = LocalJournalDatabase.Open(Path.Combine(home, "mailbox-budget.sqlite3"));
        CreateSchema(db);
        using var tx = db.BeginTransaction(deferred: false);
        if (AlreadyAdmitted(db, tx, account, address, key, hash))
        {
            tx.Commit();
            return;
        }

        // Choose the UTC date after taking the lock so a waiter cannot admit work on a stale day.
        var utc = (at ?? DateTimeOffset.UtcNow).UtcDateTime;
        var day = DateOnly.FromDateTime(utc);
        string date = day.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture);
        if (!bypass && (accountLimit is not null || mailboxLimit is not null))
            CheckLimits(db, tx, account, address, day, date, deliveries, accountLimit, mailboxLimit);

        using var insert = db.Command("""
            INSERT INTO send_budget_admissions(account_scope,attempt_key,payload_hash,mailbox,utc_day,deliveries)
            VALUES($account,$key,$hash,$mailbox,$day,$deliveries)
            """, ("$account", account), ("$key", key), ("$hash", hash), ("$mailbox", address),
            ("$day", date), ("$deliveries", deliveries));
        insert.Transaction = tx;
        insert.ExecuteNonQuery();
        tx.Commit();
    }

    private static void CreateSchema(SqliteConnection db) => db.Execute("""
        CREATE TABLE IF NOT EXISTS send_budget_admissions (
            account_scope TEXT NOT NULL,
            attempt_key TEXT NOT NULL,
            payload_hash TEXT NOT NULL,
            mailbox TEXT NOT NULL,
            utc_day TEXT NOT NULL,
            deliveries INTEGER NOT NULL CHECK (deliveries > 0),
            PRIMARY KEY (account_scope, attempt_key)
        ) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS send_budget_by_day
            ON send_budget_admissions(account_scope, utc_day, mailbox, deliveries);
        """);

    private static bool AlreadyAdmitted(
        SqliteConnection db, SqliteTransaction tx, string account, string mailbox, string key, string hash)
    {
        // Keep the wire spelling of the idempotency key, as Mail does.
        using var prior = db.Command("""
            SELECT payload_hash,mailbox FROM send_budget_admissions
            WHERE account_scope=$account AND attempt_key=$key
            """, ("$account", account), ("$key", key));
        prior.Transaction = tx;
        using var row = prior.ExecuteReader();
        if (!row.Read()) return false;
        if (row.GetString(0) != hash || row.GetString(1) != mailbox)
            throw new CommandFailure("idempotency_payload_mismatch", "fix_input",
                "the local send budget has already recorded a different draft for this idempotency key",
                new JsonObject { ["idempotency_key"] = key });
        return true;
    }

    private static void CheckLimits(
        SqliteConnection db, SqliteTransaction tx, string account, string mailbox, DateOnly day, string date,
        int deliveries, long? accountLimit, long? mailboxLimit)
    {
        using var usage = db.Command("""
            SELECT COALESCE(SUM(deliveries),0),
                   COALESCE(SUM(CASE WHEN mailbox=$mailbox THEN deliveries ELSE 0 END),0)
            FROM send_budget_admissions
            WHERE account_scope=$account AND utc_day=$day
            """, ("$account", account), ("$day", date), ("$mailbox", mailbox));
        usage.Transaction = tx;
        using var row = usage.ExecuteReader();
        if (!row.Read()) throw new IOException("local send budget usage is unavailable");

        long accountUsed = row.GetInt64(0), mailboxUsed = row.GetInt64(1);
        if (accountLimit is long accountCap && deliveries > accountCap - accountUsed)
            throw Exhausted("account", mailbox, date, day, accountUsed, accountCap, deliveries);
        if (mailboxLimit is long mailboxCap && deliveries > mailboxCap - mailboxUsed)
            throw Exhausted("mailbox", mailbox, date, day, mailboxUsed, mailboxCap, deliveries);
    }

    private static CommandFailure Exhausted(
        string scope, string mailbox, string date, DateOnly day, long used, long limit, int requested)
    {
        var reset = day.AddDays(1).ToDateTime(TimeOnly.MinValue, DateTimeKind.Utc);
        return new("mailbox_policy_daily_limit", "check_config",
            $"local {scope} delivery limit for {date} UTC: used {used} of {limit}; draft needs {requested}",
            new JsonObject
            {
                ["scope"] = scope,
                ["mailbox"] = mailbox,
                ["utc_day"] = date,
                ["resets_at"] = reset.ToString("O", CultureInfo.InvariantCulture),
                ["limit"] = limit,
                ["used"] = used,
                ["requested"] = requested,
            });
    }
}
