using System.Globalization;
using System.Net;
using System.Text;

namespace Amail;

internal static class LoopbackHttp
{
    internal sealed class Input(Stream stream)
    {
        private readonly byte[] buffer = new byte[8192];
        private int next;
        private int used;

        internal async ValueTask<string> ReadLineAsync(CancellationToken cancellation)
        {
            int start = next;
            while (true)
            {
                for (int i = next; i < used - 1; i++)
                {
                    if (buffer[i] != (byte)'\r' || buffer[i + 1] != (byte)'\n')
                        continue;
                    next = i + 2;
                    return Encoding.UTF8.GetString(buffer.AsSpan(start, i - start));
                }
                if (used == buffer.Length)
                    throw new IOException("callback request line too long");
                int found = await stream.ReadAsync(buffer.AsMemory(used), cancellation);
                if (found == 0)
                    throw new EndOfStreamException("callback request line incomplete");
                next = Math.Max(start, used - 1);
                used += found;
            }
        }

        internal async ValueTask<byte[]> ReadBodyAsync(int length, CancellationToken cancellation)
        {
            var result = new byte[length];
            int available = Math.Min(used - next, length);
            buffer.AsSpan(next, available).CopyTo(result);
            if (length > available)
                await stream.ReadExactlyAsync(result.AsMemory(available), cancellation);
            return result;
        }
    }

    internal static async ValueTask RespondAsync(Stream stream, string status, string headers,
        string page, CancellationToken cancellation)
    {
        byte[] body = Encoding.UTF8.GetBytes(page);
        await stream.WriteAsync(Encoding.ASCII.GetBytes(string.Create(CultureInfo.InvariantCulture,
            $"HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\n{headers}Content-Length: {body.Length}\r\nConnection: close\r\n\r\n")),
            cancellation);
        await stream.WriteAsync(body, cancellation);
    }

    internal static IEnumerable<KeyValuePair<string, string>> Form(string query) =>
        query.Split('&', StringSplitOptions.RemoveEmptyEntries).Select(field =>
        {
            int equals = field.IndexOf('=');
            return equals < 0
                ? KeyValuePair.Create(WebUtility.UrlDecode(field), "")
                : KeyValuePair.Create(WebUtility.UrlDecode(field[..equals]), WebUtility.UrlDecode(field[(equals + 1)..]));
        });

    internal static string WithQuery(string uri, params (string Key, string Value)[] fields)
    {
        var endpoint = new UriBuilder(uri);
        var query = endpoint.Query.TrimStart('?');
        if (query.Length != 0)
            query += "&";
        endpoint.Query = query + string.Join("&", fields.Select(field =>
            $"{WebUtility.UrlEncode(field.Key)}={WebUtility.UrlEncode(field.Value)}"));
        return endpoint.Uri.AbsoluteUri;
    }

    internal static bool OpenBrowser(string url)
        => BrowserLauncher.Open(url);
}
