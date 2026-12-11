using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Microsoft.Data.Sqlite;
using Org.BouncyCastle.Crypto.Parameters;
using PortableChaCha = Org.BouncyCastle.Crypto.Modes.ChaCha20Poly1305;

namespace Amail;

internal sealed record OwnerTokens(
    [property: JsonPropertyName("access_token"), JsonRequired] string AccessToken,
    [property: JsonPropertyName("refresh_token")] string? RefreshToken,
    [property: JsonPropertyName("id_token")] string? IdToken,
    [property: JsonPropertyName("expires_at"), JsonRequired] ulong ExpiresAt,
    [property: JsonPropertyName("subject"), JsonRequired] string Subject,
    [property: JsonPropertyName("pending_refresh"), JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
        PendingRefresh? PendingRefresh = null);

internal sealed record PendingRefresh(
    [property: JsonPropertyName("token_endpoint")] string TokenEndpoint,
    [property: JsonPropertyName("attempt_id")] string? AttemptId);

internal enum RefreshMarker { Clear = 0, Legacy = 1, Pending = 2 }

[JsonSerializable(typeof(OwnerTokens))]
internal sealed partial class CredentialJson : JsonSerializerContext;

internal sealed class CredentialVault(RuntimeConfig config)
{
    private const string KeyPrefix = "amail:v2:";
    internal string SessionKey => $"{config.Issuer}|{config.ClientId}";
    private byte[] AssociatedData => Encoding.UTF8.GetBytes($"amail-auth-v2\0{config.Issuer}\0{config.ClientId}");
    private string AuthPath => Path.Combine(config.StateHome, "auth.sqlite3");
    private bool UsesFileKey => config.CredentialKeyFile is not null || config.UseSystemCredentials;

    internal IDisposable Lock() => Platform.Lock(Path.Combine(config.StateHome, "refresh.lock"));

    internal void CheckConfiguredKey()
    {
        if (UsesFileKey) _ = WithFileKey(ReadFileSession);
    }

    internal async ValueTask<OwnerTokens?> ReadAsync()
    {
        if (UsesFileKey) return WithFileKey(ReadFileSession);
        string? stored = await CredentialStore.ReadAsync(SessionKey);
        if (stored is null)
            return null;
        byte[]? key = ParseKey(stored);
        if (key is null)
        {
            RequirePlatformCustody();
            return Decode(Encoding.UTF8.GetBytes(stored), "stored OAuth token set is invalid");
        }
        try
        {
            using var db = AuthDb();
            RequirePlatformCustody(db);
            return ReadSession(db, key) ?? throw new IOException("encrypted OAuth session missing; run `amail login`");
        }
        finally { CryptographicOperations.ZeroMemory(key); }
    }

    internal async ValueTask SaveAsync(OwnerTokens tokens, CancellationToken beforeCommit = default)
    {
        if (UsesFileKey)
        {
            WithFileKey(key =>
            {
                SaveFileSession(key, tokens, beforeCommit);
                return true;
            });
            return;
        }
        RequirePlatformCustody();
        string? stored = await CredentialStore.ReadAsync(SessionKey);
        byte[]? existing = stored is null ? null : ParseKey(stored);
        byte[] key = existing ?? RandomNumberGenerator.GetBytes(32);
        try
        {
            using var db = AuthDb();
            WriteSession(db, null, tokens, key, beforeCommit);
            // Readers of a legacy entry still see the old JSON if its replacement fails.
            if (existing is null)
                await CredentialStore.SaveAsync(SessionKey, KeyPrefix + OAuthBase64.Encode(key));
        }
        finally { CryptographicOperations.ZeroMemory(key); }
    }

    internal async ValueTask ClearAsync()
    {
        if (UsesFileKey)
        {
            WithFileKey(DeleteFileSession);
            return;
        }
        RequirePlatformCustody();
        Exception? storeError = null;
        try { await CredentialStore.DeleteAsync(SessionKey); }
        catch (Exception error) { storeError = error; }
        using var db = AuthDb();
        using var cmd = Command(db, "DELETE FROM sessions WHERE session_key=$key");
        cmd.ExecuteNonQuery();
        if (storeError is not null)
            throw new IOException("clearing platform credential", storeError);
    }

    private string KeyFile()
    {
        if (config.CredentialKeyFile is { } path)
            return path;
        var directory = Platform.GetPathEnvironment("CREDENTIALS_DIRECTORY");
        if (directory is null || !Path.IsPathFullyQualified(directory))
            throw KeyUnavailable("file credential backend requires [credentials] key_file or an absolute CREDENTIALS_DIRECTORY");
        return Path.Combine(directory, "amail-vault-key");
    }

    private T WithFileKey<T>(Func<byte[], T> action)
    {
        string path = KeyFile();
        byte[] key = new byte[32];
        try
        {
            try
            {
                using var input = UnixPath.OpenRead(path);
                input.ReadExactly(key);
                if (input.ReadByte() != -1) throw new IOException("expected exactly 32 raw bytes");
            }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException)
            {
                throw KeyUnavailable("reading the OAuth vault key file; configure a readable 32-byte raw key");
            }
            return action(key);
        }
        finally { CryptographicOperations.ZeroMemory(key); }
    }

    private OwnerTokens? ReadFileSession(byte[] key)
    {
        if (!UnixPath.FileExists(AuthPath))
            return null;
        using var db = AuthDb();
        return ReadFileSession(db, key);
    }

    private OwnerTokens? ReadFileSession(SqliteConnection db, byte[] key)
    {
        try { return ReadSession(db, key); }
        catch (IOException error) when (error.InnerException is CryptographicException
            or Org.BouncyCastle.Crypto.InvalidCipherTextException)
        {
            throw new CommandFailure("credential_key_mismatch", "inspect_local",
                "configured file key could not open the saved OAuth session; restore the provisioned key or use a separate AMAIL_HOME");
        }
    }

    private OwnerTokens? ReadSession(SqliteConnection db, byte[] key)
    {
        using var cmd = Command(db, "SELECT nonce,ciphertext FROM sessions WHERE session_key=$key");
        using var row = cmd.ExecuteReader();
        return row.Read() ? Open(key, (byte[])row.GetValue(0), (byte[])row.GetValue(1)) : null;
    }

    private void SaveFileSession(byte[] key, OwnerTokens tokens, CancellationToken beforeCommit)
    {
        using var db = AuthDb();
        _ = ReadFileSession(db, key);
        using var tx = db.BeginTransaction();
        using var create = db.CreateCommand();
        create.Transaction = tx;
        create.CommandText = "CREATE TABLE IF NOT EXISTS file_key_sessions (session_key TEXT PRIMARY KEY)";
        create.ExecuteNonQuery();
        using var mark = Command(db, "INSERT OR IGNORE INTO file_key_sessions(session_key) VALUES($key)");
        mark.Transaction = tx;
        mark.ExecuteNonQuery();
        WriteSession(db, tx, tokens, key, beforeCommit);
        tx.Commit();
    }

    private void WriteSession(SqliteConnection db, SqliteTransaction? tx, OwnerTokens tokens, byte[] key,
        CancellationToken beforeCommit)
    {
        byte[] nonce = RandomNumberGenerator.GetBytes(12);
        byte[] ciphertext = Seal(key, nonce, tokens);
        using var cmd = Command(db, """
            INSERT INTO sessions(session_key,nonce,ciphertext) VALUES($key,$nonce,$ciphertext)
            ON CONFLICT(session_key) DO UPDATE SET nonce=excluded.nonce,ciphertext=excluded.ciphertext
            """);
        cmd.Transaction = tx;
        cmd.Parameters.AddWithValue("$nonce", nonce);
        cmd.Parameters.AddWithValue("$ciphertext", ciphertext);
        beforeCommit.ThrowIfCancellationRequested();
        cmd.ExecuteNonQuery();
    }

    private bool DeleteFileSession(byte[] key)
    {
        if (!UnixPath.FileExists(AuthPath))
            return false;
        using var db = AuthDb();
        if (ReadFileSession(db, key) is null)
            return false;
        using var tx = db.BeginTransaction();
        using var delete = Command(db, "DELETE FROM sessions WHERE session_key=$key");
        delete.Transaction = tx;
        delete.ExecuteNonQuery();
        if (HasFileCustodyTable(db, tx))
        {
            using var unmark = Command(db, "DELETE FROM file_key_sessions WHERE session_key=$key");
            unmark.Transaction = tx;
            unmark.ExecuteNonQuery();
        }
        tx.Commit();
        return true;
    }

    private void RequirePlatformCustody()
    {
        if (!UnixPath.FileExists(AuthPath))
            return;
        using var db = AuthDb();
        RequirePlatformCustody(db);
    }

    private void RequirePlatformCustody(SqliteConnection db)
    {
        if (!HasFileCustodyTable(db, null))
            return;
        using var mark = Command(db, "SELECT 1 FROM file_key_sessions WHERE session_key=$key");
        if (mark.ExecuteScalar() is not null)
            throw KeyUnavailable("this OAuth session uses the file credential backend; restore [credentials] before opening it");
    }

    private static CommandFailure KeyUnavailable(string message) =>
        new("credential_key_unavailable", "inspect_local", message);

    private static bool HasFileCustodyTable(SqliteConnection db, SqliteTransaction? tx)
    {
        using var query = db.CreateCommand();
        query.Transaction = tx;
        query.CommandText = "SELECT 1 FROM sqlite_schema WHERE name='file_key_sessions' AND type='table'";
        return query.ExecuteScalar() is not null;
    }

    internal SqliteConnection RefreshDb()
    {
        var db = OpenDb("telemetry.sqlite3");
        try
        {
            using var create = db.CreateCommand();
            create.CommandText = """
                CREATE TABLE IF NOT EXISTS refresh_state
                    (session_key TEXT PRIMARY KEY, in_progress INTEGER NOT NULL)
                """;
            create.ExecuteNonQuery();
            return db;
        }
        catch { db.Dispose(); throw; }
    }

    internal RefreshMarker ReadRefreshMarker(SqliteConnection db)
    {
        using var select = Command(db, "SELECT in_progress FROM refresh_state WHERE session_key=$key");
        return select.ExecuteScalar() switch
        {
            null or 0L => RefreshMarker.Clear,
            2L => RefreshMarker.Pending,
            _ => RefreshMarker.Legacy,
        };
    }

    internal void WriteRefreshMarker(SqliteConnection db, RefreshMarker marker)
    {
        using var cmd = Command(db, """
            INSERT INTO refresh_state(session_key,in_progress) VALUES($key,$value)
            ON CONFLICT(session_key) DO UPDATE SET in_progress=excluded.in_progress
            """);
        cmd.Parameters.AddWithValue("$value", (int)marker);
        cmd.ExecuteNonQuery();
    }

    private SqliteConnection AuthDb()
    {
        var db = OpenDb("auth.sqlite3");
        try
        {
            using var cmd = db.CreateCommand();
            cmd.CommandText = """
                CREATE TABLE IF NOT EXISTS sessions
                    (session_key TEXT PRIMARY KEY, nonce BLOB NOT NULL, ciphertext BLOB NOT NULL)
                """;
            cmd.ExecuteNonQuery();
            return db;
        }
        catch { db.Dispose(); throw; }
    }

    private SqliteConnection OpenDb(string file)
    {
        string path = Path.Combine(config.StateHome, file);
        var db = new SqliteConnection(new SqliteConnectionStringBuilder
        {
            DataSource = SqlitePath.Filename(path), DefaultTimeout = 30, Pooling = false,
        }.ToString());
        try
        {
            db.Open();
            Platform.ProtectFile(path);
            return db;
        }
        catch { db.Dispose(); throw; }
    }

    private SqliteCommand Command(SqliteConnection db, string sql)
    {
        var cmd = db.CreateCommand();
        cmd.CommandText = sql;
        cmd.Parameters.AddWithValue("$key", SessionKey);
        return cmd;
    }

    private static byte[]? ParseKey(string value)
    {
        if (!value.StartsWith(KeyPrefix, StringComparison.Ordinal))
            return null;
        byte[] key;
        try { key = OAuthBase64.Decode(value[KeyPrefix.Length..]); }
        catch (FormatException error) { throw new IOException("local OAuth key is invalid", error); }
        if (key.Length == 32)
            return key;
        CryptographicOperations.ZeroMemory(key);
        throw new IOException("local OAuth key length is invalid");
    }

    private static OwnerTokens Decode(byte[] plaintext, string error)
    {
        try
        {
            var tokens = JsonSerializer.Deserialize(plaintext, CredentialJson.Default.OwnerTokens);
            return tokens is { AccessToken: not null, Subject: not null } ? tokens : throw new IOException(error);
        }
        catch (JsonException ex) { throw new IOException(error, ex); }
        finally { CryptographicOperations.ZeroMemory(plaintext); }
    }

    private byte[] Seal(byte[] key, byte[] nonce, OwnerTokens tokens)
    {
        byte[] plaintext = JsonSerializer.SerializeToUtf8Bytes(tokens, CredentialJson.Default.OwnerTokens);
        try
        {
            if (!ChaCha20Poly1305.IsSupported)
                return PortableCipher(true, key, nonce, plaintext, AssociatedData);
            var ciphertext = new byte[checked(plaintext.Length + 16)];
            using var cipher = new ChaCha20Poly1305(key);
            cipher.Encrypt(nonce, plaintext, ciphertext.AsSpan(0, plaintext.Length),
                ciphertext.AsSpan(plaintext.Length), AssociatedData);
            return ciphertext;
        }
        finally { CryptographicOperations.ZeroMemory(plaintext); }
    }

    private OwnerTokens Open(byte[] key, byte[] nonce, byte[] ciphertext)
    {
        if (nonce.Length != 12)
            throw new IOException("local OAuth session nonce is invalid");
        if (ciphertext.Length < 16)
            throw new IOException("local OAuth session authentication failed");
        byte[] plaintext = new byte[ciphertext.Length - 16];
        try
        {
            if (!ChaCha20Poly1305.IsSupported)
                return Decode(PortableCipher(false, key, nonce, ciphertext, AssociatedData), "local OAuth session is invalid");
            using var cipher = new ChaCha20Poly1305(key);
            cipher.Decrypt(nonce, ciphertext.AsSpan(0, plaintext.Length), ciphertext.AsSpan(plaintext.Length),
                plaintext, AssociatedData);
            return Decode(plaintext, "local OAuth session is invalid");
        }
        catch (Exception error) when (error is CryptographicException or Org.BouncyCastle.Crypto.InvalidCipherTextException)
        {
            throw new IOException("local OAuth session authentication failed", error);
        }
        finally { CryptographicOperations.ZeroMemory(plaintext); }
    }

    private static byte[] PortableCipher(bool encrypt, byte[] key, byte[] nonce, byte[] input, byte[] aad)
    {
        var cipher = new PortableChaCha();
        cipher.Init(encrypt, new AeadParameters(new KeyParameter(key), 128, nonce, aad));
        var output = new byte[cipher.GetOutputSize(input.Length)];
        try
        {
            int written = cipher.ProcessBytes(input, 0, input.Length, output, 0);
            if (written + cipher.DoFinal(output, written) != output.Length)
                throw new CryptographicException("invalid OAuth cipher output length");
            return output;
        }
        catch { CryptographicOperations.ZeroMemory(output); throw; }
    }
}

internal static class OAuthBase64
{
    internal static string Encode(ReadOnlySpan<byte> input) =>
        Convert.ToBase64String(input).TrimEnd('=').Replace('+', '-').Replace('/', '_');

    internal static byte[] Decode(string value)
    {
        if (value.Any(c => !(char.IsAsciiLetterOrDigit(c) || c is '-' or '_')) || value.Length % 4 == 1)
            throw new FormatException("invalid base64url encoding");
        string base64 = value.Replace('-', '+').Replace('_', '/');
        byte[] result = Convert.FromBase64String(base64.PadRight((value.Length + 3) & ~3, '='));
        if (Encode(result) == value)
            return result;
        CryptographicOperations.ZeroMemory(result);
        throw new FormatException("non-canonical base64url encoding");
    }
}
