using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace Amail;

internal sealed record CommandContext(
    RuntimeConfig Config,
    CommandLine Line,
    CommandOutput Output,
    string Cwd,
    string Terminal,
    OwnerAuth Auth,
    string? AccountScope,
    ProfileSession? LegacySession,
    ProfileStore? ProfileStorage,
    LeaseSession? Leases,
    ActiveProfile? Active,
    Guid? CommandId,
    Telemetry Telemetry,
    CancellationToken Cancellation,
    OutboundDraft? PreparedDraft)
{
    internal bool BypassPolicy => Config.Yolo || Line.Has("yolo");
    internal MailboxPolicy Policy => BypassPolicy ? MailboxPolicy.Permissive : Config.Policy;
    internal ProfileSession Session => LegacySession ?? throw new InvalidOperationException("legacy profile mode is disabled");
    internal ProfileStore Profiles => ProfileStorage ?? throw new InvalidOperationException("legacy profile mode is disabled");

    internal LeaseSession RequireLeases() => Leases ??
        throw new CommandFailure("credential_unavailable", "login", "not logged in; run amail login");

    internal string Resolve(string path) => Path.IsPathFullyQualified(path) ? path : Path.Combine(Cwd, path);
}

internal static class App
{
    internal const string Version = "0.5.0";

#if AMAIL_CLIENT
    public static int Main(string[] args)
#else
    public static async Task<int> Main(string[] args)
#endif
    {
        Console.OutputEncoding = new UTF8Encoding(false);
        Console.Out.NewLine = "\n";
        Console.Error.NewLine = "\n";
        bool machine = Machine.Requested(args);
        try
        {
            args = Platform.LosslessArguments(args);
#if AMAIL_DAEMON
            if (args.Length >= 2 && args[0] == "_client")
            {
                if (args[1] != Version)
                    throw new IOException("amail and amaild versions differ; reinstall the matching amail bundle");
                args = args[2..];
            }
            if (args.Length == 0)
                args = ["_daemon"];
            if (args is ["--version"] or ["-V"])
            {
                Console.Out.WriteLine($"amaild {Version}");
                return 0;
            }
            if (args is ["--help"] or ["-h"])
            {
                Console.Out.WriteLine("Usage: amaild [--version]\n\nRun the amail background service in the foreground.");
                return 0;
            }
            if (args is ["_migrate"] or ["_migrate", "--machine"])
            {
                SQLitePCL.raw.SetProvider(new SQLitePCL.SQLite3Provider_e_sqlite3());
                _ = RuntimeConfig.Load(machine);
                return 0;
            }
#endif
            var parsed = CommandLine.Parse(args);
#if AMAIL_DAEMON
            if (parsed.Name is not ("_daemon" or "_telemetry-flush"))
                throw new CommandSyntax("amaild runs the background service; use amail for commands");
#endif
            var output = new CommandOutput(Console.Out, Console.Error, parsed.Human, parsed.Machine);
            if (parsed.Name == "discover")
            {
                HelpText.Discover(output, parsed.Positionals.FirstOrDefault());
                return 0;
            }
#if !AMAIL_DAEMON
            if (parsed.Name == "skill")
            {
                SkillCommands.Run(output, parsed.Positionals.FirstOrDefault(), parsed.Has("json"));
                return 0;
            }
#endif
            if (parsed.Name == "config" && parsed.Action is not null)
            {
                InspectConfig(parsed, output);
                return 0;
            }
#if AMAIL_CLIENT
            if (parsed.Name is "_daemon" or "_telemetry-flush")
                return Platform.ExecuteCompanion(args);
#else
            SQLitePCL.raw.SetProvider(new SQLitePCL.SQLite3Provider_e_sqlite3());
#endif
            var config = RuntimeConfig.Load(parsed.Machine);
            bool enabled = Environment.GetEnvironmentVariable("AMAIL_TELEMETRY") != "off";
            switch (parsed.Name, parsed.Action)
            {
#if !AMAIL_CLIENT
                case ("_daemon", _):
                    await Daemon.ServeAsync(config, RunDaemonAsync,
                        () => { if (config.LegacyProfiles) InitializeProfiles(config); },
                        () => { if (config.LegacyProfiles) SweepProfiles(config); });
                    break;
#endif
                case ("daemon", "status"):
                    output.Emit(Daemon.Status(config));
                    break;
                case ("daemon", "stop"):
                    Daemon.Stop(config);
                    output.Emit(new JsonObject { ["stopped"] = true });
                    break;
#if !AMAIL_CLIENT
                case ("_telemetry-flush", _):
                    var auth = new OwnerAuth(config);
                    await new Telemetry(config, enabled, machine, output.Stderr, auth.AccessTokenAsync)
                        .FlushAsync(Guid.TryParse(parsed.Option("attempt-id"), out var id) ? id : null);
                    break;
#endif
                default:
#if AMAIL_DAEMON
                    throw new CommandSyntax("amaild runs the background service; use amail for commands");
#else
                    return Daemon.Forward(config, args, enabled);
#endif
            }
            return 0;
        }
        catch (DisplayText display)
        {
            (display.Code == 0 ? Console.Out : Console.Error).Write(display.Text);
            return display.Code;
        }
        catch (CommandSyntax syntax)
        {
            if (machine)
            {
                Machine.Event(Console.Error, "error", Machine.ErrorRecord(
                    new CommandFailure("invalid_arguments", "fix_input", syntax.Diagnostic)));
                return 1;
            }
            Console.Error.Write(syntax.Diagnostic);
            return 2;
        }
        catch (Exception error)
        {
            new CommandOutput(Console.Out, Console.Error, false, machine).Error(error);
            return 1;
        }
    }

