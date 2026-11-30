using System.Text;
using System.Text.Json.Nodes;
using Microsoft.Data.Sqlite;

namespace Amail;

internal sealed record ActiveProfile(string Id, string Name)
{
    internal JsonObject ToJson() => new() { ["id"] = Id, ["name"] = Name };
}

internal sealed record Profile(string Id, string Name, bool Durable, bool Owned, bool Active, long LastUsedAt)
{
    internal JsonObject ToJson() => new()
    {
        ["id"] = Id, ["name"] = Name, ["durable"] = Durable, ["owned"] = Owned,
        ["active"] = Active, ["last_used_at"] = LastUsedAt
    };

    internal ActiveProfile Identity => new(Id, Name);
}

// Do not serialize or log local capabilities.
internal sealed class CloudProfileSession(string profileId, string token, long expiresAt)
{
    internal string ProfileId { get; } = profileId;
    internal string Token { get; } = token;
    internal long ExpiresAt { get; } = expiresAt;
}

internal sealed class CloudMailboxLease(string address, string token, string generation, string mode)
{
    internal string Address { get; } = address;
    internal string Token { get; } = token;
    internal string Generation { get; } = generation;
    internal string Mode { get; } = mode;
}

internal sealed class ProfileStore : IDisposable
{
    internal const long IdleSeconds = 30 * 60;
    private readonly SqliteConnection db;
    private readonly string realm;

    internal ProfileStore(string home, string apiBase, string issuer, string clientId, string? accountScope)
    {
        realm = ProfileIdentity.Tuple(apiBase, issuer, clientId, accountScope);
        var path = Path.Combine(home, "profiles.sqlite3");
        db = new(new SqliteConnectionStringBuilder
        {
            DataSource = SqlitePath.Filename(path), Pooling = false, DefaultTimeout = 5
        }.ToString());
        try
        {
            db.Open();
            Platform.ProtectFile(path);
            Execute(null, "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA foreign_keys=ON;");
            Execute(null, Schema);
            Execute(null, """
                INSERT OR IGNORE INTO local_profiles(realm,id,name,durable,terminal,last_used_at)
                VALUES ($1,$2,'user',1,NULL,$3)
                """, realm, NewId(), Now());
        }
        catch
        {
            db.Dispose();
            throw;
        }
    }

    internal static long Now() => DateTimeOffset.UtcNow.ToUnixTimeSeconds();
    private static string NewId() => Guid.NewGuid().ToString("D");

    internal void SetCloudSession(string localProfileId, string profileId, string token, long expiresAt)
    {
        if (profileId.Length == 0 || token.Length == 0 || expiresAt <= 0)
            throw new InvalidOperationException("invalid cloud session");

        using var tx = db.BeginTransaction(deferred: false);
        if (!Exists(tx, "SELECT EXISTS(SELECT 1 FROM local_profiles WHERE realm=$1 AND id=$2)", realm, localProfileId))
            throw new InvalidOperationException("profile_not_found");
        Execute(tx, """
            DELETE FROM cloud_mailbox_leases WHERE realm=$1 AND local_profile_id=$2
            AND EXISTS(SELECT 1 FROM local_profile_cloud_sessions s
                WHERE s.realm=$1 AND s.local_profile_id=$2
                  AND (s.cloud_profile_id<>$3 OR s.session_token<>$4))
            """, realm, localProfileId, profileId, token);
        Execute(tx, """
            INSERT INTO local_profile_cloud_sessions
                (realm,local_profile_id,cloud_profile_id,session_token,expires_at)
            VALUES ($1,$2,$3,$4,$5)
            ON CONFLICT(realm,local_profile_id) DO UPDATE SET
                cloud_profile_id=excluded.cloud_profile_id,session_token=excluded.session_token,
                expires_at=excluded.expires_at
            """, realm, localProfileId, profileId, token, expiresAt);
        tx.Commit();
    }

