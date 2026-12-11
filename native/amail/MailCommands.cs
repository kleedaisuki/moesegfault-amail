using System.Diagnostics;
using System.Security.Cryptography;
using System.Text.Json.Nodes;

namespace Amail;

internal static class MailCommands
{
    private const string SemanticPolicy = "voyage4_no_training_retention_v1";
    private static readonly string[] SearchFilters =
        ["mailbox", "after", "before", "title", "from", "to", "body", "semantic", "cursor"];

    internal static MailApi Api(CommandContext ctx)
    {
        if (ctx.Config.LegacyProfiles)
            return new(ctx.Config.ApiBase, ctx.Auth.AccessTokenAsync, ctx.Session.RequestSessionAsync, ctx.Telemetry.Observe);

        var selected = LeaseSelection(ctx);
        var requiredReadMailbox = SearchMailbox(ctx.Line);
        return new(ctx.Config.ApiBase, ctx.Auth.AccessTokenAsync, observe: ctx.Telemetry.Observe,
            leaseSession: ct => ctx.RequireLeases().RequestAsync(selected, ctx.Policy.ReadFilter, requiredReadMailbox, ct));
    }

    private static string? SearchMailbox(CommandLine line) =>
        line.Name == "search" && line.Option("mailbox") is { } mailbox ? MailboxPolicy.CanonicalMailbox(mailbox) : null;

    internal static Func<string, bool> LeaseSelection(CommandContext ctx)
    {
        var line = ctx.Line;
        var target = (line.Name, line.Action) switch
        {
            ("search", _) => line.Option("mailbox"),
            ("send", _) => ctx.PreparedDraft?.Sender,
            ("address", "delete") or ("mailbox", "export") => line.Positionals[0],
            _ => null,
        };
        var address = target is null ? null : MailboxPolicy.CanonicalMailbox(target);
        var policy = ctx.Policy;
        return (line.Name, line.Action) switch
        {
            ("read", _) => Select(MailboxAction.Read, MailboxAction.Export),
            ("sync", _) when line.Has("out-dir") => Select(MailboxAction.Read, MailboxAction.Export),
            ("search" or "sync" or "get" or "events" or "outcomes", _) => Select(MailboxAction.Read),
            ("send", _) => Select(MailboxAction.Send),
            ("mark", _) => Select(MailboxAction.Mark, MailboxAction.Read),
            ("delete", _) => Select(MailboxAction.Delete),
            ("address", "delete") => Select(MailboxAction.Retire),
            ("mailbox", "export") => Select(MailboxAction.Export, MailboxAction.Read),
            _ => _ => false,
        };

        Func<string, bool> Select(MailboxAction action, MailboxAction? also = null) =>
            mailbox => (address is null || address == mailbox) && policy.Allows(mailbox, action)
                && (also is null || policy.Allows(mailbox, also.Value));
    }

    internal static async Task MailboxAsync(CommandContext ctx)
    {
        var leases = ctx.RequireLeases();
        var ct = ctx.Cancellation;
        if (ctx.Line.Action == "status")
        {
            ctx.Output.Emit(await leases.StatusAsync(ct));
            return;
        }
        var address = MailboxPolicy.CanonicalMailbox(ctx.Line.Positionals[0]);
        var policy = ctx.Policy;
        switch (ctx.Line.Action)
        {
            case "acquire":
                var mode = ctx.Line.Option("mode") ?? "read";
                if (mode == "read")
                    policy.Require(address, MailboxAction.Read);
                else if (mode == "write" && !CanWrite(policy, address))
                    throw new CommandFailure("mailbox_policy_forbidden", "check_config",
                        $"config.toml forbids write actions on {address}");
                ctx.Output.Emit(await leases.AcquireAsync(address, mode, ct));
                break;
            case "release":
                ctx.Output.Emit(await leases.ReleaseAsync(address, ct));
                break;
            case "export":
                policy.Require(address, MailboxAction.Read);
                policy.Require(address, MailboxAction.Export);
                await leases.AcquireAsync(address, "read", ct);
                ctx.Output.Emit(await MailboxExport.RunAsync(Api(ctx), address,
                    ctx.Resolve(ctx.Line.Option("out")!), ct));
                break;
            default:
                throw new InvalidOperationException("unknown mailbox operation");
        }
    }