    private static void InspectConfig(CommandLine line, CommandOutput output)
    {
        string path = RuntimeConfig.ConfigPath();
        if (line.Action == "path")
        {
            output.Emit(new JsonObject { ["path"] = CommandOutput.PathValue(path) });
            return;
        }

        var cfg = RuntimeConfig.Load(line.Machine, inspect: true);
        bool bypass = cfg.Yolo || line.Has("yolo");
        if (line.Action == "check")
        {
            CheckPolicyMode(cfg, bypass);
            output.Emit(new JsonObject
            {
                ["valid"] = true, ["path"] = CommandOutput.PathValue(path), ["bypass"] = bypass,
            });
            return;
        }

        var report = Configuration(cfg, Environment.GetEnvironmentVariable("AMAIL_TELEMETRY") != "off");
        report["path"] = CommandOutput.PathValue(path);
        report["bypass"] = bypass;
        report["policy"] = cfg.Policy.ToJson();
        report["legacy_profiles"] = cfg.LegacyProfiles;
        report["credential_backend"] = cfg.UseSystemCredentials || cfg.CredentialKeyFile is not null ? "file" : "platform";
        output.Emit(report);
    }

    private static void CheckPolicyMode(RuntimeConfig config, bool bypass)
    {
        if (config.LegacyProfiles && config.Policy.HasRestrictions && !bypass)
            throw new CommandFailure("policy_requires_leases", "check_config",
                "mailbox policy requires the lease protocol; set compat.profiles=false");
    }

    private static JsonObject Configuration(RuntimeConfig config, bool telemetry)
    {
        var value = (JsonObject)JsonSerializer.SerializeToNode(config, DaemonJson.Default.RuntimeConfig)!;
        value["telemetry_enabled"] = telemetry;
        return value;
    }

    private static ProfileStore OpenProfiles(RuntimeConfig config) =>
        new(config.StateHome, config.ApiBase, config.Issuer, config.ClientId, null);

    private static void InitializeProfiles(RuntimeConfig config)
    {
        using var store = OpenProfiles(config);
    }

    private static void SweepProfiles(RuntimeConfig config)
    {
        using var store = OpenProfiles(config);
        store.SweepAll();
    }

    private static async Task<int> RunDaemonAsync(DaemonRequest request, TextWriter stdout, TextWriter stderr,
        CancellationToken disconnected)
    {
        bool machine = Machine.Requested(request.Arguments);
        try
        {
            if (request.Arguments.Length == 0)
                throw new CommandSyntax("a subcommand is required");
            var line = CommandLine.Parse(request.Arguments[1..]);
            var output = new CommandOutput(stdout, stderr, line.Human, machine);
            await RunInvocationAsync(request, line, output, disconnected);
            return 0;
        }
        catch (CommandSyntax syntax)
        {
            new CommandOutput(stdout, stderr, false, machine).Error(Machine.InvalidInput(syntax.Diagnostic));
            return 1;
        }
        catch (Exception error) when (error is not UnrepresentableOutputPath)
        {
            new CommandOutput(stdout, stderr, false, machine).Error(error);
            return 1;
        }
    }