    internal CloudProfileSession? CloudSession(string localProfileId) =>
        One(null, """
            SELECT cloud_profile_id,session_token,expires_at FROM local_profile_cloud_sessions
            WHERE realm=$1 AND local_profile_id=$2
            """, r => new CloudProfileSession(r.GetString(0), r.GetString(1), r.GetInt64(2)), realm, localProfileId);

    internal bool TerminalInitialized(string terminal)
    {
        ValidateTerminal(terminal);
        return Exists(null, """
            SELECT EXISTS(SELECT 1 FROM local_profile_terminal_state WHERE realm=$1 AND terminal=$2)
            """, realm, terminal);
    }

    private void MarkTerminalInitialized(SqliteTransaction tx, string terminal) => Execute(tx, """
        INSERT OR IGNORE INTO local_profile_terminal_state(realm,terminal) VALUES ($1,$2)
        """, realm, terminal);

    internal void SetLease(string localProfileId, string address, string token, string generation, string mode)
    {
        // A permanent mailbox has an empty generation; neither generation form is interpreted here.
        if (address.Length is 0 or > 254 || !address.All(char.IsAscii)
            || token.Length == 0 || mode is not ("read" or "write"))
            throw new InvalidOperationException("invalid mailbox lease");

        Execute(null, """
            INSERT INTO cloud_mailbox_leases
                (realm,local_profile_id,address,lease_token,generation,mode) VALUES ($1,$2,$3,$4,$5,$6)
            ON CONFLICT(realm,local_profile_id,address) DO UPDATE SET
                lease_token=excluded.lease_token,generation=excluded.generation,mode=excluded.mode
            WHERE cloud_mailbox_leases.lease_token<>excluded.lease_token
               OR cloud_mailbox_leases.generation<>excluded.generation
               OR cloud_mailbox_leases.mode<>excluded.mode
            """, realm, localProfileId, address, token, generation, mode);
    }

    internal CloudMailboxLease? Lease(string localProfileId, string address) =>
        One(null, """
            SELECT address,lease_token,generation,mode FROM cloud_mailbox_leases
            WHERE realm=$1 AND local_profile_id=$2 AND address=$3
            """, r => new CloudMailboxLease(r.GetString(0), r.GetString(1), r.GetString(2), r.GetString(3)),
            realm, localProfileId, address);

    internal void RemoveLease(string localProfileId, string address) => Execute(null, """
        DELETE FROM cloud_mailbox_leases WHERE realm=$1 AND local_profile_id=$2 AND address=$3
        """, realm, localProfileId, address);

    internal ActiveProfile? Active(string terminal, long? timestamp = null) =>
        ReadActive(terminal, timestamp ?? Now(), renew: true);

    internal ActiveProfile? PeekActive(string terminal, long? timestamp = null) =>
        ReadActive(terminal, timestamp ?? Now(), renew: false);

    private ActiveProfile? ReadActive(string terminal, long time, bool renew)
    {
        ValidateTerminal(terminal);
        using var tx = db.BeginTransaction(deferred: false);
        Expire(tx, realm, time);
        var profile = Current(tx, terminal);
        if (renew && profile is not null) Touch(tx, profile.Id, time);
        tx.Commit();
        return profile;
    }

    internal ActiveProfile Activate(string terminal, string name, long? timestamp = null)
    {
        ValidateTerminal(terminal);
        ValidateName(name);
        var time = timestamp ?? Now();
        using var tx = db.BeginTransaction(deferred: false);
        Expire(tx, realm, time);
        var reservation = GetReservation(tx, name)
            ?? throw new InvalidOperationException("profile_not_found: create the profile first");
        if (reservation.Terminal is not null && reservation.Terminal != terminal)
            throw new InvalidOperationException("profile_busy: another terminal owns this profile");
        if (Current(tx, terminal) is { } active && active.Id != reservation.Id)
            throw new InvalidOperationException("profile_active: deactivate the current profile before activating another");

        Execute(tx, """
            UPDATE local_profiles SET terminal=$3,last_used_at=$4 WHERE realm=$1 AND id=$2
            """, realm, reservation.Id, terminal, time);
        Execute(tx, """
            INSERT OR IGNORE INTO local_profile_sessions(realm,terminal,profile_id) VALUES ($1,$2,$3)
            """, realm, terminal, reservation.Id);
        MarkTerminalInitialized(tx, terminal);
        tx.Commit();
        return new ActiveProfile(reservation.Id, name);
    }

