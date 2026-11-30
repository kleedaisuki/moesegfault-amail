using System.Diagnostics;
using System.Net;
using System.Text.Json.Nodes;

namespace Amail;

internal static class BillingCommands
{
    private sealed record Session(
        string Id, string State, string? AuthorizationUrl, ulong? RetryAfterMs,
        string? UserCode, string? VerificationUri, string? VerificationUriComplete, ulong? ExpiresIn, ulong? Interval);

    internal static async Task RunAsync(CommandContext ctx, MailApi api)
    {
        var line = ctx.Line;
        var ct = ctx.Cancellation;
        var wait = line.Number("wait-seconds", 0);
        if (wait > 900)
            throw new InvalidOperationException("wait-seconds must be 0..900");

        switch (line.Action)
        {
            case "status":
                ctx.Output.Emit(await api.BillingStatusAsync(ct));
                break;
            case "manage":
                await CreateAsync(ctx, api, null, ReadKey(line.Option("idempotency-key")), wait);
                break;
            case "subscribe":
                var plan = line.Positionals[0];
                if (plan is not ("free" or "lite" or "plus"))
                    throw new CommandFailure("invalid_input", "fix_input", "invalid billing plan");
                await CreateAsync(ctx, api, plan, ReadKey(line.Option("idempotency-key")), wait);
                break;
            case "session":
                var id = CanonicalUuid(line.Positionals[0]);
                var session = ParseSession(await api.BillingSessionAsync(id, ct), id);
                await PollAsync(ctx, api, session, wait);
                break;
            default:
                throw new InvalidOperationException("unreachable billing command");
        }
    }

    private static Guid ReadKey(string? value) => value is null ? Guid.NewGuid() : CanonicalUuid(value);

    private static Guid CanonicalUuid(string raw) =>
        MailJson.TryUuid(raw, out var id) && id.ToString("D") == raw && raw[14] == '4' ? id
            : throw new CommandFailure("invalid_input", "fix_input", "expected a canonical UUID v4");

    private static async Task CreateAsync(CommandContext ctx, MailApi api, string? plan, Guid key, uint wait)
    {
        var line = ctx.Line;
        var output = ctx.Output;
        var device = line.Has("device-code");
        output.Emit(new JsonObject
        {
            ["idempotency_key"] = key.ToString("D"),
            ["next_action"] = "reuse_key_if_billing_session_creation_is_uncertain",
        });
        var body = new JsonObject { ["action"] = plan is null ? "manage" : "subscribe" };
        if (plan is not null)
            body["plan"] = plan;
        if (device)
            body["device_code"] = true;
        var response = await api.CreateBillingSessionAsync(body, key, ctx.Cancellation);
        Session current;
        try { current = ParseSession(response, null); }
        catch (InvalidOperationException)
        {
            throw new CommandFailure("billing_session_response_invalid", "reuse_billing_session_key",
                "Billing session response invalid; reuse the same creation key", new JsonObject { ["idempotency_key"] = key.ToString("D") });
        }

        var authorization = current.AuthorizationUrl is { } url ? AuthorizationUrl(url) : null;
        var pending = current.State == "pending";
        if (pending && authorization is null)
            throw new InvalidOperationException("pending billing session missing authorization URL");
        var navigation = device && pending ? DeviceNavigation(current) : authorization;
        Emit(output, current, authorization);
        output.Event("billing_session", new JsonObject
        {
            ["session_id"] = current.Id, ["state"] = current.State, ["next_action"] = "human_authorize_or_resume_billing_session",
        });
        if (!line.Has("no-browser") && pending && !LoopbackHttp.OpenBrowser(navigation!.AbsoluteUri))
            output.Event("billing_browser_unavailable", new JsonObject { ["next_action"] = "open_authorization_url_manually" });
        if (wait > 0)
            await PollAsync(ctx, api, current, wait);
    }

    private static async Task PollAsync(CommandContext ctx, MailApi api, Session current, uint wait)
    {
        var start = Stopwatch.GetTimestamp();
        var deadline = TimeSpan.FromSeconds(wait);
        var id = Guid.ParseExact(current.Id, "D");
        while (current.State == "pending")
        {
            var delay = TimeSpan.FromMilliseconds(Math.Clamp(current.RetryAfterMs ?? 1000, 500, 5000));
            if (deadline - Stopwatch.GetElapsedTime(start) < delay)
                break;
            await Task.Delay(delay, ctx.Cancellation);
            current = ParseSession(await api.BillingSessionAsync(id, ctx.Cancellation), id);
        }
        Emit(ctx.Output, current, null);
    }