    private static bool CanWrite(MailboxPolicy policy, string address) =>
        policy.Allows(address, MailboxAction.Send) || policy.Allows(address, MailboxAction.Mark)
        || policy.Allows(address, MailboxAction.Delete) || policy.Allows(address, MailboxAction.Retire);

    internal static async Task RunAsync(CommandContext ctx)
    {
        var api = Api(ctx);
        var line = ctx.Line;
        var emit = ctx.Output;
        var ct = ctx.Cancellation;
        switch (line.Name)
        {
            case "send":
                await SendAsync(ctx, api);
                break;
            case "send-status":
                emit.Emit(await api.SendStatusAsync(line.Positionals[0], ct));
                break;
            case "sending-status":
                emit.Emit(await api.SendingStatusAsync(ct));
                break;
            case "billing":
                await BillingCommands.RunAsync(ctx, api);
                break;
            case "semantic":
                await SemanticAsync(ctx, api);
                break;
            case "outcomes":
                emit.Emit(await api.OutcomesAsync(line.Positionals[0], ct));
                break;
            case "events":
                emit.EmitItems(await api.EventsAsync(line.Option("message"), line.Option("kind"),
                    line.Option("since"), line.Number("limit", 20), line.Option("cursor"), ct), "events");
                break;
            case "address":
                await AddressAsync(ctx, api);
                break;
            case "sync":
                await SyncAsync(ctx, api);
                break;
            case "search":
                await SearchAsync(ctx, api);
                break;
            case "get":
                emit.Emit(await api.MessageAsync(line.Positionals[0], ct));
                break;
            case "read":
                await ReadAsync(ctx, api);
                break;
            case "mark":
                if (!line.Has("read") && !line.Has("unread"))
                    throw new InvalidOperationException("choose --read or --unread");
                emit.Emit(await api.MarkAsync(line.Positionals[0], line.Has("read"), ct));
                break;
            case "delete":
                emit.Emit(await api.DeleteAsync(line.Positionals[0], ct));
                break;
            default:
                throw new InvalidOperationException("unreachable command");
        }
    }

    private static async Task AddressAsync(CommandContext ctx, MailApi api)
    {
        var line = ctx.Line;
        var ct = ctx.Cancellation;
        switch (line.Action)
        {
            case "list":
                ctx.Output.EmitItems(await api.AddressesAsync(ct), "addresses", "items");
                break;
            case "add":
                ctx.Output.Emit(await api.AddAddressAsync(line.Positionals[0], line.Has("tmp"), ct));
                break;
            case "delete":
                if (!ctx.Config.LegacyProfiles)
                    ctx.Policy.Require(line.Positionals[0], MailboxAction.Retire);
                ctx.Output.Emit(await api.DeleteAddressAsync(line.Positionals[0], ct));
                break;
            default:
                throw new InvalidOperationException("unreachable address command");
        }
    }

