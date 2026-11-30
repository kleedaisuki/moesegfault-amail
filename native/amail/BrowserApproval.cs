using System.Globalization;
using System.Net;
using System.Net.Sockets;
using System.Text;

namespace Amail;

internal static class BrowserApproval
{
    private static readonly SemaphoreSlim Serial = new(1, 1);
    private static readonly TimeSpan Timeout = TimeSpan.FromSeconds(120);
    private static readonly TimeSpan ConnectionTimeout = TimeSpan.FromSeconds(2);
    private const string Headers = "Cache-Control: no-store\r\nPragma: no-cache\r\n"
        + "X-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\nReferrer-Policy: same-origin\r\n"
        + "Content-Security-Policy: default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'\r\n";

    internal static async Task AuthorizeAsync(string operation, string summary, CancellationToken cancellation = default,
        Action<string>? rawError = null)
    {
        await Serial.WaitAsync(cancellation);
        try { await RunAsync(operation, summary, cancellation, rawError); }
        finally { Serial.Release(); }
    }

    private static async Task RunAsync(string operation, string summary, CancellationToken cancellation,
        Action<string>? rawError)
    {
        var listener = new TcpListener(IPAddress.Loopback, 0);
        try
        {
            try { listener.Start(); }
            catch (SocketException error) { throw new IOException("cannot open the local amail authorization page", error); }
            string host = listener.LocalEndpoint.ToString()!;
            var challenge = new Challenge(host, $"/authorize/{Guid.NewGuid()}", Guid.NewGuid().ToString(),
                Label(operation), BoundedSummary(summary));
            string url = $"http://{host}{challenge.Path}";
            (rawError ?? Console.Error.WriteLine)($"amail: authorize this operation in your browser: {url}\n");
            LoopbackHttp.OpenBrowser(url);

            using var stop = CancellationTokenSource.CreateLinkedTokenSource(cancellation);
            var pending = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            Task serve = ServeAsync(listener, challenge, pending, stop.Token);
            bool granted;
            try
            {
                Task decision = pending.Task.WaitAsync(Timeout, cancellation);
                Task completed = await Task.WhenAny(serve, decision);
                if (completed == serve)
                {
                    await serve;
                    throw new IOException("authorization listener stopped without a decision");
                }
                await decision;
                granted = await pending.Task;
            }
            catch (TimeoutException)
            { throw new CommandFailure("authorization_timeout", "stop", "amail authorization timed out; no operation was performed"); }
            finally
            {
                pending.TrySetCanceled();
                stop.Cancel();
                try { await serve; }
                catch (OperationCanceledException) when (stop.IsCancellationRequested) { }
            }
            if (!granted)
                throw new CommandFailure("authorization_denied", "stop", "the amail operation was denied");
        }
        finally { listener.Stop(); }
    }

    private static async Task ServeAsync(TcpListener listener, Challenge challenge,
        TaskCompletionSource<bool> pending, CancellationToken stop)
    {
        const int MaximumOpen = 64;
        var requests = new List<Task>(MaximumOpen);
        try
        {
            while (true)
            {
                TcpClient connection = await listener.AcceptTcpClientAsync(stop);
                requests.RemoveAll(task => task.IsCompleted);
                if (requests.Count >= MaximumOpen) connection.Dispose();
                else requests.Add(HandleAsync(connection, challenge, pending));
            }
        }
        finally { await Task.WhenAll(requests); }
    }

    private static async Task HandleAsync(TcpClient connection, Challenge challenge, TaskCompletionSource<bool> pending)
    {
        using (connection)
        using (NetworkStream stream = connection.GetStream())
        {
            try
            {
                var action = Decision.Reject;
                using (var timeout = new CancellationTokenSource(ConnectionTimeout))
                {
                    try { action = await ReadAsync(stream, challenge, timeout.Token); }
                    catch (Exception error) when (error is IOException or OperationCanceledException or FormatException)
                    { /* Invalid requests do not decide the pending operation. */ }
                }
                (string status, string page) = action switch
                {
                    Decision.View => ("200 OK", Page(challenge)),
                    Decision.Approve or Decision.Deny when pending.TrySetResult(action == Decision.Approve) =>
                        ("200 OK", ResultPage(action == Decision.Approve)),
                    Decision.Approve or Decision.Deny when pending.Task.IsCanceled =>
                        ("409 Conflict", "This authorization expired."),
                    Decision.Approve or Decision.Deny =>
                        ("409 Conflict", "This authorization was already decided."),
                    _ => ("400 Bad Request", "Invalid authorization request."),
                };
                using var write = new CancellationTokenSource(ConnectionTimeout);
                await LoopbackHttp.RespondAsync(stream, status, Headers, page, write.Token);
            }
            catch (Exception error) when (error is IOException or SocketException or OperationCanceledException)
            { /* A browser disconnect does not consume an undecided challenge. */ }
        }
    }

