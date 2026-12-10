using System.Text.Json.Serialization;
using Microsoft.Data.Sqlite;
using Tomlyn;
using Tomlyn.Model;
using Tomlyn.Serialization;

namespace Amail;

internal sealed record DaemonConfig(
    [property: JsonPropertyName("max_concurrency")] int MaxConcurrency = 4,
    [property: JsonPropertyName("start_timeout_seconds")] int StartTimeoutSeconds = 15);

internal sealed record RuntimeConfig(
    [property: JsonPropertyName("api_base")] string ApiBase,
    [property: JsonPropertyName("issuer")] string Issuer,
    [property: JsonPropertyName("client_id")] string ClientId,
    [property: JsonPropertyName("redirect_uri")] string RedirectUri,
    [property: JsonPropertyName("home")] string Home,
    [property: JsonPropertyName("yolo")] bool Yolo,
    [property: JsonPropertyName("daemon")] DaemonConfig Daemon)
{
    // Keep the configured spelling on the v1 wire and in config output.
    [JsonIgnore]
    internal string StateHome { get; init; } = Home;

    [JsonIgnore]
    internal MailboxPolicy Policy { get; init; } = MailboxPolicy.Permissive;

    [JsonIgnore]
    internal bool LegacyProfiles { get; init; }

    [JsonIgnore]
    internal string? CredentialKeyFile { get; init; }

    [JsonIgnore]
    internal bool UseSystemCredentials { get; init; }


    private static (string Home, string? UserHome) ResolveHome()
    {
        string? explicitHome = Platform.GetPathEnvironment("AMAIL_HOME");
        string? userHome = explicitHome is null ? UserHome() : null;
        string home = explicitHome ?? Path.Combine(userHome!, ".amail");
        if (!Path.IsPathFullyQualified(home))
            home = Path.Combine(Platform.WorkingDirectory(), home);
        return (home, userHome);
    }

    internal static string ConfigPath()
    {
        var (home, _) = ResolveHome();
        return Path.Combine(UnixPath.ResolveExistingDirectory(home) ?? home, "config.toml");
    }

    internal static RuntimeConfig Load(bool machine = false, bool inspect = false)
    {
        var (home, homeDirectory) = ResolveHome();
        string stateHome = inspect ? UnixPath.ResolveExistingDirectory(home) ?? home : UnixPath.ResolveStateHome(home);
        if (!inspect)
            InitializeHome(home, stateHome, homeDirectory, machine);

        string path = Path.Combine(stateHome, "config.toml");
        TomlTable options = [];
        bool yolo = false;
        long concurrency = 4, timeout = 15;
        string api, issuer, clientId, redirectUri;
        string? keyFile;
        bool legacyProfiles, useSystemCredentials;
        MailboxPolicy policy;
        try
        {
            TomlTable file = ReadToml(path);
            policy = MailboxPolicy.Parse(file);
            var compat = Value<TomlTable>(file, "compat", []);
            legacyProfiles = Value(compat, "profiles", false);
            (keyFile, useSystemCredentials) = CredentialOptions(Value<TomlTable>(file, "credentials", []));
            options = Value(file, "daemon", options);
            yolo = Value(file, "yolo", yolo);
            concurrency = UnsignedOption(options, "max_concurrency", concurrency);
            timeout = UnsignedOption(options, "start_timeout_seconds", timeout);
            api = Setting(file, "api_base", "AMAIL_API_BASE", "https://mail.moesegfault.dev");
            issuer = Setting(file, "issuer", "AMAIL_ISSUER", "https://identity.moesegfault.dev");
            clientId = Setting(file, "client_id", "AMAIL_CLIENT_ID", "amail-cli");
            redirectUri = Setting(file, "redirect_uri", "AMAIL_REDIRECT_URI", "http://127.0.0.1/callback");
        }
        catch (Exception error) when (error is InvalidDataException or TomlException)
        {
            throw new InvalidDataException($"parsing {Path.Combine(home, "config.toml")}", error);
        }
        if (concurrency is < 1 or > 32)
            throw new InvalidDataException("daemon.max_concurrency must be 1..32");
        if (timeout is < 1 or > 120)
            throw new InvalidDataException("daemon.start_timeout_seconds must be 1..120");

        return new RuntimeConfig(
            HttpsOrigin("api_base", api), HttpsOrigin("issuer", issuer), clientId, redirectUri, home, yolo,
            new DaemonConfig((int)concurrency, (int)timeout))
        {
            StateHome = stateHome,
            Policy = policy,
            LegacyProfiles = legacyProfiles,
            CredentialKeyFile = keyFile,
            UseSystemCredentials = useSystemCredentials,
        };
    }

    private static void InitializeHome(string home, string stateHome, string? homeDirectory, bool machine)
    {
        Platform.CreatePrivateDirectory(stateHome);
        if (homeDirectory is not null && LegacyDirectory(homeDirectory) is { } legacy && legacy != home
            && UnixPath.ResolveExistingDirectory(legacy) is { } source)
        {
#if AMAIL_CLIENT
            PrepareMigration(source, stateHome, machine);
#else
            MigrateLegacy(source, stateHome);
#endif
        }
        UnixPath.CreateDirectory(Path.Combine(stateHome, "bin"));
    }

    private static (string? KeyFile, bool UseSystemCredentials) CredentialOptions(TomlTable options)
    {
        foreach (var key in options.Keys)
            if (key is not ("backend" or "key_file"))
                throw new InvalidDataException($"unknown credentials setting: {key}");
        var keyFile = Value<string?>(options, "key_file", null);
        var backend = Value(options, "backend", keyFile is null ? "platform" : "file");
        return backend switch
        {
            "platform" when keyFile is null => (null, false),
            "file" when !OperatingSystem.IsLinux() =>
                throw new InvalidDataException("credentials.backend=file is supported on Linux"),
            "file" when keyFile is null => (null, true),
            "file" when Path.IsPathFullyQualified(keyFile) => (keyFile, false),
            _ => throw new InvalidDataException(
                "credentials expects backend=platform or backend=file with an optional absolute key_file"),
        };
    }

    private static TomlTable ReadToml(string path)
    {
        string text;
        try
        {
            text = Platform.ReadUtf8(path);
        }
        catch (IOException error) when (error is FileNotFoundException or DirectoryNotFoundException)
        {
            return [];
        }
        return TomlSerializer.Deserialize(text, ConfigTomlContext.Default.TomlTable)
            ?? throw new InvalidDataException("expected a TOML table");
    }

    internal void RequireOAuth()
    {
        if (ClientId.Length == 0)
            throw new InvalidDataException("Identity native client registration missing: set AMAIL_CLIENT_ID (or config.toml)");
    }

    internal void RequireCallback()
    {
        RequireOAuth();
        Uri uri = ParseUri("redirect_uri", RedirectUri);
        if (uri.Scheme != "http" || uri.Host != "127.0.0.1" || uri.AbsolutePath != "/callback"
            || uri.Query.Length != 0 || uri.Fragment.Length != 0)
            throw new InvalidDataException("redirect_uri must be a registered http://127.0.0.1[:port]/callback");
    }

    private static string Setting(TomlTable table, string key, string variable, string fallback)
    {
        // TOML still has to deserialize even when an environment value wins.
        string value = Value(table, key, fallback);
        return Platform.GetUtf8Environment(variable) ?? value;
    }

    private static T Value<T>(TomlTable table, string key, T fallback)
    {
        if (!table.TryGetValue(key, out object? value))
            return fallback;
        return value is T typed ? typed : throw new InvalidDataException($"invalid value for {key}");
    }

    private static long UnsignedOption(TomlTable table, string key, long fallback)
    {
        long value = Value(table, key, fallback);
        return value >= 0 ? value : throw new InvalidDataException($"invalid value for daemon.{key}");
    }

    private static Uri ParseUri(string name, string value)
    {
        try { return HttpAddress.Parse(value); }
        catch (UriFormatException error) { throw new InvalidDataException($"invalid {name}", error); }
    }

    private static string HttpsOrigin(string name, string value)
    {
        Uri uri = ParseUri(name, value);
        if (uri.Scheme != "https" || uri.Host.Length == 0 || uri.AbsolutePath != "/"
            || uri.Query.Length != 0 || uri.Fragment.Length != 0 || uri.UserInfo.Length != 0)
            throw new InvalidDataException($"{name} must be an HTTPS origin");
        return value.TrimEnd('/');
    }

    private static string UserHome()
    {
        if (!OperatingSystem.IsWindows()
            && Platform.GetPathEnvironment("HOME") is { Length: > 0 } home)
            return home;
        string profile = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        return profile.Length != 0 ? profile : throw new IOException("cannot determine the user home directory");
    }

    private static string? LegacyDirectory(string userHome)
    {
        if (OperatingSystem.IsWindows())
        {
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string roaming = Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData);
            return local.Length == 0 || roaming.Length == 0 ? null : Path.Combine(local, "moesegfault", "amail", "data");
        }
        if (OperatingSystem.IsMacOS())
            return Path.Combine(userHome, "Library", "Application Support", "dev.moesegfault.amail");
        string? xdg = Platform.GetPathEnvironment("XDG_DATA_HOME");
        string data = xdg is not null && Path.IsPathFullyQualified(xdg) ? xdg : Path.Combine(userHome, ".local", "share");
        return Path.Combine(data, "amail");
    }

