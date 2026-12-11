using System.Collections.Concurrent;
using System.Net;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace Amail;

internal readonly record struct LeaseRequest(string Session, string Holds, string? InboundPolicy);

internal sealed class LeaseSession(
    RuntimeConfig config, string accountScope, string terminal,
    Func<CancellationToken, ValueTask<string>> accessToken)
{
    private static readonly TimeSpan HeartbeatInterval = TimeSpan.FromSeconds(15);
    private static readonly TimeSpan RequestTimeout = TimeSpan.FromSeconds(15);
    private static readonly ConcurrentDictionary<HolderKey, Holder> Holders = new();
    private static long nextScavenge;

    private readonly HolderKey key = new(config.StateHome, config.ApiBase, accountScope, HolderId(terminal));

    private readonly record struct HolderKey(string Home, string Origin, string Account, string Id);

    private sealed record MailboxLease(string Address, string Mode, string Generation, string Token, long ExpiresAt)
    {
        internal JsonObject ToJson() => new()
        {
            ["address"] = Address, ["mode"] = Mode, ["generation"] = Generation, ["expires_at"] = ExpiresAt,
        };
    }

    private sealed class Holder
    {
        internal readonly SemaphoreSlim Gate = new(1, 1);
        internal readonly Dictionary<string, MailboxLease> Mailboxes = new(StringComparer.OrdinalIgnoreCase);
        internal string? Token;
        internal bool SupportsInboundPolicy;
        internal long ExpiresAt;
        internal long LastUsed = Now();
    }

    internal async Task<LeaseRequest> RequestAsync(Func<string, bool> allowed,
        Func<string, MailboxParticipantFilter?> readFilter, string? requiredReadMailbox, CancellationToken ct = default)
    {
        var holder = GetHolder();
        await holder.Gate.WaitAsync(ct).ConfigureAwait(false);
        try
        {
            RequireKnownRead(holder, requiredReadMailbox);
            string token = await SessionAsync(holder, ct).ConfigureAwait(false);
            await RenewDueAsync(holder, allowed, ct).ConfigureAwait(false);
            RequireKnownRead(holder, requiredReadMailbox);
            var holds = new JsonObject();
            JsonObject? inbound = null;
            foreach (var lease in holder.Mailboxes.Values.OrderBy(lease => lease.Address, StringComparer.Ordinal))
            {
                if (!allowed(lease.Address))
                    continue;

                holds.Add(lease.Address, lease.Token);
                if (readFilter(lease.Address) is not { Restricts: true } filter)
                    continue;

                if (!holder.SupportsInboundPolicy)
                    throw new CommandFailure("inbound_policy_unavailable", "upgrade_server",
                        "the mail service must support sender-scoped mailbox policy");
                (inbound ??= new()).Add(lease.Address, new JsonObject
                {
                    ["default"] = filter.DefaultAllow ? "allow" : "forbid",
                    ["from"] = new JsonArray(filter.Exceptions.Select(address => (JsonNode?)JsonValue.Create(address)).ToArray()),
                });
            }
            return new(token, holds.ToJsonString(), inbound?.ToJsonString());
        }
        catch (CommandFailure error) when (requiredReadMailbox is { } address && RequiresAcquisition(error.Code))
        {
            throw new CommandFailure(error.Code, "acquire_mailbox", error.Message, Requirement(address, "read"));
        }
        finally { holder.Gate.Release(); }
    }

    private static void RequireKnownRead(Holder holder, string? address)
    {
        if (address is null || holder.Mailboxes.TryGetValue(address, out var lease) && lease.ExpiresAt > Now())
            return;
        throw new CommandFailure("mailbox_lease_required", "acquire_mailbox",
            $"acquire a read lease for {address} before searching it", Requirement(address, "read"));
    }

    internal static bool RequiresAcquisition(string code) =>
        code is "mailbox_lease_required" or "mailbox_lease_expired" or "lease_session_expired";

    internal static JsonObject Requirement(string address, string mode) => new() { ["address"] = address, ["mode"] = mode };

    internal async Task<JsonObject> StatusAsync(CancellationToken ct = default)
    {
        var known = new JsonArray();
        long observed = Now();
        if (Holders.TryGetValue(key, out var holder))
        {
            await holder.Gate.WaitAsync(ct).ConfigureAwait(false);
            try
            {
                observed = Now();
                if (holder.ExpiresAt > observed)
                    foreach (var lease in holder.Mailboxes.Values.OrderBy(lease => lease.Address, StringComparer.Ordinal))
                        if (lease.ExpiresAt > observed) known.Add((JsonNode)lease.ToJson());
            }
            finally { holder.Gate.Release(); }
        }
        return new JsonObject { ["schema"] = "amail.mailbox.status.v1", ["source"] = "local_daemon",
            ["observed_at"] = observed, ["leases"] = known };
    }

    internal async Task<JsonNode?> AcquireAsync(string address, string mode, CancellationToken ct = default)
    {
        if (mode is not ("read" or "write"))
            throw new CommandFailure("invalid_lease_mode", "fix_input", "lease mode must be read or write");

        var holder = GetHolder();
        await holder.Gate.WaitAsync(ct).ConfigureAwait(false);
        try
        {
            string session = await SessionAsync(holder, ct).ConfigureAwait(false);
            try
            {
                return await AcquireAsync(holder, session, address, mode, ct).ConfigureAwait(false);
            }
            catch (CommandFailure failure) when (failure.Code == "lease_session_expired")
            {
                // Explicit acquisition can recover an expired session; repairs never replay a data operation.
                holder.Token = null;
                string recovered = await SessionAsync(holder, ct).ConfigureAwait(false);
                return await AcquireAsync(holder, recovered, address, mode, ct).ConfigureAwait(false);
            }
        }
        finally { holder.Gate.Release(); }
    }

    private async Task<JsonNode?> AcquireAsync(Holder holder, string session, string address, string mode, CancellationToken ct)
    {
        var lease = ParseLease(await SendAsync("/v1/leases/acquire",
            new JsonObject { ["address"] = address, ["mode"] = mode }, session, ct).ConfigureAwait(false));
        if (!lease.Address.Equals(address, StringComparison.OrdinalIgnoreCase) || mode == "write" && lease.Mode != "write")
            throw InvalidResponse();
        holder.Mailboxes[lease.Address] = lease;
        return lease.ToJson();
    }

    internal async Task<JsonNode?> ReleaseAsync(string address, CancellationToken ct = default)
    {
        var holder = GetHolder();
        await holder.Gate.WaitAsync(ct).ConfigureAwait(false);
        try
        {
            if (holder.Token is not { } session || !holder.Mailboxes.TryGetValue(address, out var lease))
                return new JsonObject { ["released"] = false };

            var result = await ReleaseAsync(holder, session, lease, ct).ConfigureAwait(false);
            return result ?? new JsonObject { ["released"] = true };
        }
        finally { holder.Gate.Release(); }
    }

    private async Task<JsonNode?> ReleaseAsync(Holder holder, string session, MailboxLease lease, CancellationToken ct)
    {
        try
        {
            var reply = await SendAsync("/v1/leases/release", LeaseIdentity(lease), session, ct).ConfigureAwait(false);
            holder.Mailboxes.Remove(lease.Address);
            return reply;
        }
        catch (CommandFailure error) when (error.Code is "mailbox_lease_expired" or "lease_session_expired")
        {
            holder.Mailboxes.Remove(lease.Address);
            return null;
        }
    }

    internal async Task ReleaseAllAsync()
    {
        using var limit = new CancellationTokenSource(TimeSpan.FromSeconds(5));
        try
        {
            foreach (var (candidate, holder) in Holders)
            {
                if (candidate.Home == key.Home && candidate.Origin == key.Origin && candidate.Account == key.Account)
                    await ReleaseForLogoutAsync(holder, limit.Token).ConfigureAwait(false);
            }
        }
        catch (OperationCanceledException) when (limit.IsCancellationRequested)
        {
            // The server expires leases that an interrupted logout could not release.
        }
    }

    private async Task ReleaseForLogoutAsync(Holder holder, CancellationToken ct)
    {
        await holder.Gate.WaitAsync(ct).ConfigureAwait(false);
        try
        {
            if (holder.Token is not { } session) return;
            foreach (var lease in holder.Mailboxes.Values.ToArray())
            {
                try { await ReleaseAsync(holder, session, lease, ct).ConfigureAwait(false); }
                catch (Exception error) when (error is CommandFailure or IOException or HttpRequestException)
                { /* Exact lease expires on the server if release is unavailable. */ }
            }
        }
        finally
        {
            holder.Token = null;
            holder.Mailboxes.Clear();
            holder.Gate.Release();
        }
    }

    internal IAsyncDisposable BeginActivity(Func<string, bool> allowed) =>
        new Heartbeat(this, GetHolder(), allowed);

    private sealed class Heartbeat : IAsyncDisposable
    {
        private readonly CancellationTokenSource stop = new();
        private readonly Task run;

        internal Heartbeat(LeaseSession owner, Holder holder, Func<string, bool> allowed)
        {
            run = owner.RunHeartbeatAsync(holder, allowed, stop.Token);
        }

        public async ValueTask DisposeAsync()
        {
            stop.Cancel();
            try { await run.ConfigureAwait(false); }
            catch (OperationCanceledException) when (stop.IsCancellationRequested) { }
            finally { stop.Dispose(); }
        }
    }

    private async Task RunHeartbeatAsync(Holder holder, Func<string, bool> allowed, CancellationToken ct)
    {
        using var timer = new PeriodicTimer(HeartbeatInterval);
        while (await timer.WaitForNextTickAsync(ct).ConfigureAwait(false))
        {
            Interlocked.Exchange(ref holder.LastUsed, Now());
            await holder.Gate.WaitAsync(ct).ConfigureAwait(false);
            try { await RenewDueAsync(holder, allowed, ct).ConfigureAwait(false); }
            catch (Exception error) when (error is CommandFailure or IOException or HttpRequestException)
            {
                // Keep the exact token on an unknown outcome; a later heartbeat can retry it.
                // Mail still checks the current lease at the actual resource operation.
            }
            finally { holder.Gate.Release(); }
        }
    }

    private async Task RenewDueAsync(Holder holder, Func<string, bool> allowed, CancellationToken ct)
    {
        if (holder.Token is not { } session) return;
        long now = Now();
        foreach (var lease in holder.Mailboxes.Values.ToArray())
        {
            if (lease.ExpiresAt <= now)
                holder.Mailboxes.Remove(lease.Address);
            else if (lease.ExpiresAt <= now + 40 && allowed(lease.Address))
                await RenewAsync(holder, session, lease, ct).ConfigureAwait(false);
        }
    }

    private async Task RenewAsync(Holder holder, string session, MailboxLease lease, CancellationToken ct)
    {
        try
        {
            var renewed = ParseLease(await SendAsync("/v1/leases/renew", LeaseIdentity(lease), session, ct).ConfigureAwait(false));
            if (renewed.Token != lease.Token || renewed.Generation != lease.Generation
                || renewed.Address != lease.Address || renewed.Mode != lease.Mode)
                throw InvalidResponse();
            holder.Mailboxes[lease.Address] = renewed;
        }
        catch (CommandFailure error) when (error.Code == "mailbox_lease_expired")
        {
            holder.Mailboxes.Remove(lease.Address);
        }
        catch (CommandFailure error) when (error.Code == "lease_session_expired")
        {
            holder.Token = null;
            holder.Mailboxes.Clear();
            throw;
        }
    }

    private async Task<string> SessionAsync(Holder holder, CancellationToken ct)
    {
        if (holder.Token is { } existing && holder.ExpiresAt > Now() + 30)
            return existing;

        var reply = await SendAsync("/v1/lease-sessions",
            new JsonObject { ["holder_id"] = key.Id }, null, ct).ConfigureAwait(false);
        string token = RequiredToken(reply, "lease_session");
        long expiresAt = Lifetime(reply);
        if (holder.Token != token)
            holder.Mailboxes.Clear();
        holder.Token = token;
        holder.SupportsInboundPolicy = MailJson.Signed(reply, "inbound_policy") is 1;
        holder.ExpiresAt = expiresAt;
        return token;
    }

    private async Task<JsonNode?> SendAsync(string path, JsonObject payload, string? session, CancellationToken ct)
    {
        string bearer = await accessToken(ct).ConfigureAwait(false);
        using var request = new HttpRequestMessage(HttpMethod.Post, HttpAddress.Parse(config.ApiBase + path));
        request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearer);
        request.Headers.Add("x-amail-api-version", "2");
        if (session is not null) request.Headers.Add("x-amail-lease-session", session);
        request.Content = new StringContent(payload.ToJsonString(), Encoding.UTF8, "application/json");
        request.Content.Headers.ContentType!.CharSet = null;
        using var deadline = CancellationTokenSource.CreateLinkedTokenSource(ct);
        deadline.CancelAfter(RequestTimeout);
        try
        {
            using var response = await MailApi.SharedHttp.SendAsync(request,
                HttpCompletionOption.ResponseHeadersRead, deadline.Token).ConfigureAwait(false);
            await using var stream = await response.Content.ReadAsStreamAsync(deadline.Token).ConfigureAwait(false);
            var reply = await JsonNode.ParseAsync(stream, cancellationToken: deadline.Token).ConfigureAwait(false);
            if (!response.IsSuccessStatusCode)
                throw Rejected(response.StatusCode, reply, payload);
            return reply;
        }
        catch (JsonException)
        {
            throw InvalidResponse();
        }
        catch (Exception error) when (error is HttpRequestException or IOException
            || error is OperationCanceledException && !ct.IsCancellationRequested)
        {
            throw new CommandFailure("lease_transport_unknown", "retry_lease",
                "mailbox lease request outcome is unknown; inspect the lease before continuing");
        }
    }

    private Holder GetHolder()
    {
        long now = Now();
        var holder = Holders.GetOrAdd(key, static _ => new Holder());
        Interlocked.Exchange(ref holder.LastUsed, now);
        long next = Volatile.Read(ref nextScavenge);
        if (now >= next && Interlocked.CompareExchange(ref nextScavenge, now + 300, next) == next)
        {
            foreach (var candidate in Holders)
                if (Volatile.Read(ref candidate.Value.LastUsed) + 3600 < now)
                    Holders.TryRemove(candidate);
        }
        return holder;
    }

    private static string HolderId(string terminal) => MailJson.TryUuid(terminal, out var value)
        ? value.ToString("D") : throw new InvalidOperationException("invalid mailbox lease holder");

    private static MailboxLease ParseLease(JsonNode? response)
    {
        string? address = MailJson.String(response, "address"), mode = MailJson.String(response, "mode");
        string? generation = MailJson.String(response, "generation");
        if (address is null || mode is not ("read" or "write") || generation is null)
            throw InvalidResponse();
        return new(address, mode, generation, RequiredToken(response, "lease_token"), Lifetime(response));
    }

    private static JsonObject LeaseIdentity(MailboxLease lease) => new()
    {
        ["address"] = lease.Address, ["token"] = lease.Token,
    };

    private static string RequiredToken(JsonNode? response, string field) =>
        MailJson.String(response, field) is { } token && MailJson.TryUuid(token, out _) ? token : throw InvalidResponse();

    private static long Lifetime(JsonNode? response) =>
        MailJson.Signed(response, "expires_at") is { } expires && expires > 0 ? expires : throw InvalidResponse();

    private static long Now() => DateTimeOffset.UtcNow.ToUnixTimeSeconds();

    private static CommandFailure InvalidResponse() =>
        new("invalid_lease_response", "inspect_state", "Mail returned an invalid lease response");

    private static CommandFailure Rejected(HttpStatusCode status, JsonNode? response, JsonObject request)
    {
        string code = (MailJson.String(response, "code") ?? MailJson.String(response, "error")) switch
        {
            "mailbox_in_use" => "mailbox_in_use",
            "invalid_lease_mode" => "invalid_lease_mode",
            "mailbox_lease_expired" => "mailbox_lease_expired",
            "lease_session_expired" => "lease_session_expired",
            "lease_session_required" => "lease_session_required",
            _ => "lease_request_failed",
        };
        var details = new JsonObject { ["status"] = (int)status };
        if (MailJson.String(request, "address") is { } address) details["address"] = address;
        if (MailJson.String(request, "mode") is { } mode) details["mode"] = mode;
        var next = code switch
        {
            "invalid_lease_mode" => "fix_input",
            "mailbox_in_use" => "retry_later",
            _ => "inspect_state",
        };
        return new(code, next, $"Mail rejected the lease request: {code}", details);
    }
}
