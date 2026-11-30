using Microsoft.Data.Sqlite;

namespace Amail;

internal static class LocalJournalDatabase
{
    public static SqliteConnection Open(string path, int seconds = 30)
    {
        if (!OperatingSystem.IsWindows() && !UnixPath.Exists(path))
        {
            using var file = UnixPath.OpenLockFile(path);
        }
        var connection = new SqliteConnection(new SqliteConnectionStringBuilder
        {
            DataSource = SqlitePath.Filename(path),
            DefaultTimeout = seconds,
            Pooling = false,
        }.ToString());
        try
        {
            connection.Open();
            Platform.ProtectFile(path);
            return connection;
        }
        catch
        {
            connection.Dispose();
            throw;
        }
    }

    public static SqliteCommand Command(
        this SqliteConnection connection, string sql, params (string Name, object? Value)[] parameters)
    {
        var command = connection.CreateCommand();
        command.CommandText = sql;
        foreach (var (name, value) in parameters)
            command.Parameters.AddWithValue(name, value ?? DBNull.Value);
        return command;
    }

    public static int Execute(
        this SqliteConnection connection, string sql, params (string Name, object? Value)[] parameters)
    {
        using var command = connection.Command(sql, parameters);
        return command.ExecuteNonQuery();
    }

    public static object? Value(
        this SqliteConnection connection, string sql, params (string Name, object? Value)[] parameters)
    {
        using var command = connection.Command(sql, parameters);
        return command.ExecuteScalar();
    }
}