    private static async Task RunInvocationAsync(DaemonRequest request, CommandLine line, CommandOutput output,
        CancellationToken disconnected)
    {
        var config = request.Config;
        bool bypass = config.Yolo || line.Has("yolo");
        bool leaseStatus = (line.Name, line.Action) == ("mailbox", "status");
        if (leaseStatus && config.LegacyProfiles)
            throw new CommandFailure("legacy_profile_mode", "inspect_profile_status",
                "compatibility profile mode uses `amail profile status`");
        if (line.Name != "config")
            CheckPolicyMode(config, bypass);
        string terminal = request.Terminal;
        string cwd = request.Cwd;
        var draft = line.Name == "send" ? MailCommands.Prepare(Resolve(cwd, line.Positionals[0])) : null;
        string? account = null;
        var auth = new OwnerAuth(config, output.Raw, output.MachineMode ? output.Event : null,
            disconnected, output.RawError, subject =>
            {
                if (account is not null && account != AccountIdentity(subject))
                    throw new CommandFailure("account_changed", "inspect_state",
                        "the authenticated account changed; retry with the intended account");
            });
        bool authStatus = (line.Name, line.Action) == ("auth", "status");
        string? owner = !authStatus && UnixPath.FileExists(Path.Combine(config.StateHome, "auth.sqlite3"))
            ? (await auth.StatusAsync())?.Subject
            : null;
        if (owner is not null)
        {
            account = AccountIdentity(owner);
            new SendState(config.StateHome, account).BindAccount();
        }

        var legacy = config.LegacyProfiles && !authStatus
            ? new ProfileSession(config.StateHome, config.ApiBase, config.Issuer, config.ClientId, auth.AccessTokenAsync)
            : null;
        legacy?.SetAccount(owner);
        using var profiles = legacy?.OpenStore();
        ActiveProfile? active = legacy is null ? null
            : await PrepareProfileAsync(config, line, output, profiles!, legacy, terminal, cwd, draft);
        var leases = legacy is null && account is not null
            ? new LeaseSession(config, account, terminal, auth.AccessTokenAsync)
            : null;

        string AccountIdentity(string subject) => ProfileSession.AccountIdentity(
            config.ApiBase, config.Issuer, config.ClientId, subject);

        var telemetry = new Telemetry(config, request.TelemetryEnabled, output.MachineMode, output.Stderr,
            new OwnerAuth(config).AccessTokenAsync);
        // Device login observes IPC disconnect. Other admitted operations must settle without replay.
        var ctx = new CommandContext(config, line, output, cwd, terminal, auth, account, legacy, profiles, leases,
            active, null, telemetry, CancellationToken.None, draft);

        if (config.LegacyProfiles && line.Name is ("mailbox" or "profile"))
        {
            await ProfileCommands.RunAsync(ctx);
            return;
        }
        if (line.Name == "profile")
            throw new CommandFailure("legacy_profile_disabled", "acquire_mailbox",
                "use amail mailbox acquire, or set compat.profiles=true and restart the daemon for older scripts");

        await using var activity = leaseStatus ? null : leases?.BeginActivity(MailCommands.LeaseSelection(ctx));
        if (line.Name == "mailbox")
        {
            await MailCommands.MailboxAsync(ctx);
            return;
        }
        if (line.Name == "semantic")
        {
            await MailCommands.RunAsync(ctx);
            return;
        }
        telemetry.Initialize();
        var journal = new OperationJournal(config.StateHome, request.TelemetryEnabled, output.Stderr);
        await journal.RunAsync<int>(Kind(line), async id =>
        {
            await ExecuteAsync(ctx with { CommandId = id }, request.TelemetryEnabled);
            return 0;
        });
    }

