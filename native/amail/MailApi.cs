using System.Diagnostics;
using System.Globalization;
using System.Net;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace Amail;

internal sealed class ApiFailure(
    HttpStatusCode status, string code, string? requestId, string operation, string message) : Exception(message)
{
    internal HttpStatusCode Status { get; } = status;
    internal string Code { get; } = code;
    internal string? RequestId { get; } = requestId;
    internal string Operation { get; } = operation;
    internal JsonObject? Details { get; set; }
}

internal abstract record SearchReply
{
    internal sealed record Complete(JsonNode Results) : SearchReply;
    internal sealed record Running(string JobId, TimeSpan RetryAfter) : SearchReply;
}

internal record struct MailHttpObservation(
    string Operation, string TraceId, string SpanId, int HttpStatus, int Bytes,
    string? Correlation, string Phase, string? ErrorKind, double DurationMilliseconds,
    long StartedAtMs, Uri? ResponseUrl, long? HeadersAtMs, string[]? TelemetryCapabilities);

internal static class MailJson
{
    internal static JsonNode? Get(JsonNode? value, string key) => value is JsonObject obj ? obj[key] : null;
    internal static string? String(JsonNode? value, string key) =>
        Get(value, key) is JsonValue json && json.TryGetValue<string>(out var result) ? result : null;
    internal static ulong? Unsigned(JsonNode? value, string key) =>
        Get(value, key) is JsonValue json && json.TryGetValue<ulong>(out var result) ? result : null;
    internal static long? Signed(JsonNode? value, string key) =>
        Get(value, key) is JsonValue json && json.TryGetValue<long>(out var result) ? result : null;
    internal static JsonArray? Array(JsonNode? value, params string[] keys)
    {
        foreach (var key in keys)
            if (Get(value, key) is JsonArray array)
                return array;
        return null;
    }

    internal static bool TryUuid(string? id, out Guid value)
    {
        value = default;
        return id?.Length switch
        {
            32 => Guid.TryParseExact(id, "N", out value),
            36 => Guid.TryParseExact(id, "D", out value),
            38 => Guid.TryParseExact(id, "B", out value),
            45 when id.StartsWith("urn:uuid:", StringComparison.Ordinal) => Guid.TryParseExact(id.AsSpan(9), "D", out value),
            _ => false,
        };
    }
}

