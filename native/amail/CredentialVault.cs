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
    [property: JsonPropertyName("subject"), JsonRequired] string Subject);

[JsonSerializable(typeof(OwnerTokens))]
internal sealed partial class CredentialJson : JsonSerializerContext;

internal sealed class CredentialVault(RuntimeConfig config)
{
    private const string KeyPrefix = "amail:v2:";
    internal string SessionKey => $"{config.Issuer}|{config.ClientId}";
    private byte[] AssociatedData => Encoding.UTF8.GetBytes($"amail-auth-v2\0{config.Issuer}\0{config.ClientId}");

    internal IDisposable Lock() => Platform.Lock(Path.Combine(config.StateHome, "refresh.lock"));

    internal async ValueTask<OwnerTokens?> ReadAsync()
    {
        string? stored = await CredentialStore.ReadAsync(SessionKey);
        if (stored is null)
            return null;
        byte[]? key = ParseKey(stored);
        if (key is null)
            return Decode(Encoding.UTF8.GetBytes(stored), "stored OAuth token set is invalid");
        try
        {
            using var db = AuthDb();
            using var cmd = Command(db, "SELECT nonce,ciphertext FROM sessions WHERE session_key=$key");
            using var row = cmd.ExecuteReader();
            if (!row.Read())
                throw new IOException("encrypted OAuth session missing; run `amail login`");
            byte[] nonce = (byte[])row.GetValue(0);
            byte[] ciphertext = (byte[])row.GetValue(1);
            return Open(key, nonce, ciphertext);
        }
        finally { CryptographicOperations.ZeroMemory(key); }
    }

    internal async ValueTask SaveAsync(OwnerTokens tokens, CancellationToken beforeCommit = default)
    {
        string? stored = await CredentialStore.ReadAsync(SessionKey);
        byte[]? existing = stored is null ? null : ParseKey(stored);
        byte[] key = existing ?? RandomNumberGenerator.GetBytes(32);
        try
        {
            byte[] nonce = RandomNumberGenerator.GetBytes(12);
            byte[] ciphertext = Seal(key, nonce, tokens);
            using var db = AuthDb();
            using var cmd = Command(db, """
                INSERT INTO sessions(session_key,nonce,ciphertext) VALUES($key,$nonce,$ciphertext)
                ON CONFLICT(session_key) DO UPDATE SET nonce=excluded.nonce,ciphertext=excluded.ciphertext
                """);
            cmd.Parameters.AddWithValue("$nonce", nonce);
            cmd.Parameters.AddWithValue("$ciphertext", ciphertext);
            beforeCommit.ThrowIfCancellationRequested();
            cmd.ExecuteNonQuery();
            // Readers of a legacy entry still see the old JSON if its replacement fails.
            if (existing is null)
                await CredentialStore.SaveAsync(SessionKey, KeyPrefix + OAuthBase64.Encode(key));
        }
        finally { CryptographicOperations.ZeroMemory(key); }
    }

    internal async ValueTask ClearAsync()
    {
        Exception? storeError = null;
        try { await CredentialStore.DeleteAsync(SessionKey); }
        catch (Exception error) { storeError = error; }
        using var db = AuthDb();
        using var cmd = Command(db, "DELETE FROM sessions WHERE session_key=$key");
        cmd.ExecuteNonQuery();
        if (storeError is not null)
            throw new IOException("clearing platform credential", storeError);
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

    internal bool ReadRefreshMarker(SqliteConnection db)
    {
        using var insert = Command(db, "INSERT OR IGNORE INTO refresh_state(session_key,in_progress) VALUES($key,0)");
        insert.ExecuteNonQuery();
        using var select = Command(db, "SELECT in_progress FROM refresh_state WHERE session_key=$key");
        return (long)select.ExecuteScalar()! != 0;
    }

    internal void WriteRefreshMarker(SqliteConnection db, bool inProgress)
    {
        using var cmd = Command(db, """
            INSERT INTO refresh_state(session_key,in_progress) VALUES($key,$value)
            ON CONFLICT(session_key) DO UPDATE SET in_progress=excluded.in_progress
            """);
        cmd.Parameters.AddWithValue("$value", inProgress ? 1 : 0);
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