    private static async Task SendAsync(CommandContext ctx, MailApi api)
    {
        var draft = ctx.PreparedDraft ?? Prepare(ctx.Resolve(ctx.Line.Positionals[0]));
        if (!ctx.Config.LegacyProfiles && !ctx.BypassPolicy)
            ctx.Policy.RequireSend(draft.Sender, draft.Recipients, draft.Bytes.LongLength);
        var hash = Convert.ToHexStringLower(SHA256.HashData(draft.Bytes));
        var state = new SendState(ctx.Config.StateHome, ctx.AccountScope, ctx.Active?.Id, ctx.Active?.Name);
        var key = ctx.Line.Option("idempotency-key");
        if (key is null)
            key = state.SendKey(hash, Guid.NewGuid().ToString("D"));
        else if (!MailJson.TryUuid(key, out _))
            throw Invalid("idempotency key must be a UUID");

        ctx.Output.Event("send_intent", new JsonObject { ["idempotency_key"] = key, ["next_action"] = "query_send_status" });
        if (!ctx.Config.LegacyProfiles && ctx.AccountScope is { } account)
        {
            var configured = ctx.Config.Policy;
            long? global = configured.GlobalLimits.MaxDailyDeliveries;
            long? mailbox = configured.LimitsFor(draft.Sender).MaxDailyDeliveries;
            if (global is not null || mailbox is not null)
                MailboxBudget.Reserve(ctx.Config.StateHome, account, draft.Sender, key, hash, draft.Recipients,
                    global, mailbox, ctx.BypassPolicy);
        }

        JsonNode? result;
        try { result = await api.SendAsync(draft.Bytes, key, ctx.Cancellation); }
        catch (ApiFailure error) when (!ctx.Config.LegacyProfiles && LeaseSession.RequiresAcquisition(error.Code))
        {
            error.Details = LeaseSession.Requirement(draft.Sender, "write");
            throw;
        }
        try
        {
            // Acceptance is durable before stdout, and only this exact intent can release its key.
            state.RecordAccepted(hash, key, result);
        }
        catch (Exception error)
        {
            throw new CommandFailure("accepted_receipt_unavailable", "query_send_status",
                $"send accepted but local receipt unavailable: {error.Message}", new JsonObject { ["idempotency_key"] = key });
        }
        ctx.Output.Emit(result);
    }

    internal static OutboundDraft Prepare(string path)
    {
        try { return Archive.OutboundDraft(path); }
        catch (Exception error) when (error is IOException or InvalidOperationException or ArgumentException or UnauthorizedAccessException
            or System.Text.Json.JsonException or InvalidDataException)
        {
            throw new CommandFailure("invalid_draft", "fix_input", error.Message);
        }
    }

    private static async Task SemanticAsync(CommandContext ctx, MailApi api)
    {
        var intent = ctx.Line.Action;
        var ct = ctx.Cancellation;
        if (ctx.Config.LegacyProfiles && intent is ("enable" or "disable") && ctx.Active?.Name != "user")
            throw new CommandFailure("user_profile_required", "activate_profile", "semantic search changes require the user profile");
        var state = await api.SemanticStatusAsync(ct);
        if (intent == "status")
        {
            ctx.Output.Emit(state);
            return;
        }

        var enabled = intent == "enable";
        var generation = MailJson.Signed(state, "generation") ??
            throw new InvalidOperationException("semantic status is missing its consent generation");
        if (MailJson.String(state, "policy_id") != SemanticPolicy)
            throw new CommandFailure("semantic_policy_changed", "upgrade_client",
                "the semantic processing policy is not recognized; upgrade the client before changing consent");
        if (ctx.Config.LegacyProfiles && !ctx.BypassPolicy)
            await BrowserApproval.AuthorizeAsync("semantic.change", Consent(enabled, generation), ct, ctx.Output.Stderr.WriteLine);
        ctx.Output.Emit(await api.SetSemanticAsync(enabled, generation, SemanticPolicy, ct));
    }

    private static string Consent(bool enabled, long generation) => (enabled, generation, SemanticPolicy) switch
    {
        (true, var gen, var policy) =>
            $"Enable account-wide semantic search (consent generation {gen}, policy {policy}). OpenRouter forwards all active received and sent mail subjects, bounded body excerpts and semantic queries to VoyageAI's Voyage 4. This includes historical active mail and new mail while enabled. The fixed route does not permit training and disables response caching, but the upstream provider may retain inputs; this is not zero-data-retention. Re-enabling rebuilds all active mail embeddings.",
        (false, var gen, var policy) =>
            $"Disable account-wide semantic search (consent generation {gen}, policy {policy}). Stop new remote indexing and semantic-query requests; retain existing embeddings. Requests already sent cannot be recalled, and disabling cannot require upstream deletion of previously transferred inputs. Re-enabling later will send active mail again to OpenRouter and VoyageAI to rebuild the index.",
    };