    internal void ImportCloudProfile(string name, bool durable)
    {
        ValidateName(name);
        Execute(null, """
            INSERT OR IGNORE INTO local_profiles(realm,id,name,durable,terminal,last_used_at)
            VALUES ($1,$2,$3,$4,NULL,$5)
            """, realm, NewId(), name, durable, Now());
    }

    internal Profile Create(string terminal, string name, long? timestamp = null)
    {
        ValidateTerminal(terminal);
        ValidateName(name);
        if (name == "user") throw new InvalidOperationException("profile_exists: user is the built-in profile");

        var time = timestamp ?? Now();
        using var tx = db.BeginTransaction(deferred: false);
        Expire(tx, realm, time);
        var creator = Current(tx, terminal)
            ?? throw new InvalidOperationException("profile_inactive: activate a profile first");
        if (Exists(tx, "SELECT EXISTS(SELECT 1 FROM local_profiles WHERE realm=$1 AND name=$2)", realm, name))
            throw new InvalidOperationException("profile_exists: choose another name");

        var id = NewId();
        var durable = creator.Name == "user";
        Execute(tx, """
            INSERT INTO local_profiles(realm,id,name,durable,terminal,last_used_at)
            VALUES ($1,$2,$3,$4,NULL,$5)
            """, realm, id, name, durable, time);
        Touch(tx, creator.Id, time);
        tx.Commit();
        return new Profile(id, name, durable, false, false, time);
    }

    internal ActiveProfile? Deactivate(string terminal, long? timestamp = null)
    {
        ValidateTerminal(terminal);
        var time = timestamp ?? Now();
        using var tx = db.BeginTransaction(deferred: false);
        Expire(tx, realm, time);
        var profile = Current(tx, terminal);
        Execute(tx, "DELETE FROM local_profile_sessions WHERE realm=$1 AND terminal=$2", realm, terminal);
        MarkTerminalInitialized(tx, terminal);
        if (profile is not null) Touch(tx, profile.Id, time);
        tx.Commit();
        return profile;
    }

    internal ActiveProfile Release(string terminal, string name, long? timestamp = null)
    {
        ValidateTerminal(terminal);
        ValidateName(name);
        var time = timestamp ?? Now();
        using var tx = db.BeginTransaction(deferred: false);
        Expire(tx, realm, time);
        var reservation = GetReservation(tx, name) ?? throw new InvalidOperationException("profile_not_found");
        if (reservation.Terminal != terminal)
            throw new InvalidOperationException("profile_not_owned: only the reserving terminal can release this profile");

        Release(tx, realm, reservation.Id, time);
        tx.Commit();
        return new ActiveProfile(reservation.Id, name);
    }

    internal List<Profile> List(string terminal, long? timestamp = null)
    {
        ValidateTerminal(terminal);
        var time = timestamp ?? Now();
        using var tx = db.BeginTransaction(deferred: false);
        Expire(tx, realm, time);
        var profiles = Many(tx, """
            SELECT p.id,p.name,p.durable,p.terminal=$2,
                EXISTS(SELECT 1 FROM local_profile_sessions s
                       WHERE s.realm=p.realm AND s.profile_id=p.id AND s.terminal=$2),p.last_used_at
            FROM local_profiles p WHERE p.realm=$1 ORDER BY p.name
            """, r => new Profile(r.GetString(0), r.GetString(1), r.GetBoolean(2), !r.IsDBNull(3) && r.GetBoolean(3),
                r.GetBoolean(4), r.GetInt64(5)), realm, terminal);
        if (Current(tx, terminal) is { } profile) Touch(tx, profile.Id, time);
        tx.Commit();
        return profiles;
    }