    private static async Task<ActiveProfile?> PrepareProfileAsync(RuntimeConfig config, CommandLine line, CommandOutput output,
        ProfileStore profiles, ProfileSession session, string terminal, string cwd, OutboundDraft? draft)
    {
        var active = profiles.PeekActive(terminal);
        bool hosted = line.Name == "billing" || IsLogin(line) && line.Has("device-code");
        if (active is null && (line.Name, line.Action) != ("profile", "activate") && !profiles.TerminalInitialized(terminal))
        {
            if (!config.Yolo && !line.Has("yolo") && !hosted)
                await BrowserApproval.AuthorizeAsync("profile.activate",
                    "Activate the initial user profile; " + ApprovalSummary(line, cwd, draft), rawError: output.RawError);
            active = profiles.Activate(terminal, "user");
        }
        else if (!config.Yolo && !line.Has("yolo") && !SemanticMutation(line) && !hosted)
        {
            bool requestedUser = line.Name == "profile" && line.Action is ("activate" or "release")
                && line.Positionals.FirstOrDefault() == "user";
            if (active?.Name == "user" || requestedUser)
                await BrowserApproval.AuthorizeAsync("operation", ApprovalSummary(line, cwd, draft), rawError: output.RawError);
        }
        if (active is not null)
        {
            session.Install(terminal, active);
            profiles.Active(terminal);
            if (!IsLogin(line) && !IsLogout(line) && (line.Name, line.Action) != ("profile", "release"))
            {
                try
                {
                    await session.PrepareActivityAsync(LocalOperation(line));
                }
                catch (CommandFailure error) when (error.Code is
                    "profile_not_registered" or "profile_in_use" or "profile_session_expired")
                {
                    profiles.Deactivate(terminal);
                    throw;
                }
            }
        }
        else if (line.Name != "profile")
        {
            throw new InvalidOperationException("profile_inactive: activate a profile for this terminal");
        }
        if (line.Name is "auth" or "login" or "logout" && active?.Name != "user")
            throw new InvalidOperationException("user_profile_required: account authentication belongs to user");
        return active;
    }

    private static bool LocalOperation(CommandLine c) => c.Name is "config" or "pack" or "unpack" or "send-receipts"
        || c.Name == "send-status" && c.Has("local") || (c.Name, c.Action) is ("profile", "status" or "deactivate");
    private static bool IsLogin(CommandLine c) => c.Name == "login" || (c.Name, c.Action) == ("auth", "login");
    private static bool IsLogout(CommandLine c) => c.Name == "logout" || (c.Name, c.Action) == ("auth", "logout");
    private static bool SemanticMutation(CommandLine c) => c.Name == "semantic" && c.Action is "enable" or "disable";
    private static string Resolve(string cwd, string path) => Path.IsPathFullyQualified(path) ? path : Path.Combine(cwd, path);

    private static async Task ExecuteAsync(CommandContext ctx, bool enabled)
    {
        var line = ctx.Line;
        var output = ctx.Output;
        string First() => line.Positionals[0];
        string Destination() => ctx.Resolve(line.Option("out")!);
        switch (line.Name, line.Action)
        {
            case ("config", _):
                output.Emit(Configuration(ctx.Config, enabled));
                return;
            case ("send-receipts", _):
                output.EmitItems(SendHistory(ctx).Receipts(line.Number("limit", 20)), "receipts");
                return;
            case ("send-status", _) when line.Has("local"):
                output.Emit(SendHistory(ctx).Receipt(First()));
                return;
            case ("login", _) or ("auth", "login"):
                await ctx.Auth.LoginAsync(line.Has("device-code"), line.Has("no-browser"));
                output.Emit(new JsonObject { ["authenticated"] = true });
                return;
            case ("logout", _) or ("auth", "logout"):
                if (ctx.Leases is { } leases)
                    await leases.ReleaseAllAsync();
                await ctx.Auth.LogoutAsync();
                output.Emit(new JsonObject { ["authenticated"] = false });
                return;
            case ("auth", "status"):
                var tokens = await ctx.Auth.StatusAsync();
                output.Emit(new JsonObject
                {
                    ["authenticated"] = tokens is not null, ["expires_at"] = tokens is null ? null : JsonValue.Create(tokens.ExpiresAt)
                });
                return;
            case ("pack", _):
                var packed = Destination();
                Archive.Pack(ctx.Resolve(First()), packed, ctx.Config.Policy.DefaultSenderName);
                output.Emit(new JsonObject { ["packed"] = true, ["path"] = CommandOutput.PathValue(packed) });
                return;
            case ("unpack", _):
                var unpacked = Destination();
                Archive.Unpack(Archive.ReadInbound(ctx.Resolve(First())), unpacked);
                output.Emit(new JsonObject { ["unpacked"] = true, ["path"] = CommandOutput.PathValue(unpacked) });
                return;
            case ("discover", _):
                HelpText.Discover(output, line.Positionals.FirstOrDefault());
                return;
            case ("_daemon" or "daemon" or "_telemetry-flush", _):
                throw new InvalidOperationException("unreachable command");
            default:
                await MailCommands.RunAsync(ctx);
                return;
        }
    }

    private static SendState SendHistory(CommandContext ctx) =>
        new(ctx.Config.StateHome, ctx.AccountScope, ctx.Active?.Id, ctx.Active?.Name);

