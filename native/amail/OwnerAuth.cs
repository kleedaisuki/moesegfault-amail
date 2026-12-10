using System.Diagnostics;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;

namespace Amail;

internal sealed class OwnerAuth(RuntimeConfig config, Action<string>? rawOutput = null,
    Action<string, JsonNode?>? eventOutput = null, CancellationToken cancellation = default,
    Action<string>? rawError = null, Action<string>? validateAccount = null)
{
    private const string DeviceGrant = "urn:ietf:params:oauth:grant-type:device_code";
    private const string Scope = "openid profile offline_access";
    private const string CorrelationHeader = "x-moesegfault-correlation-id";
    private static readonly TimeSpan HttpTimeout = TimeSpan.FromSeconds(20);
    // The OS lock fences other processes. Do not then block the daemon's async workers on each other.
    private static readonly SemaphoreSlim Updates = new(1, 1);
    private readonly CredentialVault vault = new(config);

    internal ValueTask<OwnerTokens?> StatusAsync()
    {
        config.RequireOAuth();
        return vault.ReadAsync();
    }

    internal async ValueTask<OwnerTokens> LoadAsync() =>
        await StatusAsync() ?? throw new IOException("not logged in; run `amail login`");

    internal async Task<string> LoginAsync(bool deviceCode, bool noBrowser)
    {
        try
        {
            vault.CheckConfiguredKey();
            return await (deviceCode ? DeviceAsync(noBrowser) : BrowserAsync(noBrowser));
        }
        catch (CommandFailure) { throw; }
        catch (OperationCanceledException) when (deviceCode && cancellation.IsCancellationRequested)
        {
            throw new CommandFailure("authorization_cancelled", "stop", "device login cancelled: initiating terminal disconnected");
        }
        catch (Exception error) { throw new CommandFailure("authentication_failed", "login", error.Message); }
    }

    internal async ValueTask<string> AccessTokenAsync(CancellationToken cancellation = default)
    {
        var span = OperationJournal.Start(JournalPhase.AccessToken);
        bool ok = false;
        try
        {
            await Updates.WaitAsync(cancellation);
            try
            {
                var token = await AcquireAsync(cancellation);
                ok = true;
                return token;
            }
            finally { Updates.Release(); }
        }
        finally { span.Finish(ok); }
    }

    private async ValueTask<string> AcquireAsync(CancellationToken cancellation)
    {
        config.RequireOAuth();
        using var owner = vault.Lock();
        using var db = vault.RefreshDb();
        if (vault.ReadRefreshMarker(db))
        {
            await vault.ClearAsync();
            vault.WriteRefreshMarker(db, false);
            throw new IOException("previous refresh outcome unknown; local session cleared to prevent token-family replay");
        }
        OwnerTokens old = await LoadAsync();
        validateAccount?.Invoke(old.Subject);
        if (old.ExpiresAt > Now() + 60)
            return old.AccessToken;
        string refresh = old.RefreshToken ?? throw new IOException("session expired; run `amail login`");
        using var http = IdentityHttp.Create(HttpTimeout);
        Discovery discovery = await DiscoverAsync(http, cancellation);
        vault.WriteRefreshMarker(db, true);
        TokenReply reply;
        try
        {
            reply = await JsonAsync(http, Post(discovery.TokenEndpoint, ("grant_type", "refresh_token"),
                ("client_id", config.ClientId), ("refresh_token", refresh)),
                AuthHttpJson.Default.TokenReply, JournalPhase.TokenRefresh, cancellation);
        }
        catch (Exception error)
        {
            await vault.ClearAsync();
            vault.WriteRefreshMarker(db, false);
            throw new IOException("refresh outcome unknown; local session cleared to prevent replay", error);
        }
        RequireBearer(reply, "unexpected refreshed token type");
        var current = new OwnerTokens(reply.AccessToken, reply.RefreshToken, old.IdToken,
            AddSaturating(Now(), reply.ExpiresIn), old.Subject);
        await vault.SaveAsync(current);
        vault.WriteRefreshMarker(db, false);
        validateAccount?.Invoke(current.Subject);
        return current.AccessToken;
    }

    internal async Task LogoutAsync()
    {
        await Updates.WaitAsync();
        try { await ClearSessionAsync(); }
        finally { Updates.Release(); }
    }

    private async Task ClearSessionAsync()
    {
        config.RequireOAuth();
        using var owner = vault.Lock();
        try
        {
            if ((await LoadAsync()).RefreshToken is { } refresh)
            {
                using var http = IdentityHttp.Create(TimeSpan.FromSeconds(8));
                var discovery = await DiscoverAsync(http, CancellationToken.None);
                if (discovery.RevocationEndpoint is { } endpoint)
                    await RevokeAsync(http, endpoint, refresh);
            }
        }
        catch (Exception) { /* Remote revocation is best effort; local deletion is still mandatory. */ }
        await vault.ClearAsync();
    }

    private async Task RevokeAsync(HttpClient http, string endpoint, string refresh)
    {
        var span = OperationJournal.Start(JournalPhase.Revocation);
        bool ok = false;
        int? status = null;
        string? failure = null;
        try
        {
            using var request = Post(endpoint, ("token", refresh), ("token_type_hint", "refresh_token"),
                ("client_id", config.ClientId));
            using var response = await http.SendAsync(request, HttpCompletionOption.ResponseHeadersRead);
            status = (int)response.StatusCode;
            ok = response.IsSuccessStatusCode;
            if (!ok) failure = "http_status";
        }
        catch (Exception error) { failure = OperationJournal.DependencyCode(error); throw; }
        finally { span.Finish(ok, status, failure); }
    }

    private async Task<string> DeviceAsync(bool noBrowser)
    {
        config.RequireOAuth();
        using HttpClient http = IdentityHttp.Create(HttpTimeout);
        Discovery discovery = await DiscoverAsync(http, cancellation);
        if (!discovery.GrantTypes.Contains(DeviceGrant, StringComparer.Ordinal))
            throw new IOException("Identity does not advertise device authorization");
        string endpoint = discovery.DeviceEndpoint ?? throw new IOException("Identity discovery missing device authorization endpoint");
        RequireHttps(endpoint, "insecure device authorization endpoint");
        DeviceStart start = (await DeviceRequestAsync(http,
            Post(endpoint, ("client_id", config.ClientId), ("scope", Scope)),
            AuthHttpJson.Default.DeviceStart, cancellation)).Required();
        long issued = Stopwatch.GetTimestamp();
        TimeSpan lifetime = TimeSpan.FromSeconds(start.ExpiresIn);
        Uri verification = RequireHttps(start.VerificationUri, "insecure device verification URI");
        Uri? complete = start.VerificationUriComplete is { } raw
            ? RequireHttps(raw, "insecure device verification URI") : null;

        Out(new JsonObject
        {
            ["user_code"] = start.UserCode, ["verification_uri"] = verification.AbsoluteUri,
            ["verification_uri_complete"] = complete?.AbsoluteUri, ["expires_in"] = start.ExpiresIn,
            ["interval"] = start.Interval,
            ["instruction"] = "Compare the code and application name with this login attempt. Only approve a code from your own terminal; opening the link does not approve it.",
            ["next_action"] = "compare_code_and_application_then_approve_in_browser",
        }.ToJsonString());
        if (eventOutput is null)
            Err("Open the verification page and compare the code and application name with this login attempt. Only approve a code from your own terminal; opening the link does not approve it.");
        if (!noBrowser && !LoopbackHttp.OpenBrowser((complete ?? verification).AbsoluteUri))
        {
            if (eventOutput is not null)
                eventOutput("device_browser_unavailable", new JsonObject
                { ["next_action"] = "open_verification_uri_manually" });
            else Err("System browser unavailable; open the verification URI on another device.");
        }
        ulong interval = start.Interval;
        while (true)
        {
            TimeSpan remaining = lifetime - Stopwatch.GetElapsedTime(issued);
            await DelayAsync(MinDelay(interval, remaining), cancellation);
            remaining = lifetime - Stopwatch.GetElapsedTime(issued);
            if (remaining <= TimeSpan.Zero)
                throw new IOException("device login expired; start a new login attempt");
            cancellation.ThrowIfCancellationRequested();
            using var poll = CancellationTokenSource.CreateLinkedTokenSource(cancellation);
            poll.CancelAfter(remaining < HttpTimeout ? remaining : HttpTimeout);
            DeviceReply<TokenReply> result;
            try
            {
                result = await DeviceRequestAsync(http, Post(discovery.TokenEndpoint,
                    ("client_id", config.ClientId), ("grant_type", DeviceGrant), ("device_code", start.DeviceCode)),
                    AuthHttpJson.Default.TokenReply, poll.Token);
            }
            catch (OperationCanceledException) when (!cancellation.IsCancellationRequested)
            {
                ulong minimum = Math.Max(interval, 1ul);
                interval = AddSaturating(minimum, minimum);
                continue;
            }
            if (result.Error?.Code == "authorization_pending")
                continue;
            if (result.Error?.Code == "slow_down")
            {
                interval = AddSaturating(interval, 5);
                continue;
            }
            return await CompleteLoginAsync(http, discovery, result.Required(), null, cancellation);
        }
    }

    private static TimeSpan MinDelay(ulong seconds, TimeSpan limit)
    {
        if (limit <= TimeSpan.Zero) return TimeSpan.Zero;
        return seconds < limit.TotalSeconds ? TimeSpan.FromSeconds(seconds) : limit;
    }

    private static async Task DelayAsync(TimeSpan delay, CancellationToken cancellation)
    {
        cancellation.ThrowIfCancellationRequested();
        long started = Stopwatch.GetTimestamp();
        TimeSpan remaining = delay;
        while (remaining > TimeSpan.Zero)
        {
            // Timer granularity can wake early; the monotonic clock owns the polling deadline.
            double milliseconds = Math.Ceiling(Math.Min(remaining.TotalMilliseconds, TimeSpan.FromDays(1).TotalMilliseconds));
            await Task.Delay(TimeSpan.FromMilliseconds(milliseconds), cancellation);
            remaining = delay - Stopwatch.GetElapsedTime(started);
        }
    }

    private async Task<string> BrowserAsync(bool noBrowser)
    {
        config.RequireCallback();
        using HttpClient http = IdentityHttp.Create(HttpTimeout);
        Discovery discovery = await DiscoverAsync(http, CancellationToken.None);
        if (!discovery.ChallengeMethods.Contains("S256", StringComparer.Ordinal))
            throw new IOException("Identity does not advertise S256 PKCE");
        if (!discovery.IssuerBinding)
            throw new IOException("Identity must advertise authorization-response issuer");

        var redirect = new UriBuilder(HttpAddress.Parse(config.RedirectUri));
        var listener = new TcpListener(IPAddress.Loopback, redirect.Port < 0 ? 0 : redirect.Port == 80 ? 0 : redirect.Port);
        try
        {
            try { listener.Start(); }
            catch (SocketException error)
            { throw new IOException($"cannot listen on registered redirect 127.0.0.1:{(redirect.Port is -1 or 80 ? 0 : redirect.Port)}", error); }
            redirect.Port = ((IPEndPoint)listener.LocalEndpoint).Port;
            var state = OAuthBase64.Encode(RandomNumberGenerator.GetBytes(32));
            var nonce = OAuthBase64.Encode(RandomNumberGenerator.GetBytes(32));
            var verifier = OAuthBase64.Encode(RandomNumberGenerator.GetBytes(32));
            var challenge = OAuthBase64.Encode(SHA256.HashData(Encoding.ASCII.GetBytes(verifier)));
            string url = LoopbackHttp.WithQuery(discovery.AuthorizationEndpoint, ("response_type", "code"),
                ("client_id", config.ClientId), ("redirect_uri", redirect.Uri.AbsoluteUri),
                ("scope", Scope), ("state", state), ("nonce", nonce), ("code_challenge", challenge), ("code_challenge_method", "S256"));
            if (noBrowser) Out(url);
            else if (!LoopbackHttp.OpenBrowser(url)) throw new IOException("opening system browser");

            using var acceptTimeout = new CancellationTokenSource(TimeSpan.FromSeconds(300));
            TcpClient connection;
            try { connection = await listener.AcceptTcpClientAsync(acceptTimeout.Token); }
            catch (OperationCanceledException) { throw new IOException("login timed out"); }
            using (connection)
            using (NetworkStream stream = connection.GetStream())
            {
                bool success = false;
                try
                {
                    using var readTimeout = new CancellationTokenSource(TimeSpan.FromSeconds(5));
                    string line = await new LoopbackHttp.Input(stream).ReadLineAsync(readTimeout.Token);
                    string code = CallbackCode(line, redirect.Uri, state, config.Issuer);
                    TokenReply reply = await JsonAsync(http, Post(discovery.TokenEndpoint,
                        ("grant_type", "authorization_code"), ("client_id", config.ClientId), ("code", code),
                        ("redirect_uri", redirect.Uri.AbsoluteUri), ("code_verifier", verifier)),
                        AuthHttpJson.Default.TokenReply, JournalPhase.TokenExchange, CancellationToken.None);
                    string subject = await CompleteLoginAsync(http, discovery, reply, nonce, CancellationToken.None);
                    success = true;
                    return subject;
                }
                finally { await RespondCallbackAsync(stream, success); }
            }
        }
        finally { listener.Stop(); }
    }

    private static string CallbackCode(string line, Uri redirect, string state, string issuer)
    {
        string[] fields = line.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries);
        if (fields.Length == 0 || fields[0] != "GET") throw new IOException("invalid callback method");
        if (fields.Length < 2) throw new IOException("callback target missing");
        if (!fields[1].StartsWith('/') || fields[1].StartsWith("//", StringComparison.Ordinal))
            throw new IOException("invalid callback target");
        var callback = new Uri(redirect, fields[1]);
        if (callback.Scheme != redirect.Scheme || callback.IdnHost != redirect.IdnHost || callback.Port != redirect.Port)
            throw new IOException("callback origin mismatch");
        if (callback.AbsolutePath != "/callback") throw new IOException("invalid callback path");
        var pairs = new Dictionary<string, string>(StringComparer.Ordinal);
        foreach (var field in LoopbackHttp.Form(callback.Query.TrimStart('?')))
            if (!pairs.TryAdd(field.Key, field.Value))
                throw new IOException("duplicate callback parameter");
        if (pairs.GetValueOrDefault("state") != state) throw new IOException("OIDC state mismatch");
        if (pairs.GetValueOrDefault("iss") != issuer) throw new IOException("authorization response issuer mismatch");
        if (pairs.TryGetValue("error", out string? error)) throw new IOException($"Identity denied login: {error}");
        return pairs.GetValueOrDefault("code") ?? throw new IOException("authorization code missing");
    }

    private static async ValueTask RespondCallbackAsync(NetworkStream stream, bool success)
    {
        const string headers = "Cache-Control: no-store, max-age=0\r\nPragma: no-cache\r\nReferrer-Policy: no-referrer\r\n"
            + "X-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\n"
            + "Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'\r\n";
        string asset = success ? "oauth_success.html" : "oauth_failure.html";
        using var page = typeof(OwnerAuth).Assembly.GetManifestResourceStream(asset)
            ?? throw new IOException("missing OAuth callback page");
        using var read = new StreamReader(page, Encoding.UTF8);
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(2));
        try
        {
            await LoopbackHttp.RespondAsync(stream, success ? "200 OK" : "400 Bad Request", headers,
                await read.ReadToEndAsync(timeout.Token), timeout.Token);
        }
        catch (Exception error) when (error is IOException or OperationCanceledException)
        { /* The local decision/persistence result is independent of the browser response. */ }
    }

    private async Task<string> CompleteLoginAsync(HttpClient http, Discovery discovery, TokenReply reply,
        string? nonce, CancellationToken cancellation)
    {
        RequireBearer(reply, "unexpected token type");
        string id = reply.IdToken ?? throw new IOException("Identity did not return ID token");
        string subject = await ValidateIdAsync(http, discovery.Jwks, id, nonce, cancellation);
        cancellation.ThrowIfCancellationRequested();
        var tokens = new OwnerTokens(reply.AccessToken, reply.RefreshToken, id, AddSaturating(Now(), reply.ExpiresIn), subject);
        await Updates.WaitAsync(cancellation);
        try
        {
            using var owner = vault.Lock();
            using var db = vault.RefreshDb();
            cancellation.ThrowIfCancellationRequested();
            await vault.SaveAsync(tokens, cancellation);
            vault.WriteRefreshMarker(db, false);
        }
        finally { Updates.Release(); }
        return subject;
    }

    private async Task<string> ValidateIdAsync(HttpClient http, string endpoint, string token,
        string? nonce, CancellationToken cancellation)
    {
        string[] parts = token.Split('.');
        if (parts.Length != 3) throw new IOException("invalid ID token structure");
        using var header = JsonDocument.Parse(OAuthBase64.Decode(parts[0]));
        if (String(header.RootElement, "alg") != "RS256") throw new IOException("unexpected ID token algorithm");
        string kid = String(header.RootElement, "kid") ?? throw new IOException("ID token missing kid");
        using var jwks = await JsonAsync(http, new(HttpMethod.Get, endpoint), AuthHttpJson.Default.JsonDocument,
            JournalPhase.Jwks, cancellation);
        if (!jwks.RootElement.TryGetProperty("keys", out var keys) || keys.ValueKind != JsonValueKind.Array)
            throw new IOException("JWKS missing keys");
        JsonElement key = keys.EnumerateArray().FirstOrDefault(item => String(item, "kid") == kid);
        if (key.ValueKind == JsonValueKind.Undefined) throw new IOException("ID token signing key not found");
        if (String(key, "kty") != "RSA") throw new IOException("ID token JWK must be RSA");
        if (String(key, "use") is { } use && use != "sig") throw new IOException("ID token JWK is not for signing");
        if (String(key, "alg") is { } alg && alg != "RS256") throw new IOException("ID token JWK algorithm mismatch");
        if (key.TryGetProperty("key_ops", out var operations) && operations.ValueKind == JsonValueKind.Array
            && !operations.EnumerateArray().Any(value => value.ValueKind == JsonValueKind.String && value.GetString() == "verify"))
            throw new IOException("ID token JWK cannot verify");
        using RSA rsa = RSA.Create(new RSAParameters
        {
            Modulus = OAuthBase64.Decode(String(key, "n") ?? throw new IOException("ID token JWK missing modulus")),
            Exponent = OAuthBase64.Decode(String(key, "e") ?? throw new IOException("ID token JWK missing exponent")),
        });
        if (rsa.KeySize is < 2048 or > 8192 || !rsa.VerifyData(Encoding.ASCII.GetBytes($"{parts[0]}.{parts[1]}"),
            OAuthBase64.Decode(parts[2]), HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1))
            throw new IOException("invalid ID token signature");
        using var payload = JsonDocument.Parse(OAuthBase64.Decode(parts[1]));
        var claims = payload.RootElement;
        ulong now = Now();
        if (!claims.TryGetProperty("exp", out var expires) || !expires.TryGetUInt64(out ulong expiry) || AddSaturating(expiry, 30) < now)
            throw new IOException("ID token expired");
        if (String(claims, "iss") != config.Issuer) throw new IOException("ID token issuer mismatch");
        if (!claims.TryGetProperty("aud", out var aud) || !(aud.ValueKind == JsonValueKind.String
            ? aud.GetString() == config.ClientId
            : aud.ValueKind == JsonValueKind.Array && aud.EnumerateArray().Any(x =>
                x.ValueKind == JsonValueKind.String && x.GetString() == config.ClientId)))
            throw new IOException("ID token audience mismatch");
        if (String(claims, "token_use") != "id") throw new IOException("access token supplied where ID token expected");
        if (nonce is not null && String(claims, "nonce") != nonce) throw new IOException("OIDC nonce mismatch");
        if (!claims.TryGetProperty("iat", out var issued) || !issued.TryGetUInt64(out ulong iat) || iat > now + 30)
            throw new IOException("ID token issued in the future");
        return String(claims, "sub") is { Length: > 0 } subject ? subject : throw new IOException("ID token missing subject");
    }

    private async Task<Discovery> DiscoverAsync(HttpClient http, CancellationToken cancellation)
    {
        Discovery discovery;
        try
        {
            discovery = await JsonAsync(http, new(HttpMethod.Get, HttpAddress.Parse($"{config.Issuer}/.well-known/openid-configuration")),
                AuthHttpJson.Default.Discovery, JournalPhase.Discovery, cancellation);
        }
        catch (Exception error) when (error is HttpRequestException or JsonException)
        { throw new IOException("Identity discovery must return JSON, not a login page", error); }
        if (discovery.Issuer != config.Issuer) throw new IOException("Identity issuer mismatch");
        RequireHttps(discovery.AuthorizationEndpoint, "insecure Identity endpoint");
        RequireHttps(discovery.TokenEndpoint, "insecure Identity endpoint");
        RequireHttps(discovery.Jwks, "insecure Identity endpoint");
        return discovery;
    }

    private static async Task<T> JsonAsync<T>(HttpClient http, HttpRequestMessage request,
        System.Text.Json.Serialization.Metadata.JsonTypeInfo<T> type, JournalPhase phase, CancellationToken cancellation)
        where T : class
    {
        var span = OperationJournal.Start(phase);
        bool ok = false;
        int? status = null;
        string? failure = null;
        using var deadline = Deadline(http, cancellation);
        using (request)
        try
        {
            using var response = await http.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, deadline.Token);
            status = (int)response.StatusCode;
            response.EnsureSuccessStatusCode();
            T value = await ReadJsonAsync(response, type, deadline.Token);
            ok = true;
            return value;
        }
        catch (Exception error) { failure = OperationJournal.DependencyCode(error); throw; }
        finally { span.Finish(ok, status, failure); }
    }

    private static async Task<DeviceReply<T>> DeviceRequestAsync<T>(HttpClient http, HttpRequestMessage request,
        System.Text.Json.Serialization.Metadata.JsonTypeInfo<T> type, CancellationToken cancellation) where T : class
    {
        var span = OperationJournal.Start(JournalPhase.TokenExchange);
        bool ok = false;
        int? status = null;
        string? failure = null;
        using var deadline = Deadline(http, cancellation);
        using (request)
        try
        {
            using var response = await http.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, deadline.Token);
            status = (int)response.StatusCode;
            string? correlation = response.Headers.TryGetValues(CorrelationHeader, out var values) ? values.FirstOrDefault() : null;
            try
            {
                if (response.IsSuccessStatusCode)
                {
                    T value = await ReadJsonAsync(response, type, deadline.Token);
                    ok = true;
                    return new(value, null);
                }
                OAuthProblem error = await ReadJsonAsync(response, AuthHttpJson.Default.OAuthProblem, deadline.Token);
                if (error.Error is null) throw new JsonException("missing OAuth error");
                failure = "http_status";
                return new(null, new(error.Error, status.Value, correlation));
            }
            catch (JsonException error)
            {
                failure = OperationJournal.DependencyCode(error);
                string fragment = response.IsSuccessStatusCode ? "Identity token response invalid" : "Identity OAuth response invalid";
                throw new IOException($"{fragment} (HTTP {status}, correlation ID: {correlation ?? "unavailable"})", error);
            }
        }
        catch (Exception error) { failure ??= OperationJournal.DependencyCode(error); throw; }
        finally { span.Finish(ok, status, failure); }
    }

    private static CancellationTokenSource Deadline(HttpClient http, CancellationToken cancellation)
    {
        var deadline = CancellationTokenSource.CreateLinkedTokenSource(cancellation);
        deadline.CancelAfter(http.Timeout);
        return deadline;
    }

    private static async Task<T> ReadJsonAsync<T>(HttpResponseMessage response,
        System.Text.Json.Serialization.Metadata.JsonTypeInfo<T> type, CancellationToken cancellation) where T : class
    {
        using var body = await response.Content.ReadAsStreamAsync(cancellation);
        return await JsonSerializer.DeserializeAsync(body, type, cancellation) ?? throw new JsonException("missing JSON body");
    }

    private static HttpRequestMessage Post(string url, params (string Key, string Value)[] form) =>
        new(HttpMethod.Post, url) { Content = new FormUrlEncodedContent(form.Select(x => KeyValuePair.Create(x.Key, x.Value))) };

    private static Uri RequireHttps(string? url, string message) =>
        Uri.TryCreate(url, UriKind.Absolute, out Uri? parsed) && parsed.Scheme == Uri.UriSchemeHttps
            ? parsed : throw new IOException(message);

    private static void RequireBearer(TokenReply value, string message)
    {
        if (!string.Equals(value.TokenType, "Bearer", StringComparison.OrdinalIgnoreCase)) throw new IOException(message);
        if (value.AccessToken is null) throw new IOException("Identity response missing access token");
    }

    private static string? String(JsonElement element, string property) => element.ValueKind == JsonValueKind.Object &&
        element.TryGetProperty(property, out var val) && val.ValueKind == JsonValueKind.String ? val.GetString() : null;

    private static ulong Now() => (ulong)Math.Max(0, DateTimeOffset.UtcNow.ToUnixTimeSeconds());
    private static ulong AddSaturating(ulong a, ulong b) => a > ulong.MaxValue - b ? ulong.MaxValue : a + b;
    private void Out(string text) => (rawOutput ?? Console.Out.WriteLine)(text);
    private void Err(string text) => (rawError ?? Console.Error.WriteLine)(text);

    private readonly record struct DeviceReply<T>(T? Value, OAuthError? Error) where T : class
    {
        internal T Required() => Value ?? throw Error!.ToFailure();
    }

    private sealed record OAuthError(string Code, int Status, string? Correlation)
    {
        internal CommandFailure ToFailure() => new("identity_oauth_error", Code == "access_denied" ? "stop" : "login",
            $"Identity OAuth error: {Code} (HTTP {Status}, correlation ID: {Correlation ?? "unavailable"})",
            new JsonObject { ["oauth_error"] = Code, ["http_status"] = Status, ["correlation_id"] = Correlation });
    }
}