    internal List<ActiveProfile> SweepAll(long? timestamp = null)
    {
        var time = timestamp ?? Now();
        using var tx = db.BeginTransaction(deferred: false);
        var realms = Many(tx, """
            SELECT DISTINCT realm FROM local_profiles
            WHERE last_used_at<=$1 AND (terminal IS NOT NULL OR durable=0)
            """, r => r.GetString(0), ExpiryCutoff(time));
        var released = new List<ActiveProfile>();
        foreach (var expiredRealm in realms) released.AddRange(Expire(tx, expiredRealm, time));
        tx.Commit();
        return released;
    }

    private static long ExpiryCutoff(long now) => Math.Max(now, long.MinValue + IdleSeconds) - IdleSeconds;

    private List<ActiveProfile> Expire(SqliteTransaction tx, string scopedRealm, long time)
    {
        var expired = Many(tx, """
            SELECT id,name FROM local_profiles WHERE realm=$1 AND last_used_at<=$2
            AND (terminal IS NOT NULL OR durable=0)
            """, ReadIdentity, scopedRealm, ExpiryCutoff(time));
        foreach (var profile in expired) Release(tx, scopedRealm, profile.Id, time);
        return expired;
    }

    private void Release(SqliteTransaction tx, string scopedRealm, string id, long time)
    {
        Execute(tx, "DELETE FROM local_profile_cloud_sessions WHERE realm=$1 AND local_profile_id=$2", scopedRealm, id);
        Execute(tx, "DELETE FROM local_profile_sessions WHERE realm=$1 AND profile_id=$2", scopedRealm, id);
        Execute(tx, "DELETE FROM local_profiles WHERE realm=$1 AND id=$2 AND durable=0", scopedRealm, id);
        Execute(tx, "UPDATE local_profiles SET terminal=NULL,last_used_at=$3 WHERE realm=$1 AND id=$2",
            scopedRealm, id, time);
    }

    private sealed record Reservation(string Id, string? Terminal);

    private Reservation? GetReservation(SqliteTransaction tx, string name) =>
        One(tx, "SELECT id,terminal FROM local_profiles WHERE realm=$1 AND name=$2",
            r => new Reservation(r.GetString(0), r.IsDBNull(1) ? null : r.GetString(1)), realm, name);

    private ActiveProfile? Current(SqliteTransaction tx, string terminal) => One(tx, """
        SELECT p.id,p.name FROM local_profile_sessions s JOIN local_profiles p
        ON p.realm=s.realm AND p.id=s.profile_id
        WHERE s.realm=$1 AND s.terminal=$2 AND p.terminal=$2
        """, ReadIdentity, realm, terminal);

    private static ActiveProfile ReadIdentity(SqliteDataReader row) => new(row.GetString(0), row.GetString(1));

    private void Touch(SqliteTransaction tx, string id, long time) =>
        Execute(tx, "UPDATE local_profiles SET last_used_at=max(last_used_at,$3) WHERE realm=$1 AND id=$2",
            realm, id, time);

    private static void ValidateTerminal(string terminal)
    {
        if (terminal.Length == 0 || Encoding.UTF8.GetByteCount(terminal) > 512 || terminal.Any(char.IsControl))
            throw new InvalidOperationException("invalid terminal identity");
    }

    private static void ValidateName(string name)
    {
        if (name.Length is 0 or > 64 || !name.All(c => char.IsAsciiLetterLower(c) || char.IsAsciiDigit(c) || c is '-' or '_'))
            throw new InvalidOperationException("invalid profile name: use 1-64 lowercase ASCII letters, digits, '-' or '_'");
    }

    private SqliteCommand Command(SqliteTransaction? tx, string query, object[] args)
    {
        var command = db.CreateCommand();
        command.Transaction = tx;
        command.CommandText = query;
        for (var i = 0; i < args.Length; i++) command.Parameters.AddWithValue($"${i + 1}", args[i]);
        return command;
    }

    private void Execute(SqliteTransaction? tx, string query, params object[] args)
    {
        using var command = Command(tx, query, args);
        command.ExecuteNonQuery();
    }