    private static CommandKind? Kind(CommandLine line) => (line.Name, line.Action) switch
    {
        ("billing", "status") => CommandKind.BillingStatus,
        ("billing", "subscribe") => CommandKind.BillingSubscribe,
        ("billing", "manage") => CommandKind.BillingManage,
        ("billing", "session") => CommandKind.BillingSession,
        ("login", _) or ("auth", "login") => CommandKind.AuthLogin,
        ("logout", _) or ("auth", "logout") => CommandKind.AuthLogout,
        ("auth", "status") => CommandKind.AuthStatus,
        ("address", "list") => CommandKind.AddressList,
        ("address", "add") => CommandKind.AddressAdd,
        ("address", "delete") => CommandKind.AddressDelete,
        ("config", _) => CommandKind.Config,
        ("pack", _) => CommandKind.Pack,
        ("unpack", _) => CommandKind.Unpack,
        ("sync", _) => CommandKind.Sync,
        ("search", _) => CommandKind.Search,
        ("get", _) => CommandKind.Get,
        ("read", _) => CommandKind.Read,
        ("mark", _) => CommandKind.Mark,
        ("delete", _) => CommandKind.Delete,
        ("send", _) => CommandKind.Send,
        _ => null
    };

    private static string ApprovalSummary(CommandLine line, string cwd, OutboundDraft? draft)
    {
        string First() => line.Positionals[0];
        string Destination() => Resolve(cwd, line.Option("out")!);
        static string From(OutboundDraft mail) =>
            mail.SenderName is { } name ? $"{name} <{mail.Sender}>" : mail.Sender;
        return (line.Name, line.Action) switch
        {
            ("profile", "create") => $"Create profile: {First()}",
            ("profile", "activate") => $"Activate profile: {First()}",
            ("profile", "release") => $"Release profile: {line.Positionals.FirstOrDefault() ?? "current"}",
            ("profile", "deactivate") => "Deactivate this terminal; retain the profile reservation",
            ("profile", "list") => "List profiles",
            ("profile", "status") => "Show this terminal's profile",
            ("send", _) when draft is not null =>
                $"Send snapshot SHA256: {Convert.ToHexStringLower(SHA256.HashData(draft.Bytes))}\nFrom: {From(draft)}\nRecipients ({draft.Recipients.Length}): {string.Join(", ", draft.Recipients)}\nArchive: {Resolve(cwd, First())}",
            ("delete", _) => $"Delete message: {First()}",
            ("read", _) => $"Download message {First()} to {Destination()}",
            ("get", _) => $"Get message metadata: {First()}",
            ("mark", _) => $"Mark message {First()} {(line.Has("read") ? "read" : "unread")}",
            ("address", "add") => $"Register {First()}@{(line.Has("tmp") ? "tmpaddr.moesegfault.dev" : "mail.moesegfault.dev")}",
            ("address", "delete") => $"Retire address: {First()}",
            ("address", "list") => "List owned addresses",
            ("mailbox", "acquire") => $"Acquire {line.Option("mode") ?? "read"} ownership: {First()}",
            ("mailbox", "release") => $"Release mailbox ownership: {First()}",
            ("mailbox", "export") => $"Export live history for {First()} to {Destination()}",
            ("login", _) or ("auth", "login") => "Authenticate owner account in browser",
            ("logout", _) or ("auth", "logout") => "Remove the owner's local account credentials",
            ("auth", "status") => "Read owner authentication status",
            ("pack", _) => $"Pack {Resolve(cwd, First())} to {Destination()}",
            ("unpack", _) => $"Extract {Resolve(cwd, First())} to {Destination()}",
            ("search", _) => "Search messages within the profile's acquired mailboxes",
            ("sync", _) => "Synchronize messages within the profile's acquired mailboxes",
            ("billing", _) => "Inspect or open human-authorized billing",
            ("semantic", "status") => "Read account-wide semantic search status",
            ("semantic", "enable") => "Enable account-wide semantic search and send all active mail to Voyage 4 via OpenRouter for background indexing",
            ("semantic", "disable") => "Disable account-wide semantic search and new remote indexing requests; retain existing embeddings",
            ("send-status", _) => "Inspect logical send status",
            ("send-receipts", _) => "Read local accepted-send receipts",
            ("sending-status", _) => "Inspect sending policy and resource quotas",
            ("events" or "outcomes", _) => "Read owned mail delivery feedback",
            ("config", _) => "Read non-secret configuration",
            _ => "Run amail operation",
        };
    }
}
