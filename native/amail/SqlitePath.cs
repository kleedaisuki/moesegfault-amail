using System.Text;

namespace Amail;

internal static class SqlitePath
{
    internal static string Filename(string path)
    {
        if (!UnixPath.HasRaw(path))
            return path;

        // SQLite decodes URI filename bytes after the managed provider's UTF-8
        // conversion, preserving Unix names that cannot be represented as text.
        var uri = new StringBuilder(path.StartsWith('/') ? "file://localhost" : "file:");
        const string hex = "0123456789ABCDEF";
        foreach (byte value in UnixArguments.Encode(path))
        {
            if (value is >= (byte)'a' and <= (byte)'z' or >= (byte)'A' and <= (byte)'Z'
                or >= (byte)'0' and <= (byte)'9' or (byte)'/' or (byte)'-' or (byte)'_' or (byte)'.' or (byte)'~')
                uri.Append((char)value);
            else
                uri.Append('%').Append(hex[value >> 4]).Append(hex[value & 15]);
        }
        return uri.ToString();
    }
}