internal sealed class MailApi(
    string origin,
    Func<CancellationToken, ValueTask<string>> accessToken,
    Func<CancellationToken, Task<string?>>? profileSession = null,
    Action<MailHttpObservation>? observe = null,
    Func<CancellationToken, Task<LeaseRequest>>? leaseSession = null)
{
    private static readonly TimeSpan Deadline = TimeSpan.FromSeconds(30);
    private static HttpClient? pool;
    internal static HttpClient SharedHttp => Volatile.Read(ref pool) ?? InitializeHttp();
    private const int ReservationLimit = 25 * 1024 * 1024;

    private static HttpClient InitializeHttp()
    {
        var candidate = IdentityHttp.Create(Deadline, allowRedirects: false);
        if (Interlocked.CompareExchange(ref pool, candidate, null) is not { } previous)
            return candidate;
        candidate.Dispose();
        return previous;
    }

    internal Task<JsonNode?> BillingStatusAsync(CancellationToken ct = default) =>
        JsonAsync(HttpMethod.Get, "/v1/billing", "billing.status", ct: ct);

    internal Task<JsonNode?> SemanticStatusAsync(CancellationToken ct = default) =>
        JsonAsync(HttpMethod.Get, "/v1/semantic", "semantic.status", ct: ct);

    internal Task<JsonNode?> SetSemanticAsync(bool enabled, long generation, string policyId, CancellationToken ct = default) =>
        JsonAsync(HttpMethod.Post, "/v1/semantic", "semantic.change",
            new JsonObject { ["enabled"] = enabled, ["expected_generation"] = generation, ["policy_id"] = policyId }, ct);

    internal async Task<JsonNode?> CreateBillingSessionAsync(JsonObject body, Guid key, CancellationToken ct = default)
    {
        var (_, bytes) = await ExecuteAsync(HttpMethod.Post, "/v1/billing/sessions", "billing.session.create", body,
            key: key.ToString("D"), ct: ct);
        return ParseJson(bytes, "invalid billing session response");
    }

    internal Task<JsonNode?> BillingSessionAsync(Guid id, CancellationToken ct = default) =>
        JsonAsync(HttpMethod.Get, $"/v1/billing/sessions/{id:D}", "billing.session.status", ct: ct);

    internal Task<JsonNode?> AddressesAsync(CancellationToken ct = default) =>
        JsonAsync(HttpMethod.Get, "/v1/addresses", "addresses.list", ct: ct);

    internal Task<JsonNode?> AddAddressAsync(string localPart, bool temporary = false, CancellationToken ct = default)
    {
        var body = new JsonObject { ["local_part"] = localPart };
        if (temporary)
            body["kind"] = "tmpaddr";
        return JsonAsync(HttpMethod.Post, "/v1/addresses", "addresses.add", body, ct);
    }

    internal Task<JsonNode?> DeleteAddressAsync(string address, CancellationToken ct = default) =>
        JsonAsync(HttpMethod.Delete, "/v1/addresses", "addresses.delete", new JsonObject { ["address"] = address }, ct);

    internal async Task<JsonNode?> MessagesAsync(uint limit, string? cursor, CancellationToken ct = default)
    {
        var path = Query("/v1/messages", limit, ("cursor", cursor));
        try
        {
            return await JsonAsync(HttpMethod.Get, path, "messages.list", ct: ct);
        }
        catch (ApiFailure failure) when (cursor is null && failure.Status == HttpStatusCode.Conflict && failure.Code == "search_job_stale")
        {
            await Task.Delay(TimeSpan.FromMilliseconds(100), ct);
            return await JsonAsync(HttpMethod.Get, path, "messages.list", ct: ct);
        }
    }

    internal async Task<SearchReply> SearchAsync(JsonNode request, CancellationToken ct = default)
    {
        try
        {
            var (status, bytes) = await ExecuteAsync(HttpMethod.Post, "/v1/messages/search", "messages.search", request, ct: ct);
            return ParseSearch(status, bytes);
        }
        catch (ApiFailure error) when (LeaseSession.RequiresAcquisition(error.Code)
            && MailJson.String(request, "mailbox") is { } mailbox)
        {
            error.Details = LeaseSession.Requirement(mailbox, "read");
            throw;
        }
    }

    internal async Task<SearchReply> PollSearchJobAsync(string id, CancellationToken ct = default)
    {
        if (!MailJson.TryUuid(id, out _))
            throw new InvalidOperationException("search job id must be a UUID");
        var (status, bytes) = await ExecuteAsync(HttpMethod.Get, $"/v1/messages/search/jobs/{Encode(id)}", "messages.search.poll", ct: ct);
        return ParseSearch(status, bytes);
    }

    private static SearchReply ParseSearch(HttpStatusCode status, byte[] bytes)
    {
        var body = ParseJson(bytes, "invalid search response JSON");
        if (status == HttpStatusCode.OK)
        {
            if (MailJson.Array(body, "messages") is null)
                throw new InvalidOperationException("completed search response missing messages");
            return new SearchReply.Complete(body!);
        }
        if (status != HttpStatusCode.Accepted)
            throw new InvalidOperationException($"unexpected successful search HTTP status {StatusText(status)}");
        var id = MailJson.String(body, "job_id") ?? throw new InvalidOperationException("accepted search response missing job_id");
        if (!MailJson.TryUuid(id, out _) || MailJson.String(body, "state") != "running")
            throw new InvalidOperationException("invalid running search job response");
        return new SearchReply.Running(id, TimeSpan.FromMilliseconds(Math.Clamp(MailJson.Unsigned(body, "retry_after_ms") ?? 500, 100, 5000)));
    }

    internal Task<JsonNode?> MessageAsync(string id, CancellationToken ct = default) =>
        JsonAsync(HttpMethod.Get, $"/v1/messages/{Encode(id)}", "messages.get", ct: ct);

    internal Task<JsonNode?> SendStatusAsync(string id, CancellationToken ct = default)
    {
        if (!MailJson.TryUuid(id, out _))
            throw new CommandFailure("invalid_input", "fix_input", "idempotency key must be a UUID");
        return JsonAsync(HttpMethod.Get, $"/v1/sends/{Encode(id)}", "sends.get", ct: ct);
    }

    internal Task<JsonNode?> SendingStatusAsync(CancellationToken ct = default) =>
        JsonAsync(HttpMethod.Get, "/v1/sending/status", "sending.status", ct: ct);

    internal Task<JsonNode?> OutcomesAsync(string id, CancellationToken ct = default) =>
        JsonAsync(HttpMethod.Get, $"/v1/messages/{Encode(id)}/outcomes", "messages.outcomes", ct: ct);

    internal Task<JsonNode?> EventsAsync(string? message, string? kind, string? since, uint limit, string? cursor, CancellationToken ct = default)
    {
        if (limit is < 1 or > 100)
            throw new CommandFailure("invalid_input", "fix_input", "limit must be 1..100");
        var path = Query("/v1/events", limit, ("message_id", message), ("kind", kind), ("since", since), ("cursor", cursor));
        return JsonAsync(HttpMethod.Get, path, "events.list", ct: ct);
    }

    internal async Task<byte[]> ArchiveAsync(string id, CancellationToken ct = default)
    {
        var (_, bytes) = await ExecuteAsync(HttpMethod.Get, $"/v1/messages/{Encode(id)}/archive", "messages.archive", ct: ct);
        return bytes;
    }

    internal Task<JsonNode?> MarkAsync(string id, bool read, CancellationToken ct = default) =>
        JsonAsync(HttpMethod.Patch, $"/v1/messages/{Encode(id)}", "messages.mark", new JsonObject { ["read"] = read }, ct);

    internal Task<JsonNode?> DeleteAsync(string id, CancellationToken ct = default) =>
        JsonAsync(HttpMethod.Delete, $"/v1/messages/{Encode(id)}", "messages.delete", ct: ct);

    internal async Task<JsonNode?> SendAsync(byte[] bytes, string key, CancellationToken ct = default)
    {
        var (_, response) = await ExecuteAsync(HttpMethod.Post, "/v1/messages/send", "messages.send", zip: bytes, key: key, ct: ct);
        var result = TryParseJson(response);
        if (!MailJson.TryUuid(MailJson.String(result, "id"), out _))
            throw new CommandFailure("invalid_send_response", "query_send_status", "invalid send response", new JsonObject { ["idempotency_key"] = key });
        return result;
    }

    private async Task<JsonNode?> JsonAsync(HttpMethod method, string path, string operation, JsonNode? body = null, CancellationToken ct = default)
    {
        var (_, bytes) = await ExecuteAsync(method, path, operation, body, ct: ct);
        if (bytes.Length == 0)
            return new JsonObject { ["ok"] = true };
        return ParseJson(bytes, operation == "addresses.add" ? "mail API addresses.add response invalid: kind=json" : $"invalid JSON response for {operation}");
    }

    private async Task<(HttpStatusCode Status, byte[] Bytes)> ExecuteAsync(
        HttpMethod method, string path, string operation, JsonNode? json = null, byte[]? zip = null,
        string? key = null, CancellationToken ct = default)
    {
        var clock = Stopwatch.StartNew();
        var startedAt = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var trace = ActivityTraceId.CreateRandom().ToHexString();
        var span = ActivitySpanId.CreateRandom().ToHexString();
        var authorization = await AuthorizeAsync((phase, kind) => Record(0, 0, null, phase, kind, null, null), ct);
        var session = profileSession is null ? null : await profileSession(ct);
        LeaseRequest? lease = leaseSession is null ? null : await leaseSession(ct);
        using var request = new HttpRequestMessage(method, HttpAddress.Parse(origin + path));
        request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", authorization);
        request.Headers.Add("x-amail-api-version", "2");
        request.Headers.Add("traceparent", $"00-{trace}-{span}-01");
        if (session is not null)
            request.Headers.Add("x-amail-profile-session", session);
        if (lease is { } held)
        {
            request.Headers.Add("x-amail-lease-session", held.Session);
            request.Headers.TryAddWithoutValidation("x-amail-lease-holds", held.Holds);
            if (held.InboundPolicy is { } policy)
                request.Headers.TryAddWithoutValidation("x-amail-inbound-policy", policy);
        }
        if (key is not null)
            request.Headers.Add("Idempotency-Key", key);
        request.Content = CreateContent(json, zip);
        // HttpClient's timeout ends at the headers with ResponseHeadersRead.
        using var timer = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timer.CancelAfter(Deadline);
        HttpResponseMessage response;
        try
        {
            response = await SharedHttp.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, timer.Token);
        }
        catch (Exception error) when (IsTransport(error, ct))
        {
            var kind = TransportKind(error);
            Record(0, 0, null, "transport", kind, null, null);
            throw new CommandFailure("transport_failed", NextAction(operation),
                $"mail API {operation} transport failed: kind={kind}", new JsonObject { ["operation"] = operation, ["kind"] = kind });
        }

        using (response)
        {
            var headersAt = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
            var status = response.StatusCode;
            var correlation = Correlation(response.Headers);
            byte[] bytes;
            try
            {
                bytes = await ReadBodyAsync(response.Content, timer.Token);
            }
            catch (Exception error) when (IsTransport(error, ct))
            {
                var kind = TransportKind(error);
                Record((int)status, 0, correlation, "response_body", kind, response, headersAt);
                throw new CommandFailure("response_incomplete", NextAction(operation),
                    $"mail API {operation} body read failed: kind={kind}", new JsonObject { ["operation"] = operation });
            }

            Record((int)status, bytes.Length, correlation, "complete", null, response, headersAt);
            if (!response.IsSuccessStatusCode)
                throw HttpFailure(operation, status, correlation, response.Headers, bytes);
            return (status, bytes);
        }

        void Record(int status, int bytes, string? correlation, string phase, string? kind, HttpResponseMessage? observedResponse,
            long? headersAt)
        {
            if (observe is null)
                return;
            var capabilities = observedResponse?.Headers.NonValidated.TryGetValues("x-amail-telemetry", out var values) == true
                ? values.ToArray() : null;
            observe(new MailHttpObservation(operation, trace, span, status, bytes, correlation, phase, kind,
                clock.Elapsed.TotalMilliseconds, startedAt, observedResponse?.RequestMessage?.RequestUri, headersAt, capabilities));
        }
    }

    private async ValueTask<string> AuthorizeAsync(Action<string, string> record, CancellationToken ct)
    {
        try
        {
            return await accessToken(ct);
        }
        catch (Exception error) when (!(error is OperationCanceledException && ct.IsCancellationRequested))
        {
            record("auth", "credential_unavailable");
            if (error is CommandFailure { Code: "account_changed" })
                throw;
            throw new CommandFailure("credential_unavailable", "login", error.Message);
        }
    }

    private static HttpContent? CreateContent(JsonNode? json, byte[]? zip)
    {
        if (zip is not null)
        {
            var content = new ByteArrayContent(zip);
            content.Headers.ContentType = new MediaTypeHeaderValue("application/zip");
            return content;
        }
        if (json is null)
            return null;
        var result = new ByteArrayContent(Encoding.UTF8.GetBytes(json.ToJsonString()));
        result.Headers.ContentType = new MediaTypeHeaderValue("application/json");
        return result;
    }

    private static async Task<byte[]> ReadBodyAsync(HttpContent content, CancellationToken ct)
    {
        await using var stream = await content.ReadAsStreamAsync(ct);
        if (content.Headers.ContentLength is >= 0 and <= ReservationLimit)
        {
            var bytes = GC.AllocateUninitializedArray<byte>((int)content.Headers.ContentLength.Value);
            await stream.ReadExactlyAsync(bytes, ct);
            return bytes;
        }
        using var buffer = new MemoryStream((int)Math.Clamp(content.Headers.ContentLength ?? 0, 0, ReservationLimit));
        await stream.CopyToAsync(buffer, ct);
        return buffer.ToArray();
    }

    private static string NextAction(string operation) => operation switch
    {
        "messages.send" => "query_send_status",
        "semantic.change" => "inspect_semantic_status",
        "billing.session.create" => "reuse_billing_session_key",
        _ => "retry_later",
    };

    private static bool IsTransport(Exception error, CancellationToken ct) =>
        error is HttpRequestException or IOException || error is OperationCanceledException && !ct.IsCancellationRequested;

    private static string TransportKind(Exception error) => error switch
    {
        OperationCanceledException => "timeout",
        HttpRequestException { HttpRequestError: HttpRequestError.ConnectionError or HttpRequestError.NameResolutionError or HttpRequestError.SecureConnectionError } => "connect",
        HttpRequestException { HttpRequestError: HttpRequestError.ResponseEnded } or IOException => "body",
        HttpRequestException { HttpRequestError: HttpRequestError.InvalidResponse } => "decode",
        HttpRequestException => "request",
        _ => "other",
    };

    private static ApiFailure HttpFailure(string operation, HttpStatusCode status, string? requestId, HttpResponseHeaders headers, byte[] bytes)
    {
        var problem = TryParseJson(bytes);
        var codeField = problem is JsonObject obj && obj.ContainsKey("code") ? "code" : "error_code";
        var code = MailJson.String(problem, codeField) ?? "http_error";
        code = operation switch
        {
            "addresses.add" => AddressCodes.Contains(code) ? code : "http_error",
            "semantic.status" or "semantic.change" => AddressCodes.Contains(code) || SemanticCodes.Contains(code) ? code : "http_error",
            _ => code,
        };
        var message = $"mail API {operation} failed: HTTP {StatusText(status)}, code={code}, correlation_id={requestId ?? "none"}";
        if (operation == "addresses.add")
        {
            if (CanonicalHeader(headers, "x-amail-request-id") is not null && AddressDiagnostic(headers) is { } diag)
                message += $", diag={diag}";
            if ((int)status is >= 500 and < 600)
            {
                var cf = SingleHeader(headers, "cf-error-type");
                message += $", cf_error={(cf is "1101" or "1102" ? cf : headers.Contains("cf-error-type") ? "other" : "absent")}";
            }
        }
        return new ApiFailure(status, code, requestId, operation, message);
    }

    private static string StatusText(HttpStatusCode status)
    {
        using var response = new HttpResponseMessage(status);
        return $"{(int)status} {response.ReasonPhrase ?? "<unknown status code>"}";
    }

    private static string? SingleHeader(HttpHeaders headers, string name)
    {
        if (!headers.NonValidated.TryGetValues(name, out var values))
            return null;
        var enumerator = values.GetEnumerator();
        if (!enumerator.MoveNext())
            return null;
        var value = enumerator.Current;
        return enumerator.MoveNext() ? null : value;
    }

    private static string? CanonicalHeader(HttpHeaders headers, string name)
    {
        var raw = SingleHeader(headers, name);
        return Guid.TryParseExact(raw, "D", out var id) && id.ToString("D") == raw ? raw : null;
    }

    private static string? Correlation(HttpHeaders headers) =>
        CanonicalHeader(headers, headers.Contains("x-amail-request-id") ? "x-amail-request-id" : "x-moesegfault-correlation-id");

    private static string? AddressDiagnostic(HttpHeaders headers)
    {
        var value = SingleHeader(headers, "x-amail-address-diag");
        var parts = value?.Split(':');
        return parts is ["v1", var phase, var kind, var status, var code]
            && AddressPhases.Contains(phase)
            && kind is "none" or "request" or "http" or "provider" or "decode" or "d1" or "state"
            && CanonicalNumber(status, 100, 599) && CanonicalNumber(code, 1000, 999_999) ? value : null;
    }

    private static bool CanonicalNumber(string value, uint min, uint max) =>
        value == "0" || (value.Length > 0 && value[0] != '0' &&
        uint.TryParse(value, NumberStyles.None, CultureInfo.InvariantCulture, out var number) && number >= min && number <= max);

    private static string Encode(string value) => Uri.EscapeDataString(value).Replace("~", "%7E", StringComparison.Ordinal)
        .Replace("%20", "+", StringComparison.Ordinal).Replace("%2A", "*", StringComparison.Ordinal);
    private static string Query(string path, uint limit, params (string Name, string? Value)[] pairs)
    {
        var result = new StringBuilder(path).Append("?limit=").Append(limit.ToString(CultureInfo.InvariantCulture));
        foreach (var (name, value) in pairs)
            if (value is not null)
                result.Append('&').Append(name).Append('=').Append(Encode(value));
        return result.ToString();
    }

    private static JsonNode? ParseJson(byte[] bytes, string message)
    {
        try { return JsonNode.Parse(bytes); }
        catch (JsonException) { throw new InvalidOperationException(message); }
    }

    private static JsonNode? TryParseJson(byte[] bytes)
    {
        try { return JsonNode.Parse(bytes); }
        catch (JsonException) { return null; }
    }

    private static readonly HashSet<string> AddressPhases =
    [
        "input", "d1_lookup", "d1_allocate", "d1_claim", "routing_list", "routing_create",
        "d1_activate", "d1_readback", "response_encode", "success",
    ];

    private static readonly HashSet<string> AddressCodes =
    [
        "service_unavailable", "not_found", "routing_unavailable", "unauthorized", "forbidden",
        "address_provision_unknown", "invalid_json", "address_deleting", "address_limit", "address_retired",
        "address_state_changed", "address_unavailable", "capacity_exhausted", "reserved_or_invalid_name",
        "user_profile_required", "profile_session_required", "profile_session_expired", "profile_in_use",
        "profile_not_registered", "profile_exists_or_limit", "invalid_profile", "invalid_lease",
        "invalid_lease_mode", "mailbox_in_use", "mailbox_lease_required", "mailbox_lease_expired",
        "mailbox_generation_expired", "invalid_address_kind", "tmpaddr_limit", "tmpaddr_unconfigured", "address_expired",
    ];

    private static readonly HashSet<string> SemanticCodes =
    ["semantic_policy_changed", "semantic_state_changed", "semantic_disabled", "invalid_semantic_preference"];
}