internal sealed class Discovery
{
    [JsonPropertyName("issuer")] public required string Issuer { get; init; }
    [JsonPropertyName("authorization_endpoint")] public required string AuthorizationEndpoint { get; init; }
    [JsonPropertyName("token_endpoint")] public required string TokenEndpoint { get; init; }
    [JsonPropertyName("jwks_uri")] public required string Jwks { get; init; }
    [JsonPropertyName("revocation_endpoint")] public string? RevocationEndpoint { get; init; }
    [JsonPropertyName("device_authorization_endpoint")] public string? DeviceEndpoint { get; init; }
    [JsonPropertyName("grant_types_supported")] public string[] GrantTypes { get; init; } = [];
    [JsonPropertyName("authorization_response_iss_parameter_supported")] public bool IssuerBinding { get; init; }
    [JsonPropertyName("code_challenge_methods_supported")] public string[] ChallengeMethods { get; init; } = [];
}

internal sealed class DeviceStart
{
    [JsonPropertyName("device_code")] public required string DeviceCode { get; init; }
    [JsonPropertyName("user_code")] public required string UserCode { get; init; }
    [JsonPropertyName("verification_uri")] public required string VerificationUri { get; init; }
    [JsonPropertyName("verification_uri_complete")] public string? VerificationUriComplete { get; init; }
    [JsonPropertyName("expires_in")] public required ulong ExpiresIn { get; init; }
    [JsonPropertyName("interval")] public ulong Interval { get; init; } = 5;
}

internal sealed class TokenReply
{
    [JsonPropertyName("access_token")] public required string AccessToken { get; init; }
    [JsonPropertyName("refresh_token")] public string? RefreshToken { get; init; }
    [JsonPropertyName("id_token")] public string? IdToken { get; init; }
    [JsonPropertyName("expires_in")] public required ulong ExpiresIn { get; init; }
    [JsonPropertyName("token_type")] public required string TokenType { get; init; }
}

internal sealed class OAuthProblem
{
    [JsonPropertyName("error")] public required string Error { get; init; }
}

[JsonSerializable(typeof(DeviceStart))]
[JsonSerializable(typeof(Discovery))]
[JsonSerializable(typeof(JsonDocument))]
[JsonSerializable(typeof(OAuthProblem))]
[JsonSerializable(typeof(TokenReply))]
internal sealed partial class AuthHttpJson : JsonSerializerContext;