    private bool Exists(SqliteTransaction? tx, string query, params object[] args)
    {
        using var command = Command(tx, query, args);
        return (long)command.ExecuteScalar()! != 0;
    }

    private T? One<T>(SqliteTransaction? tx, string query, Func<SqliteDataReader, T> map, params object[] args)
        where T : class
    {
        using var command = Command(tx, query, args);
        using var rows = command.ExecuteReader();
        return rows.Read() ? map(rows) : null;
    }

    private List<T> Many<T>(SqliteTransaction? tx, string query, Func<SqliteDataReader, T> map, params object[] args)
    {
        using var command = Command(tx, query, args);
        using var rows = command.ExecuteReader();
        var result = new List<T>();
        while (rows.Read()) result.Add(map(rows));
        return result;
    }

    public void Dispose() => db.Dispose();

    private const string Schema = """
        CREATE TABLE IF NOT EXISTS local_profiles (
            realm TEXT NOT NULL,
            id TEXT NOT NULL,
            name TEXT NOT NULL,
            durable INTEGER NOT NULL CHECK(durable IN (0,1)),
            terminal TEXT,
            last_used_at INTEGER NOT NULL,
            PRIMARY KEY(realm,id), UNIQUE(realm,name)
        );
        CREATE TABLE IF NOT EXISTS local_profile_sessions (
            realm TEXT NOT NULL,
            terminal TEXT NOT NULL,
            profile_id TEXT NOT NULL,
            PRIMARY KEY(realm,terminal), UNIQUE(realm,profile_id),
            FOREIGN KEY(realm,profile_id) REFERENCES local_profiles(realm,id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS local_profiles_expiry ON local_profiles(realm,last_used_at);
        CREATE TABLE IF NOT EXISTS local_profile_cloud_sessions (
            realm TEXT NOT NULL,
            local_profile_id TEXT NOT NULL,
            cloud_profile_id TEXT NOT NULL,
            session_token TEXT NOT NULL,
            expires_at INTEGER NOT NULL,
            PRIMARY KEY(realm,local_profile_id),
            FOREIGN KEY(realm,local_profile_id) REFERENCES local_profiles(realm,id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS cloud_mailbox_leases (
            realm TEXT NOT NULL,
            local_profile_id TEXT NOT NULL,
            address TEXT NOT NULL,
            generation TEXT NOT NULL,
            mode TEXT NOT NULL CHECK(mode IN ('read','write')),
            lease_token TEXT NOT NULL,
            PRIMARY KEY(realm,local_profile_id,address),
            FOREIGN KEY(realm,local_profile_id)
                REFERENCES local_profile_cloud_sessions(realm,local_profile_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS local_profile_terminal_state (
            realm TEXT NOT NULL,
            terminal TEXT NOT NULL,
            PRIMARY KEY(realm,terminal)
        );
        """;
}

// Serialized tuples are both persisted SQLite keys and the input to the account hash.
// Match serde_json's escaping rather than relying on this runtime's JSON escaping policy.
internal static class ProfileIdentity
{
    internal static string Tuple(params string?[] values)
    {
        var builder = new StringBuilder();
        builder.Append('[');
        for (var i = 0; i < values.Length; i++)
        {
            if (i != 0) builder.Append(',');
            if (values[i] is { } value) AppendString(builder, value);
            else builder.Append("null");
        }
        return builder.Append(']').ToString();
    }

    private static void AppendString(StringBuilder builder, string value)
    {
        builder.Append('"');
        foreach (char c in value)
        {
            var escaped = c switch
            {
                '"' => "\\\"", '\\' => "\\\\", '\b' => "\\b", '\t' => "\\t",
                '\n' => "\\n", '\f' => "\\f", '\r' => "\\r", _ => null
            };
            if (escaped is not null) builder.Append(escaped);
            else if (c < ' ') builder.Append("\\u").Append(((int)c).ToString("x4"));
            else builder.Append(c);
        }
        builder.Append('"');
    }
}