    private static async Task SearchAsync(CommandContext ctx, MailApi api)
    {
        var line = ctx.Line;
        var ct = ctx.Cancellation;
        var mailbox = ctx.Config.LegacyProfiles ? null : SearchMailbox(line);
        if (mailbox is not null)
            ctx.Policy.Require(mailbox, MailboxAction.Read);
        var wait = line.Option("wait-seconds") is { } value
            ? ulong.Parse(value, System.Globalization.CultureInfo.InvariantCulture) : 900;
        if (wait is < 1 or > 86_400)
            throw new InvalidOperationException("wait-seconds must be 1..86400");
        var start = Stopwatch.GetTimestamp();
        var deadline = TimeSpan.FromSeconds(wait);
        var reply = line.Option("resume") is { } resume
            ? await ResumeAsync(line, api, resume, ct)
            : await api.SearchAsync(SearchRequest(line, mailbox), ct);
        string? active = null;
        while (reply is SearchReply.Running running)
        {
            var id = running.JobId;
            if (active is null)
            {
                if (line.Machine)
                    ctx.Output.Event("search_running", new JsonObject { ["job_id"] = id, ["next_action"] = "resume_search" });
                else
                    ctx.Output.Stderr.WriteLine($"amail: search job {id} running; polling (resume with `amail search --resume {id}`)");
                active = id;
            }
            else if (!string.Equals(active, id, StringComparison.Ordinal))
                throw new InvalidOperationException("search job id changed during polling");

            var remaining = deadline - Stopwatch.GetElapsedTime(start);
            if (remaining <= TimeSpan.Zero)
                throw new CommandFailure("search_running", "resume_search",
                    $"search job {id} still running; resume with `amail search --resume {id}`", new JsonObject { ["job_id"] = id });
            await Task.Delay(running.RetryAfter < remaining ? running.RetryAfter : remaining, ct);
            reply = await api.PollSearchJobAsync(id, ct);
        }

        var results = ((SearchReply.Complete)reply).Results;
        ctx.Output.EmitItems(results, "messages", "items");
        if (ctx.Output.MachineMode && MailJson.Array(results, "messages", "items") is { } items)
            ctx.Output.Event("search_complete", new JsonObject { ["result_count"] = items.Count });
    }

    private static Task<SearchReply> ResumeAsync(CommandLine line, MailApi api, string id, CancellationToken ct)
    {
        if (SearchFilters.Any(field => line.Option(field) is not null) || line.Values("meta").Any()
            || line.Has("regex") || line.Has("case-sensitive") || line.Has("read") || line.Has("unread")
            || line.Number("limit", 20) != 20)
            throw new InvalidOperationException("--resume cannot be combined with search filters");
        return api.PollSearchJobAsync(id, ct);
    }

    internal static JsonObject SearchRequest(CommandLine line, string? canonicalMailbox = null)
    {
        var limit = line.Number("limit", 20);
        ValidateLimit(limit);
        var json = new JsonObject { ["limit"] = limit, ["regex"] = line.Has("regex"), ["case_sensitive"] = line.Has("case-sensitive") };
        foreach (var field in SearchFilters)
            if (line.Option(field) is { } value)
                json[field] = field == "mailbox" ? canonicalMailbox ?? value : value;
        var metadata = Metadata(line.Values("meta"));
        if (metadata.Count > 0)
            json["metadata"] = metadata;
        if (line.Has("read"))
            json["read"] = true;
        if (line.Has("unread"))
            json["read"] = false;
        return json;
    }

    private static JsonObject Metadata(IEnumerable<string> parts)
    {
        var keys = new SortedDictionary<string, string>(StringComparer.Ordinal);
        foreach (var item in parts)
        {
            var separator = item.IndexOf('=');
            if (separator < 0)
                throw Invalid("--meta requires KEY=VALUE");
            if (separator == 0)
                throw Invalid("metadata key cannot be empty");
            if (!keys.TryAdd(item[..separator], item[(separator + 1)..]))
                throw Invalid("duplicate --meta key");
        }

        var json = new JsonObject();
        foreach (var (key, value) in keys)
            json[key] = value;
        return json;
    }

