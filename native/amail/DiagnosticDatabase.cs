using Microsoft.Data.Sqlite;
using SQLitePCL;
using static SQLitePCL.raw;

namespace Amail;

internal sealed class DiagnosticDatabase : IDisposable
{
    private readonly SqliteConnection connection;
    private sqlite3 Db => connection.Handle!;

    public DiagnosticDatabase(string home)
    {
        connection = LocalJournalDatabase.Open(Path.Combine(home, "telemetry.sqlite3"));
        try
        {
            // Microsoft.Data.Sqlite retries in whole-second command timeouts.
            // Diagnostic I/O shares the send journal's file, not its wait budget.
            Check(sqlite3_busy_timeout(Db, 250));
        }
        catch
        {
            connection.Dispose();
            throw;
        }
    }

    public void Dispose() => connection.Dispose();

    public void Script(string sql) => Check(sqlite3_exec(Db, sql));

    public int Execute(string sql, params object?[] parameters)
    {
        using var statement = Prepare(sql, parameters);
        Check(sqlite3_step(statement));
        return sqlite3_changes(Db);
    }

    public List<T> Query<T>(string sql, Func<sqlite3_stmt, T> read, params object?[] parameters)
    {
        using var statement = Prepare(sql, parameters);
        var result = new List<T>();
        int status;
        while ((status = sqlite3_step(statement)) == SQLITE_ROW)
            result.Add(read(statement));
        Check(status);
        return result;
    }

    public T Transaction<T>(Func<T> work)
    {
        Script("BEGIN IMMEDIATE");
        try
        {
            var result = work();
            Script("COMMIT");
            return result;
        }
        catch
        {
            if (sqlite3_get_autocommit(Db) == 0)
                _ = sqlite3_exec(Db, "ROLLBACK");
            throw;
        }
    }

    public void Transaction(Action work) => Transaction(() => { work(); return 0; });

    public static string Text(sqlite3_stmt statement, int column) =>
        sqlite3_column_text(statement, column).utf8_to_string()!;

    public static string? OptionalText(sqlite3_stmt statement, int column) =>
        sqlite3_column_type(statement, column) == SQLITE_NULL ? null : Text(statement, column);

    public static long? OptionalInteger(sqlite3_stmt statement, int column) =>
        sqlite3_column_type(statement, column) == SQLITE_NULL ? null : sqlite3_column_int64(statement, column);

    private void Check(int status) => SqliteException.ThrowExceptionForRC(status, Db);

    private sqlite3_stmt Prepare(string sql, object?[] parameters)
    {
        Check(sqlite3_prepare_v2(Db, sql, out var statement));
        try
        {
            for (var i = 0; i < parameters.Length; i++)
            {
                int position = i + 1;
                Check(parameters[i] switch
                {
                    null => sqlite3_bind_null(statement, position),
                    string text => sqlite3_bind_text(statement, position, text),
                    bool flag => sqlite3_bind_int(statement, position, flag ? 1 : 0),
                    int number => sqlite3_bind_int(statement, position, number),
                    long number => sqlite3_bind_int64(statement, position, number),
                    _ => throw new ArgumentException("Unsupported diagnostic journal parameter"),
                });
            }
            return statement;
        }
        catch
        {
            statement.Dispose();
            throw;
        }
    }
}