    private static async ValueTask<Decision> ReadAsync(Stream stream, Challenge challenge, CancellationToken cancellation)
    {
        var input = new LoopbackHttp.Input(stream);
        string[] request = (await input.ReadLineAsync(cancellation)).Split(' ');
        if (request.Length != 3 || request[2] is not ("HTTP/1.1" or "HTTP/1.0"))
            return Decision.Reject;
        string method = request[0];
        string path = request[1];
        string? host = null, origin = null, mime = null, length = null;
        while (true)
        {
            string line = await input.ReadLineAsync(cancellation);
            if (line.Length == 0) break;
            int colon = line.IndexOf(':');
            if (colon <= 0 || char.IsWhiteSpace(line[0]) || char.IsWhiteSpace(line[colon - 1]))
                return Decision.Reject;
            string value = line[(colon + 1)..].Trim();
            switch (line[..colon].ToLowerInvariant())
            {
                case "host": if (!SetOnce(ref host, value)) return Decision.Reject; break;
                case "origin": if (!SetOnce(ref origin, value)) return Decision.Reject; break;
                case "content-type": if (!SetOnce(ref mime, value)) return Decision.Reject; break;
                case "content-length": if (!SetOnce(ref length, value)) return Decision.Reject; break;
                case "transfer-encoding":
                case "expect":
                case "upgrade": return Decision.Reject;
                case "connection" when value.Contains("upgrade", StringComparison.OrdinalIgnoreCase): return Decision.Reject;
            }
        }
        if (host != challenge.Host || path != challenge.Path || (origin is not null && origin != $"http://{challenge.Host}"))
            return Decision.Reject;
        if (!int.TryParse(length ?? "0", NumberStyles.None, CultureInfo.InvariantCulture, out int size)
            || size > 1024)
            return Decision.Reject;
        if (method == "GET" && size == 0)
            return Decision.View;
        if (method != "POST" || mime != "application/x-www-form-urlencoded")
            return Decision.Reject;
        byte[] entity = await input.ReadBodyAsync(size, cancellation);
        var fields = LoopbackHttp.Form(Encoding.UTF8.GetString(entity)).ToArray();
        if (fields.Length != 2 || fields.Count(field => field.Key == "nonce" && field.Value == challenge.Nonce) != 1)
            return Decision.Reject;
        return fields.FirstOrDefault(field => field.Key == "decision").Value switch
        {
            "approve" => Decision.Approve,
            "deny" => Decision.Deny,
            _ => Decision.Reject,
        };
    }

    private static bool SetOnce(ref string? target, string value)
    {
        if (target is not null) return false;
        target = value;
        return true;
    }

    private static string Label(string operation) => operation switch
    {
        "profile" or "profile.create" or "profile activate" or "profile.activate" => "Manage an amail profile",
        "login" or "auth.login" => "Sign in to amail",
        "logout" or "auth.logout" => "Sign out of amail",
        "send" or "messages.send" => "Send an email",
        "delete" or "messages.delete" => "Delete email",
        "address" or "address.add" or "address.delete" => "Manage an email address",
        "read" or "messages.archive" => "Download email",
        "pack" or "unpack" => "Process a mail archive",
        "billing" => "Open amail billing",
        "semantic.change" => "Change account-wide semantic search consent",
        _ => "Run the requested amail operation",
    };

    private static string BoundedSummary(string value)
    {
        var text = new StringBuilder(Math.Min(value.Length, 2048));
        int bytes = 0;
        foreach (Rune rune in value.EnumerateRunes())
        {
            bytes += rune.Utf8SequenceLength;
            if (bytes > 2048) break;
            text.Append(rune);
        }
        return text.ToString();
    }

    private static string Page(Challenge challenge) =>
        $"""<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>Authorize amail</title><body><main><h1>Authorize this amail operation?</h1><p>{challenge.Operation}</p><pre>{Escape(challenge.Summary)}</pre><p>This decision applies only to this one operation. Approval does not authorize future operations.</p><form method=post action="{challenge.Path}"><input type=hidden name=nonce value="{challenge.Nonce}"><button type=submit name=decision value=approve>Approve</button> <button type=submit name=decision value=deny>Deny</button></form></main></body></html>""";

    private static string Escape(string value) => value.Replace("&", "&amp;").Replace("<", "&lt;")
        .Replace(">", "&gt;").Replace("\"", "&quot;").Replace("'", "&#39;");

    private static string ResultPage(bool approved) =>
        $"<!doctype html><html lang=en><meta charset=utf-8><title>amail authorization</title><body><h1>{(approved ? "Approved" : "Denied")}</h1><p>You may close this tab. Check the terminal for the operation result.</p></body></html>";

    private sealed record Challenge(string Host, string Path, string Nonce, string Operation, string Summary);
    private enum Decision { View, Approve, Deny, Reject }
}