#if AMAIL_CLIENT
    private static void PrepareMigration(string legacy, string home, bool machine)
    {
        if (!UnixPath.DirectoryExists(legacy) || UnixPath.FileExists(Path.Combine(home, ".legacy-migration-complete")))
            return;
        int code = Platform.RunCompanion(machine ? ["_migrate", "--machine"] : ["_migrate"]);
        if (code != 0)
            throw new DisplayText("", code);
    }
#else
    private static void MigrateLegacy(string legacy, string home)
    {
        if (!UnixPath.DirectoryExists(legacy))
            return;
        string complete = Path.Combine(home, ".legacy-migration-complete");
        if (UnixPath.FileExists(complete))
            return;
        using var migrationLock = Platform.Lock(Path.Combine(home, "migration.lock"));
        if (UnixPath.FileExists(complete))
            return;

        string pending = Path.Combine(home, ".legacy-migration-pending");
        string[] databases = ["auth.sqlite3", "telemetry.sqlite3"];
        bool resuming = UnixPath.FileExists(pending);
        if (!resuming && Array.Exists(databases, name => UnixPath.FileExists(Path.Combine(home, name))))
            throw new IOException("legacy amail state and initialized ~/.amail both exist; retain both and set AMAIL_HOME explicitly before migrating");

        using var refreshLock = Platform.TryLock(Path.Combine(legacy, "refresh.lock"))
            ?? throw new IOException("close older amail processes before migrating local state");
        if (!resuming)
            WriteMarker(pending);
        foreach (string name in databases)
        {
            string source = Path.Combine(legacy, name);
            if (UnixPath.FileExists(source))
                Snapshot(source, Path.Combine(home, $".migration-{name}"), Path.Combine(home, name));
        }

        string oldConfig = Path.Combine(legacy, "config.toml");
        string newConfig = Path.Combine(home, "config.toml");
        if (UnixPath.FileExists(oldConfig) && !UnixPath.FileExists(newConfig))
        {
            using var target = Platform.CreatePrivateFile(newConfig);
            using var input = UnixPath.OpenRead(oldConfig);
            input.CopyTo(target);
            target.Flush(flushToDisk: true);
        }
        WriteMarker(complete);
        UnixPath.DeleteFile(pending);
    }

    private static void Snapshot(string source, string staged, string destination)
    {
        UnixPath.DeleteFile(staged);
        using (var database = new SqliteConnection(new SqliteConnectionStringBuilder
        {
            DataSource = SqlitePath.Filename(source),
            Mode = SqliteOpenMode.ReadOnly,
            Pooling = false,
            DefaultTimeout = 5,
        }.ToString()))
        {
            database.Open();
            if (UnixPath.HasRaw(staged))
                throw new IOException("legacy migration path must be Unicode");
            using var command = database.CreateCommand();
            command.CommandText = "VACUUM INTO $destination";
            command.Parameters.AddWithValue("$destination", staged);
            command.ExecuteNonQuery();
        }
        Platform.ProtectFile(staged);
        using (var snapshot = File.Open(staged, FileMode.Open, FileAccess.Write))
            snapshot.Flush(flushToDisk: true);
        // A pending marker admits this overwrite only for a prior interrupted migration.
        UnixPath.MoveFile(staged, destination, overwrite: true);
    }

    private static void WriteMarker(string path)
    {
        using var marker = Platform.CreatePrivateFile(path);
        marker.Write("amail local-state migration v1\n"u8);
        marker.Flush(flushToDisk: true);
    }
#endif
}

[TomlSerializable(typeof(TomlTable))]
internal partial class ConfigTomlContext : TomlSerializerContext;