    private static Session ParseSession(JsonNode? value, Guid? expected)
    {
        if (value is not JsonObject obj || MailJson.String(obj, "session_id") is not { } raw ||
            MailJson.String(obj, "state") is not ("pending" or "completed" or "cancelled" or "expired" or "failed"))
            throw new InvalidOperationException("invalid billing session response");
        var state = MailJson.String(obj, "state")!;
        if (!MailJson.TryUuid(raw, out var id))
            throw new InvalidOperationException("invalid billing session ID");
        if (id.ToString("D") != raw)
            throw new InvalidOperationException("noncanonical billing session ID");
        if (expected is not null && id != expected)
            throw new InvalidOperationException("billing session ID mismatch");
        return new Session(raw, state, Optional<string>(obj, "authorization_url"), OptionalNumber(obj, "retry_after_ms"),
            Optional<string>(obj, "user_code"), Optional<string>(obj, "verification_uri"),
            Optional<string>(obj, "verification_uri_complete"), OptionalNumber(obj, "expires_in"), OptionalNumber(obj, "interval"));
    }

    private static T? Optional<T>(JsonObject value, string field) where T : class
    {
        if (value[field] is not { } node)
            return null;
        if (node is JsonValue data && data.TryGetValue<T>(out var result))
            return result;
        throw new InvalidOperationException("invalid billing session response");
    }

    private static ulong? OptionalNumber(JsonObject value, string field)
    {
        if (value[field] is not { } node)
            return null;
        if (node is JsonValue data && data.TryGetValue<ulong>(out var result))
            return result;
        throw new InvalidOperationException("invalid billing session response");
    }

    private static void Emit(CommandOutput output, Session current, Uri? authorization)
    {
        var projection = new JsonObject
        {
            ["session_id"] = current.Id,
            ["state"] = current.State,
            ["next_action"] = current.State == "pending" ? "human_authorize_or_resume_billing_session" : "query_billing_status",
        };
        if (authorization is not null)
            projection["authorization_url"] = authorization.AbsoluteUri;
        if (current.UserCode is not null)
        {
            projection["user_code"] = current.UserCode;
            projection["verification_uri"] = current.VerificationUri;
            projection["verification_uri_complete"] = current.VerificationUriComplete;
            projection["expires_in"] = current.ExpiresIn is { } expires ? JsonValue.Create(expires) : null;
            projection["interval"] = current.Interval is { } interval ? JsonValue.Create(interval) : null;
            projection["confirmation"] = "Open the verification URI on your own device and enter this code. Review and confirm the actual plan and spending limits on Subscribe.";
        }
        output.Emit(projection);
    }

    private static Uri AuthorizationUrl(string value)
    {
        if (!Uri.TryCreate(value, UriKind.Absolute, out var url))
            throw new InvalidOperationException("invalid billing authorization URL");
        if (!SecureNavigation(url) || value.Contains('?') || value.Contains('#'))
            throw new InvalidOperationException("billing authorization URL must be credential-free HTTPS without query or fragment");
        return url;
    }

    private static bool SecureNavigation(Uri url) =>
        url.Scheme == Uri.UriSchemeHttps && url.Host.Length > 0 && url.UserInfo.Length == 0;

    private static Uri DeviceNavigation(Session state)
    {
        var code = state.UserCode ?? throw new InvalidOperationException("billing device response missing user code");
        if (state.ExpiresIn is null || state.Interval is null)
            throw new InvalidOperationException("billing device response missing timing");
        var route = AuthorizationUrl(state.VerificationUri ?? throw new InvalidOperationException("billing device response missing verification URI"));
        var full = state.VerificationUriComplete ?? throw new InvalidOperationException("billing device response missing complete verification URI");
        if (!Uri.TryCreate(full, UriKind.Absolute, out var url) || !SecureNavigation(url) || full.Contains('#')
            || !string.Equals(url.IdnHost, route.IdnHost, StringComparison.OrdinalIgnoreCase) || url.Port != route.Port
            || !string.Equals(url.AbsolutePath, route.AbsolutePath, StringComparison.Ordinal) || !BindsCode(url.Query, code))
            throw new InvalidOperationException("invalid billing device verification URI");
        return url;
    }

    private static bool BindsCode(string query, string code)
    {
        if (query.Length < 2)
            return false;
        var pairs = query[1..].Split('&', StringSplitOptions.RemoveEmptyEntries);
        if (pairs.Length != 1)
            return false;
        var field = pairs[0].Split('=', 2);
        return WebUtility.UrlDecode(field[0]) == "user_code" &&
            WebUtility.UrlDecode(field.Length == 2 ? field[1] : "") == code;
    }

}