    private static async Task SyncAsync(CommandContext ctx, MailApi api)
    {
        var limit = ctx.Line.Number("limit", 20);
        ValidateLimit(limit);
        var cursor = ctx.Line.Option("cursor");
        var partial = ctx.Line.Option("out-dir");
        var output = partial is null ? null : ctx.Resolve(partial);
        if (output is not null)
            UnixPath.CreateDirectory(output);

        do
        {
            var page = await api.MessagesAsync(limit, cursor, ctx.Cancellation);
            if (output is not null && MailJson.Array(page, "messages", "items") is { } messages)
                foreach (var row in messages)
                    await SyncArchiveAsync(api, output, row, ctx.Cancellation);
            ctx.Output.EmitItems(page, "messages", "items");
            var next = MailJson.String(page, "next_cursor");
            if (next is not null && next == cursor)
                throw new InvalidOperationException("mail API repeated a pagination cursor");
            cursor = next;
        } while (ctx.Line.Has("all") && cursor is not null);
    }

    private static async Task SyncArchiveAsync(MailApi api, string output, JsonNode? row, CancellationToken ct)
    {
        var id = MailJson.String(row, "id") ?? throw new InvalidOperationException("message missing id");
        if (!id.All(c => char.IsAsciiLetterOrDigit(c) || c is '-' or '_'))
            throw new InvalidOperationException("unsafe message id");
        var path = Path.Combine(output, $"{id}.zip");
        var bytes = await api.ArchiveAsync(id, ct);
        if (!UnixPath.FileExists(path))
            WriteNew(path, bytes);
        else if (!UnixPath.NeedsNative(path))
        {
            var existing = await File.ReadAllBytesAsync(path, ct);
            if (!bytes.AsSpan().SequenceEqual(existing))
                throw new InvalidOperationException($"existing archive differs: {path}");
        }
        else
        {
            using var file = UnixPath.OpenRead(path);
            if (file.Length != bytes.Length)
                throw new InvalidOperationException($"existing archive differs: {path}");
            byte[] existing = GC.AllocateUninitializedArray<byte>(bytes.Length);
            if (await file.ReadAtLeastAsync(existing, existing.Length, false, ct) != bytes.Length ||
                !bytes.AsSpan().SequenceEqual(existing) || file.ReadByte() != -1)
                throw new InvalidOperationException($"existing archive differs: {path}");
        }
    }

    private static async Task ReadAsync(CommandContext ctx, MailApi api)
    {
        var id = ctx.Line.Positionals[0];
        var path = ctx.Resolve(ctx.Line.Option("out")!);
        var bytes = await api.ArchiveAsync(id, ctx.Cancellation);
        var unpack = ctx.Line.Has("unpack");
        if (unpack)
            Archive.Unpack(bytes, path);
        else
            WriteNew(path, bytes);
        ctx.Output.Emit(new JsonObject { ["id"] = id, ["path"] = CommandOutput.PathValue(path), ["unpacked"] = unpack });
    }

    internal static void WriteNew(string path, byte[] bytes)
    {
        if (UnixPath.Exists(path))
            throw new IOException($"refusing to overwrite {path}");
        var temporary = Path.ChangeExtension(path, $"amail-{Guid.NewGuid():D}.tmp");
        try
        {
            using (var stream = UnixPath.CreateFile(temporary))
            {
                stream.Write(bytes);
                stream.Flush(flushToDisk: true);
            }
            try { UnixPath.MoveFile(temporary, path); }
            catch (IOException) when (UnixPath.Exists(path))
            {
                throw new IOException($"refusing to overwrite {path}");
            }
            var parent = Path.GetDirectoryName(path);
            UnixPath.FlushDirectory(string.IsNullOrEmpty(parent) ? "." : parent);
        }
        finally
        {
            try { UnixPath.DeleteFile(temporary); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }

    private static void ValidateLimit(uint limit)
    {
        if (limit is < 1 or > 100)
            throw new InvalidOperationException("limit must be 1..100");
    }

    private static CommandFailure Invalid(string message) => new("invalid_input", "fix_input", message);
}
