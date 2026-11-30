namespace Amail;

internal static class HttpAddress
{
    internal static Uri Parse(string value) => new(Adapt(value), UriKind.Absolute);

    internal static string Origin(Uri uri)
    {
        string host = uri.HostNameType == UriHostNameType.IPv6 ? uri.Host : uri.IdnHost;
        return uri.IsDefaultPort ? $"{uri.Scheme}://{host}" : $"{uri.Scheme}://{host}:{uri.Port}";
    }

    // Rust's URL parser follows the WHATWG special HTTP URL states. Adapt those
    // wire inputs without recanonicalizing saved issuer strings or credential keys.
    private static string Adapt(string value)
    {
        int start = 0, end = value.Length;
        while (start < end && value[start] <= ' ') start++;
        while (end > start && value[end - 1] <= ' ') end--;
        if (start != 0 || end != value.Length) value = value[start..end];
        if (value.AsSpan().IndexOfAny('\t', '\r', '\n') >= 0)
            value = value.Replace("\t", "", StringComparison.Ordinal)
                .Replace("\r", "", StringComparison.Ordinal).Replace("\n", "", StringComparison.Ordinal);

        int colon = value.IndexOf(':');
        if (colon < 0) return value;
        var scheme = value.AsSpan(0, colon);
        if (!scheme.Equals("https", StringComparison.OrdinalIgnoreCase) &&
            !scheme.Equals("http", StringComparison.OrdinalIgnoreCase)) return value;

        start = colon + 1;
        while (start < value.Length && value[start] is '/' or '\\') start++;
        var source = value.AsSpan(start);
        int boundary = source.IndexOfAny("/\\?#");
        var authority = boundary < 0 ? source : source[..boundary];
        if (authority.IsEmpty) throw new UriFormatException("missing HTTP host");

        var tail = source[authority.Length..];
        int query = tail.IndexOfAny('?', '#');
        var path = query < 0 ? tail : tail[..query];
        bool encodedAuthority = authority.Contains('%');
        bool backslashPath = path.Contains('\\');
        if (!encodedAuthority && !backslashPath && start == colon + 3 && value[colon + 1] == '/' && value[colon + 2] == '/')
            return value;

        string hostPort = encodedAuthority ? DecodeAuthority(authority) : authority.ToString();
        string suffix = backslashPath
            ? path.ToString().Replace('\\', '/') + tail[path.Length..].ToString()
            : tail.ToString();
        return $"{scheme}://{hostPort}{suffix}";
    }

    private static string DecodeAuthority(ReadOnlySpan<char> authority)
    {
        int hostStart = authority.LastIndexOf('@') + 1;
        var hostPort = authority[hostStart..];
        if (!hostPort.Contains('%')) return authority.ToString();
        if (hostPort.StartsWith("[", StringComparison.Ordinal))
            throw new UriFormatException("invalid IPv6 host");
        int colon = hostPort.IndexOf(':');
        var host = colon < 0 ? hostPort : hostPort[..colon];
        string decoded = Uri.UnescapeDataString(host.ToString());
        foreach (char c in decoded)
            if (c <= ' ' || c == '\u007f' || "%#/:<>?@[\\]^|".Contains(c))
                throw new UriFormatException("invalid escaped HTTP host");
        return $"{authority[..hostStart]}{decoded}{hostPort[host.Length..]}";
    }
}
