using System.Net.Http.Headers;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace Amail;

internal sealed class CloudProfileRegistration(bool durable, string profileId, string token, long expiresAt)
{
    internal bool Durable { get; } = durable;
    internal string ProfileId { get; } = profileId;
    internal string Token { get; } = token;
    internal long ExpiresAt { get; } = expiresAt;
}

internal sealed class ProfileSession(
    string home, string apiBase, string issuer, string clientId,
    Func<CancellationToken, ValueTask<string>> accessToken)
{
    private static readonly SemaphoreSlim enrollment = new(1, 1);

    private ActiveProfile? profile;
    private string? terminal;
    private string? cloud;

    internal string? AccountScope { get; private set; }
    internal (string Id, string Name)? LocalProfileScope =>
        profile is { } local ? (local.Id, local.Name) : null;

    internal ProfileStore OpenStore() => new(home, apiBase, issuer, clientId, AccountScope);

    internal void Install(string terminalId, ActiveProfile active)
    {
        terminal = terminalId;
        profile = active;
        cloud = null;
    }

    internal void SetAccount(string? subject) =>
        AccountScope = subject is null ? null : AccountIdentity(subject);

    private string AccountIdentity(string subject) => Convert.ToHexStringLower(
        SHA256.HashData(Encoding.UTF8.GetBytes(ProfileIdentity.Tuple(apiBase, issuer, clientId, subject))));

    internal void ValidateAccount(string subject)
    {
        if (AccountScope is { } expected && expected != AccountIdentity(subject))
            throw new CommandFailure("account_changed", "activate_profile",
                "the authenticated account changed during this operation; activate the intended profile and retry");
    }

    private (string Terminal, ActiveProfile Profile) Current() => profile is { } local && terminal is { } sessionTerminal
        ? (sessionTerminal, local) : throw new InvalidOperationException("no active daemon profile");

    internal async Task<string?> RequestSessionAsync(CancellationToken ct = default)
    {
        if (profile is null) return null;

        var (sessionTerminal, local) = Current();
        using (var store = OpenStore())
        {
            if (store.Active(sessionTerminal)?.Id != local.Id)
                throw new InvalidOperationException("profile_session_changed: the terminal no longer has this profile active");
        }
        return await TokenAsync(force: false, ct).ConfigureAwait(false);
    }

    internal async Task CreateCloudAsync(string name, bool durable, CancellationToken ct = default)
    {
        var token = await TokenAsync(force: false, ct).ConfigureAwait(false);
        await SendAsync(HttpMethod.Post, "/v1/profiles",
            new JsonObject { ["name"] = name, ["durable"] = durable }, token, ct).ConfigureAwait(false);
    }

    internal async Task ActivateCloudAsync(CancellationToken ct = default) =>
        _ = await TokenAsync(force: true, ct).ConfigureAwait(false);

    internal async Task<CloudProfileRegistration> DiscoverAsync(string name, string terminalId, CancellationToken ct = default)
    {
        var reply = await SendAsync(HttpMethod.Post, "/v1/profiles/activate", new JsonObject
        {
            ["name"] = name, ["terminal_id"] = terminalId
        }, null, ct).ConfigureAwait(false);
        var token = String(reply, "session_token", "cloud activation missing session capability");
        var list = await SendAsync(HttpMethod.Get, "/v1/profiles", null, token, ct).ConfigureAwait(false);
        var row = MailJson.Array(list, "profiles")?.OfType<JsonObject>()
            .FirstOrDefault(value => MailJson.String(value, "name") == name)
            ?? throw new InvalidOperationException("activated cloud profile not listed");

        return new CloudProfileRegistration(Durable(row), String(reply, "profile_id", "cloud profile identity missing"),
            token, Int64(reply, "expires_at", "cloud profile expiry missing"));
    }

    internal async Task<JsonNode?> ListCloudAsync(CancellationToken ct = default)
    {
        var token = await TokenAsync(force: false, ct).ConfigureAwait(false);
        return await SendAsync(HttpMethod.Get, "/v1/profiles", null, token, ct).ConfigureAwait(false);
    }

    internal async Task PrepareActivityAsync(bool localOnly, CancellationToken ct = default)
    {
        if (AccountScope is null) return;
        var (_, local) = Current();
        CloudProfileSession? cached;
        using (var store = OpenStore()) cached = store.CloudSession(local.Id);

        if (localOnly || cached is null || cached.ExpiresAt <= ProfileStore.Now() + 300)
            await TokenAsync(force: true, ct).ConfigureAwait(false);
    }

    internal async Task ReleaseCloudAsync(ActiveProfile local, CancellationToken ct = default)
    {
        CloudProfileSession? cached;
        using (var store = OpenStore()) cached = store.CloudSession(local.Id);
        if (cached is null) return;

        try
        {
            await SendAsync(HttpMethod.Post, "/v1/profiles/release", new JsonObject(), cached.Token, ct).ConfigureAwait(false);
        }
        catch (CommandFailure exception) when (exception.Code == "profile_session_expired")
        {
            // The server has already released this capability.
        }
    }

    internal async Task<JsonObject> AcquireAsync(string address, string mode, CancellationToken ct = default)
    {
        var (_, local) = Current();
        var token = await TokenAsync(force: false, ct).ConfigureAwait(false);
        var reply = await SendAsync(HttpMethod.Post, "/v1/leases/acquire", new JsonObject
        {
            ["address"] = address, ["mode"] = mode
        }, token, ct).ConfigureAwait(false);
        var leaseToken = String(reply, "lease_token", "cloud lease missing capability");
        var generation = String(reply, "generation", "cloud lease missing generation");
        var heldMode = String(reply, "mode", "cloud lease missing mode");
        using (var store = OpenStore()) store.SetLease(local.Id, address, leaseToken, generation, heldMode);

        var result = reply as JsonObject ?? throw new InvalidOperationException("invalid cloud lease");
        result.Remove("lease_token");
        return result;
    }

    internal async Task<JsonNode?> ReleaseMailboxAsync(string address, CancellationToken ct = default)
    {
        var (_, local) = Current();
        using var store = OpenStore();
        var lease = store.Lease(local.Id, address);
        if (lease is null)
        {
            await AcquireAsync(address, "read", ct).ConfigureAwait(false);
            lease = store.Lease(local.Id, address)
                ?? throw new InvalidOperationException("cloud mailbox capability was not persisted");
        }

        var token = await TokenAsync(force: false, ct).ConfigureAwait(false);
        var reply = await SendAsync(HttpMethod.Post, "/v1/leases/release", new JsonObject
        {
            ["address"] = address, ["token"] = lease.Token
        }, token, ct).ConfigureAwait(false);
        store.RemoveLease(local.Id, address);
        return reply;
    }

    private async Task<string> TokenAsync(bool force, CancellationToken ct)
    {
        var (sessionTerminal, local) = Current();
        if (!force && cloud is { } operationToken) return operationToken;
        await enrollment.WaitAsync(ct).ConfigureAwait(false);
        try
        {
            using var store = OpenStore();
            var cached = store.CloudSession(local.Id);
            if (!force && cached is not null && cached.ExpiresAt > ProfileStore.Now() + 300)
                return cloud = cached.Token;

            var reply = await SendAsync(HttpMethod.Post, "/v1/profiles/activate", new JsonObject
            {
                ["name"] = local.Name, ["terminal_id"] = sessionTerminal, ["session_token"] = cached?.Token
            }, null, ct).ConfigureAwait(false);
            var profileId = String(reply, "profile_id", "cloud activation missing profile identity");
            var token = String(reply, "session_token", "cloud activation missing session capability");
            var expires = Int64(reply, "expires_at", "cloud activation missing expiry");
            if (!MailJson.TryUuid(profileId, out _) || !MailJson.TryUuid(token, out _))
                throw new InvalidOperationException("invalid cloud profile identity");

            store.SetCloudSession(local.Id, profileId, token, expires);
            return cloud = token;
        }
        finally
        {
            enrollment.Release();
        }
    }

    private async Task<JsonNode?> SendAsync(HttpMethod method, string path, JsonObject? payload,
        string? session, CancellationToken ct)
    {
        var bearer = await accessToken(ct).ConfigureAwait(false);
        using var request = new HttpRequestMessage(method, HttpAddress.Parse(apiBase + path));
        request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearer);
        request.Headers.Add("x-amail-api-version", "2");
        if (session is not null) request.Headers.Add("x-amail-profile-session", session);
        if (payload is not null)
        {
            request.Content = new StringContent(payload.ToJsonString(), Encoding.UTF8, "application/json");
            request.Content.Headers.ContentType!.CharSet = null;
        }

        using var deadline = CancellationTokenSource.CreateLinkedTokenSource(ct);
        deadline.CancelAfter(TimeSpan.FromSeconds(30));
        using var response = await SendHttpAsync(request, deadline.Token, ct).ConfigureAwait(false);
        JsonNode? result;
        try
        {
            // Match the JSON error boundary separately from a transport ambiguity.
            await using var input = await response.Content.ReadAsStreamAsync(deadline.Token).ConfigureAwait(false);
            result = await JsonNode.ParseAsync(input, cancellationToken: deadline.Token).ConfigureAwait(false);
        }
        catch (Exception exception) when (exception is IOException or JsonException or HttpRequestException
            || exception is OperationCanceledException && !ct.IsCancellationRequested)
        {
            throw new InvalidOperationException("invalid cloud profile response", exception);
        }
        if (!response.IsSuccessStatusCode)
            throw RequestError(response, result);
        return result;
    }

    private static async Task<HttpResponseMessage> SendHttpAsync(HttpRequestMessage request, CancellationToken deadline,
        CancellationToken caller)
    {
        try
        {
            return await MailApi.SharedHttp.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, deadline)
                .ConfigureAwait(false);
        }
        catch (Exception exception) when (exception is HttpRequestException
            || exception is OperationCanceledException && !caller.IsCancellationRequested)
        {
            throw new CommandFailure("profile_transport_unknown", "inspect_state",
                "cloud profile request outcome is unknown; inspect state before retrying");
        }
    }

    private static CommandFailure RequestError(HttpResponseMessage response, JsonNode? reply)
    {
        var value = (reply as JsonObject) switch
        {
            { } obj when obj.ContainsKey("code") => MailJson.String(obj, "code"),
            { } obj => MailJson.String(obj, "error"),
            _ => null
        };
        var code = value switch
        {
            "profile_not_registered" or "profile_in_use" or "profile_session_expired"
                or "profile_exists_or_limit" or "mailbox_in_use" or "mailbox_lease_expired" => value,
            _ => "profile_request_failed"
        };
        return new CommandFailure(code, "inspect_state", $"cloud request rejected: {code}",
            new JsonObject { ["status"] = (int)response.StatusCode });
    }

    internal static bool Durable(JsonNode? row)
    {
        if (MailJson.Get(row, "durable") is not JsonValue value) return false;
        return value.TryGetValue<bool>(out var flag) ? flag
            : value.TryGetValue<long>(out var integer) && integer != 0;
    }

    private static string String(JsonNode? row, string field, string missing) =>
        MailJson.String(row, field) ?? throw new InvalidOperationException(missing);

    private static long Int64(JsonNode? row, string field, string missing) =>
        MailJson.Signed(row, field) ?? throw new InvalidOperationException(missing);
}
