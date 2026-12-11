using System.Buffers;
using System.Buffers.Binary;
using System.IO.Compression;
using System.IO.Hashing;
using System.Text;
using Tomlyn;
using Tomlyn.Model;
using Tomlyn.Serialization;

namespace Amail;

internal sealed record OutboundDraft(byte[] Bytes, string Sender, string? SenderName, string[] Recipients);

internal static partial class Archive
{
    private const int MaxOutboundArchive = 5 * 1024 * 1024;
    private const int MaxInboundArchive = 25 * 1024 * 1024;
    private const int MaxOutboundUncompressed = 12 * 1024 * 1024;
    private const int MaxInboundUncompressed = 50 * 1024 * 1024;
    private const int MaxBody = 2 * 1024 * 1024;
    private const int MaxManifest = 64 * 1024;
    private const int MaxEntries = 36;
    private static readonly UTF8Encoding Utf8 = new(false, true);
    private static readonly Encoding Cp437 = CodePagesEncodingProvider.Instance.GetEncoding(437)!;
    private static readonly DateTimeOffset ZipEpoch = new(1980, 1, 1, 0, 0, 0, TimeSpan.Zero);

    internal static OutboundDraft OutboundDraft(string path)
    {
        byte[] bytes = ReadBounded(path, MaxOutboundArchive, "archive exceeds 5 MiB transport limit");
        using var zip = Open(bytes, outbound: true);
        var entries = Entries(zip, MaxOutboundUncompressed, outbound: true);
        foreach (var entry in entries.Values)
            CopyVerified(entry, Stream.Null);
        Require(entries.TryGetValue("manifest.toml", out var manifest), "ZIP archive has no manifest.toml");
        var draft = ParseManifest(ReadText(manifest!, MaxManifest, "manifest too large"), entries.Keys);
        foreach (string name in new[] { "body.txt", "body.html" })
        {
            if (entries.TryGetValue(name, out var body))
                _ = ReadText(body, MaxBody, $"{name} too large");
        }

        // The bytes, not a reconstructed document, are the idempotent send payload.
        return new(bytes, draft.Sender, draft.SenderName, draft.Recipients);
    }

    internal static byte[] ReadInbound(string path) =>
        ReadBounded(path, MaxInboundArchive, "inbound archive exceeds 25 MiB limit");

    internal static void Pack(string directory, string output, Func<string, string?>? defaultSenderName = null)
    {
        Require(UnixPath.DirectoryExists(directory), "draft must be a directory");
        Require(!Exists(output), "output archive already exists");
        var files = Gather(directory);
        Require(files.Count <= MaxEntries, "too many draft files");
        bool needsText = !Exists(Path.Combine(directory, "body.txt")) && UnixPath.FileExists(Path.Combine(directory, "body.html"));
        string temporary = TemporaryPath(output);
        try
        {
            using (var file = PrivateFile(temporary))
            {
                using (var zip = new ZipArchive(file, ZipArchiveMode.Create, leaveOpen: true))
                    WriteDraft(zip, directory, files, needsText, defaultSenderName);
                file.Flush(flushToDisk: true);
            }
            _ = OutboundDraft(temporary);
            Require(!Exists(output), "output archive already exists");
            UnixPath.MoveFile(temporary, output);
        }
        finally { DeleteFile(temporary); }
    }

    internal static void Unpack(byte[] bytes, string destination)
    {
        Require(bytes.Length <= MaxInboundArchive, "inbound archive exceeds 25 MiB limit");
        Require(!Exists(destination), "destination already exists");
        using var zip = Open(bytes, outbound: false);
        var entries = Entries(zip, MaxInboundUncompressed, outbound: false);
        Require(entries.ContainsKey("manifest.toml") && (entries.ContainsKey("body.txt") ||
            entries.ContainsKey("body.html")), "incomplete message archive");
        string temporary = TemporaryPath(destination);
        string parent = OperatingSystem.IsWindows()
            ? Path.GetDirectoryName(Path.GetFullPath(temporary))!
            : Path.GetDirectoryName(temporary) ?? ".";
        if (!UnixPath.DirectoryExists(parent))
            throw new DirectoryNotFoundException(parent);
        UnixPath.CreateDirectory(temporary, privateDirectory: true);
        try
        {
            foreach (var (name, entry) in entries)
            {
                string target = ExtractionPath(temporary, name);
                UnixPath.CreateDirectory(Path.GetDirectoryName(target)!);
                using var file = PrivateFile(target);
                CopyVerified(entry, file);
                file.Flush(flushToDisk: true);
            }
            Require(!Exists(destination), "destination already exists");
            UnixPath.MoveDirectory(temporary, destination);
        }
        finally
        {
            if (UnixPath.DirectoryExists(temporary))
            {
                try { UnixPath.DeleteDirectory(temporary, recursive: true); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }
    }

    internal static ZipArchiveEntry CreateEntry(ZipArchive zip, string name, CompressionLevel level)
    {
        var entry = zip.CreateEntry(name, level);
        entry.LastWriteTime = ZipEpoch;
        entry.ExternalAttributes = 0x81a4 << 16;
        return entry;
    }

    internal static FileStream PrivateFile(string path) => UnixPath.CreateFile(path);

    internal static string TemporaryPath(string path) => Path.ChangeExtension(path, $"amail-{Guid.NewGuid():D}.tmp");
    internal static bool Exists(string path) => UnixPath.Exists(path);

    internal static void DeleteFile(string path)
    {
        try { UnixPath.DeleteFile(path); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    private static ZipArchive Open(byte[] bytes, bool outbound)
    {
        int origin = ZipOrigin(bytes, outbound);
        var stream = new MemoryStream(bytes, origin, bytes.Length - origin, writable: false);
        try { return new ZipArchive(stream, ZipArchiveMode.Read, leaveOpen: false, entryNameEncoding: Cp437); }
        catch { stream.Dispose(); throw; }
    }

    // The stock decoder also accepts Deflate64, which is not part of the existing mail ZIP contract.
    private static int ZipOrigin(ReadOnlySpan<byte> bytes, bool outbound)
    {
        const uint centralSignature = 0x02014b50;
        int end = FindZipEnd(bytes);
        int endOfCentral = end;
        ulong entries = U16(bytes, end + 10);
        ulong size = U32(bytes, end + 12);
        ulong offset = U32(bytes, end + 16);
        if (end >= 20 && U32(bytes, end - 20) == 0x07064b50)
        {
            int record = Zip64DirectoryEnd(bytes, end - 20);
            entries = U64(bytes, record + 32);
            size = U64(bytes, record + 40);
            offset = U64(bytes, record + 48);
            endOfCentral = record;
        }
        Require(entries <= MaxEntries, outbound ? "too many archive entries" : "too many entries");
        Require(size <= (ulong)endOfCentral && offset <= int.MaxValue, "invalid ZIP directory");
        int header = (int)offset;
        int origin = 0;
        if (entries != 0 && !HasSignature(bytes, header, centralSignature))
        {
            header = endOfCentral - (int)size;
            origin = header - (int)offset;
            Require(origin >= 0 && HasSignature(bytes, header, centralSignature), "invalid ZIP directory");
        }

        for (ulong i = 0; i < entries; i++)
        {
            Require(header <= endOfCentral - 46 && HasSignature(bytes, header, centralSignature), "invalid ZIP directory");
            ushort flags = U16(bytes, header + 8);
            ushort method = U16(bytes, header + 10);
            Require((flags & 1) == 0, "encrypted ZIP entries are unsupported");
            Require(method is 0 or 8, "unsupported ZIP compression");
            header += 46 + U16(bytes, header + 28) + U16(bytes, header + 30) + U16(bytes, header + 32);
        }
        return origin;
    }

    private static int FindZipEnd(ReadOnlySpan<byte> bytes)
    {
        const uint signature = 0x06054b50;
        // Match the end marker and its comment before considering archives with trailing bytes.
        int candidate = -1;
        int first = Math.Max(0, bytes.Length - 65_557);
        for (int i = bytes.Length - 22; i >= first; i--)
        {
            if (bytes[i] != 0x50 || U32(bytes, i) != signature) continue;
            int declaredEnd = i + 22 + U16(bytes, i + 20);
            if (declaredEnd == bytes.Length) return i;
            if (declaredEnd < bytes.Length && candidate < 0) candidate = i;
        }
        if (candidate >= 0) return candidate;
        throw new InvalidDataException("invalid ZIP archive");
    }

    private static int Zip64DirectoryEnd(ReadOnlySpan<byte> bytes, int locator)
    {
        const uint signature = 0x06064b50;
        ulong offset = U64(bytes, locator + 8);
        if (offset <= int.MaxValue && (int)offset <= locator - 56 && HasSignature(bytes, (int)offset, signature))
            return (int)offset;
        int record = locator - 56;
        Require(HasSignature(bytes, record, signature), "invalid ZIP64 directory");
        return record;
    }

    private static bool HasSignature(ReadOnlySpan<byte> bytes, int offset, uint signature) =>
        offset >= 0 && offset <= bytes.Length - 4 && U32(bytes, offset) == signature;
    private static ushort U16(ReadOnlySpan<byte> bytes, int offset) =>
        BinaryPrimitives.ReadUInt16LittleEndian(bytes[offset..]);
    private static uint U32(ReadOnlySpan<byte> bytes, int offset) =>
        BinaryPrimitives.ReadUInt32LittleEndian(bytes[offset..]);
    private static ulong U64(ReadOnlySpan<byte> bytes, int offset) =>
        BinaryPrimitives.ReadUInt64LittleEndian(bytes[offset..]);

    private static byte[] ReadBounded(string path, int limit, string message)
    {
        using var stream = UnixPath.OpenRead(path);
        long initialLength = stream.Length;
        Require(initialLength <= limit, message);
        byte[] bytes = GC.AllocateUninitializedArray<byte>((int)initialLength);
        int read = stream.ReadAtLeast(bytes, bytes.Length, false);
        if (read != bytes.Length) return bytes[..read];
        int extra = stream.ReadByte();
        if (extra < 0) return bytes;

        Require(read < limit, message);
        using var output = new MemoryStream(Math.Min(limit, Math.Max(4096, read + 1)));
        output.Write(bytes);
        output.WriteByte((byte)extra);
        CopyCapped(stream, output, limit - read - 1, message);
        return output.ToArray();
    }

    private static string ExtractionPath(string directory, string relative)
    {
        if (!OperatingSystem.IsWindows())
            return Path.Combine(directory, relative);
        string root = Path.TrimEndingDirectorySeparator(Path.GetFullPath(directory)) + Path.DirectorySeparatorChar;
        string target = Path.GetFullPath(relative, root);
        Require(target.StartsWith(root, StringComparison.OrdinalIgnoreCase), "unsafe ZIP entry name");
        return target;
    }

    private static FileStream OpenDraftFile(string path)
    {
        if (OperatingSystem.IsWindows()) return File.OpenRead(path);
        // A path can be replaced between enumeration and open; a FIFO must not block the daemon.
        var stream = UnixPath.OpenNoFollow(path);
        if (stream.CanSeek) return stream;
        stream.Dispose();
        throw new IOException("unsupported draft file type");
    }

    private static Dictionary<string, ZipArchiveEntry> Entries(ZipArchive archive, int limit, bool outbound)
    {
        Require(archive.Entries.Count <= MaxEntries, outbound ? "too many archive entries" : "too many entries");
        var entries = new Dictionary<string, ZipArchiveEntry>(archive.Entries.Count, StringComparer.Ordinal);
        long length = 0;
        foreach (var entry in archive.Entries)
        {
            SafeName(entry.FullName);
            Require(entries.TryAdd(entry.FullName, entry), outbound ? "duplicate ZIP entry" : "directory or duplicate entry");
            Require((entry.ExternalAttributes >> 16 & 0xf000) != 0xa000, outbound ? "ZIP symlink rejected" : "symlink rejected");
            Require(entry.Length >= 0 && entry.Length <= limit - length,
                outbound ? "archive expands beyond limit" : "archive expansion exceeds limit");
            length += entry.Length;
        }
        return entries;
    }

    private static void SafeName(string name)
    {
        Require(name.Length != 0 && !name.StartsWith('/') && name.IndexOfAny(['\\', ':', '\0']) < 0,
            "unsafe ZIP entry name");
        foreach (string component in name.Split('/'))
            Require(component is not ("" or "." or ".."), "unsafe ZIP path component");
    }

    private static void CopyVerified(ZipArchiveEntry entry, Stream target)
    {
        using var source = entry.Open();
        var crc = new Crc32();
        byte[] buffer = ArrayPool<byte>.Shared.Rent(64 * 1024);
        long copied = 0;
        try
        {
            int count;
            while ((count = source.Read(buffer)) != 0)
            {
                copied += count;
                Require(copied <= entry.Length, "ZIP entry size mismatch");
                crc.Append(buffer.AsSpan(0, count));
                target.Write(buffer, 0, count);
            }
        }
        finally { ArrayPool<byte>.Shared.Return(buffer); }
        Require(copied == entry.Length, "ZIP entry size mismatch");
        Require(crc.GetCurrentHashAsUInt32() == entry.Crc32, "invalid ZIP entry checksum");
    }

    private static void CopyCapped(Stream source, Stream destination, int limit, string message)
    {
        byte[] buffer = ArrayPool<byte>.Shared.Rent(64 * 1024);
        try
        {
            int count;
            while ((count = source.Read(buffer, 0, Math.Min(buffer.Length, limit + 1))) != 0)
            {
                Require(count <= limit, message);
                destination.Write(buffer, 0, count);
                limit -= count;
            }
        }
        finally { ArrayPool<byte>.Shared.Return(buffer); }
    }

    private static string ReadText(ZipArchiveEntry entry, int limit, string limitMessage)
    {
        Require(entry.Length <= limit, limitMessage);
        using var source = entry.Open();
        byte[] bytes = new byte[(int)entry.Length];
        source.ReadExactly(bytes);
        return ReadUtf8(bytes, entry.FullName);
    }

    private static string ReadUtf8(ReadOnlySpan<byte> bytes, string name)
    {
        try { return Utf8.GetString(bytes); }
        catch (DecoderFallbackException cause) { throw new InvalidDataException($"{name} must be UTF-8", cause); }
    }

    private static List<string> Gather(string directory)
    {
        var files = new List<string>();
        var pending = new Stack<string>();
        pending.Push(directory);
        while (pending.TryPop(out var current))
        {
            foreach (string item in UnixPath.Entries(current))
            {
                var type = UnixPath.Attributes(item);
                Require((type & FileAttributes.ReparsePoint) == 0, "symlink in draft directory");
                if ((type & FileAttributes.Directory) != 0)
                    pending.Push(item);
                else
                {
                    Require((type & FileAttributes.Device) == 0, "unsupported draft file type");
                    string relative = Path.GetRelativePath(directory, item);
                    Require(!UnixPath.HasRaw(relative), "draft entry names must be UTF-8");
                    files.Add(relative);
                    Require(files.Count <= MaxEntries, "too many draft files");
                }
            }
        }
        files.Sort(ComparePaths);
        return files;
    }

    private static int ComparePaths(string left, string right)
    {
        var a = left.Split(Path.DirectorySeparatorChar);
        var b = right.Split(Path.DirectorySeparatorChar);
        for (int i = 0; i < Math.Min(a.Length, b.Length); i++)
        {
            int order = Encoding.UTF8.GetBytes(a[i]).AsSpan().SequenceCompareTo(Encoding.UTF8.GetBytes(b[i]));
            if (order != 0) return order;
        }
        return a.Length.CompareTo(b.Length);
    }

    private static void WriteDraft(ZipArchive zip, string directory, List<string> files, bool needsText,
        Func<string, string?>? defaultSenderName)
    {
        int remaining = MaxOutboundUncompressed;
        foreach (string relative in files)
        {
            string name = relative.Replace('\\', '/');
            SafeName(name);
            using var source = OpenDraftFile(Path.Combine(directory, relative));
            var entry = CreateEntry(zip, name, CompressionLevel.Optimal);
            using var target = entry.Open();
            if (name == "manifest.toml" && defaultSenderName is not null)
            {
                remaining -= WriteManifest(source, target, remaining, defaultSenderName);
                continue;
            }
            CopyCapped(source, target, remaining, "archive expands beyond limit");
            remaining -= checked((int)source.Position);
        }
        if (needsText)
        {
            byte[] html = ReadBounded(Path.Combine(directory, "body.html"), MaxBody, "body.html too large");
            byte[] fallback = Encoding.UTF8.GetBytes(HtmlFallback.Render(Encoding.UTF8.GetString(html)));
            Require(fallback.Length <= Math.Min(MaxBody, remaining), "body.txt too large");
            var entry = CreateEntry(zip, "body.txt", CompressionLevel.Optimal);
            using var target = entry.Open();
            target.Write(fallback);
        }
    }

    private static int WriteManifest(Stream source, Stream target, int remaining, Func<string, string?> defaultSenderName)
    {
        int max = Math.Min(remaining, MaxManifest);
        using var buffer = new MemoryStream();
        CopyCapped(source, buffer, max, "manifest too large");
        ReadOnlySpan<byte> original = buffer.GetBuffer().AsSpan(0, checked((int)buffer.Length));
        int bom = original.StartsWith((ReadOnlySpan<byte>)[0xef, 0xbb, 0xbf]) ? 3 : 0;
        var metadata = ReadManifest(ReadUtf8(original[bom..], "manifest.toml"));
        if (metadata.ContainsKey("from_name") || defaultSenderName(RequiredString(metadata, "from")) is not { } name)
        {
            target.Write(original);
            return original.Length;
        }

        // Snapshot the default into the bytes that the send intent binds.
        string prefix = TomlSerializer.Serialize(new TomlTable { ["from_name"] = name }, ArchiveToml.Default.TomlTable);
        byte[] field = Utf8.GetBytes(prefix.TrimEnd('\r', '\n') + "\n");
        Require(field.Length <= max - original.Length, "manifest too large");
        target.Write(original[..bom]);
        target.Write(field);
        target.Write(original[bom..]);
        return original.Length + field.Length;
    }

    private static TomlTable ReadManifest(string contents)
    {
        try
        {
            return TomlSerializer.Deserialize(contents, ArchiveToml.Default.TomlTable)
                ?? throw new InvalidDataException("invalid draft manifest");
        }
        catch (TomlException error)
        {
            throw new InvalidDataException(error.Message, error);
        }
    }

    private static (string Sender, string? SenderName, string[] Recipients) ParseManifest(string contents, ICollection<string> names)
    {
        var table = ReadManifest(contents);
        Only(table, "version", "from", "from_name", "to", "cc", "bcc", "subject", "reply_to", "in_reply_to", "references", "assets");
        Require(table.TryGetValue("version", out object? version) && version is long and 1, "unsupported archive version");
        string from = RequiredString(table, "from");
        Require(ValidAddress(from), "invalid sender");
        string? fromName = OptionalString(table, "from_name");
        Require(fromName is null or "" || SenderDisplayName.IsValid(fromName),
            "from_name must be empty or single-line text of 1–512 UTF-8 bytes");
        string[] to = Strings(table, "to", required: true);
        string[] cc = Strings(table, "cc");
        string[] bcc = Strings(table, "bcc");
        Require(to.Length != 0 && to.Length + cc.Length + bcc.Length <= 50, "recipient count out of range");
        string[] recipients = [.. to, .. cc, .. bcc];
        Require(recipients.All(ValidAddress), "invalid recipient");
        string subject = RequiredString(table, "subject");
        Require(NoLineBreak(subject) && Utf8.GetByteCount(subject) <= 998, "invalid subject");
        Require(NoLineBreak(OptionalString(table, "reply_to") ?? ""), "invalid reply_to");
        Require(NoLineBreak(OptionalString(table, "in_reply_to") ?? ""), "invalid in_reply_to");
        string[] references = Strings(table, "references");
        Require(references.Length <= 20 && references.All(NoLineBreak), "invalid references");
        Require(names.Contains("body.txt") || names.Contains("body.html"), "archive needs body.txt or body.html");
        ValidateAssets(table, names);
        return (from, fromName == "" ? null : fromName, recipients);
    }

    private static void ValidateAssets(TomlTable manifest, ICollection<string> names)
    {
        TomlTable[] assets = !manifest.TryGetValue("assets", out object? value) ? [] : value switch
        {
            TomlTableArray tables => [.. tables],
            TomlArray array => array.Select(x => x as TomlTable ?? throw new InvalidDataException("invalid asset declaration")).ToArray(),
            _ => throw new InvalidDataException("invalid asset declaration")
        };
        Require(assets.Length <= 32, "too many assets");
        var declared = new HashSet<string>(StringComparer.Ordinal);
        var cids = new HashSet<string>(StringComparer.Ordinal);
        foreach (var asset in assets)
        {
            Only(asset, "path", "content_type", "disposition", "cid", "filename");
            string path = RequiredString(asset, "path");
            SafeName(path);
            Require(path.StartsWith("assets/", StringComparison.Ordinal) && names.Contains(path), "missing or misplaced asset");
            Require(declared.Add(path), "duplicate asset declaration");
            string type = RequiredString(asset, "content_type");
            Require(NoLineBreak(type) && type.Contains('/'), "invalid asset content type");
            string disposition = RequiredString(asset, "disposition");
            Require(disposition is "inline" or "attachment", "invalid asset disposition");
            string? cid = OptionalString(asset, "cid");
            if (disposition == "inline")
            {
                Require(cid is not null, "inline asset requires cid");
                Require(cid!.Length > 0 && cid.IndexOfAny(['\r', '\n', '<', '>']) < 0 && cids.Add(cid), "invalid or duplicate cid");
            }
            string? filename = OptionalString(asset, "filename");
            Require(filename is null || filename.IndexOfAny(['\r', '\n', '/', '\\']) < 0, "invalid asset filename");
        }
        foreach (string name in names)
            Require(name is "manifest.toml" or "body.txt" or "body.html" || declared.Contains(name),
                $"undeclared archive entry: {name}");
    }

    private static void Only(TomlTable table, params string[] names)
    {
        foreach (string key in table.Keys)
            Require(names.Contains(key, StringComparer.Ordinal), $"unknown field `{key}`");
    }

    private static string RequiredString(TomlTable table, string key) =>
        OptionalString(table, key) ?? throw new InvalidDataException($"missing field `{key}`");

    private static string? OptionalString(TomlTable table, string key) =>
        !table.TryGetValue(key, out object? value) ? null :
        value as string ?? throw new InvalidDataException($"field `{key}` must be a string");

    private static string[] Strings(TomlTable table, string key, bool required = false)
    {
        if (!table.TryGetValue(key, out object? value) && !required) return [];
        if (value is not TomlArray array) throw new InvalidDataException($"field `{key}` must be an array");
        return array.Select(x => x as string ?? throw new InvalidDataException($"field `{key}` must contain strings")).ToArray();
    }

    private static bool ValidAddress(string value) => value.Contains('@') && NoLineBreak(value);
    private static bool NoLineBreak(string value) => value.IndexOfAny(['\r', '\n']) < 0;

    private static void Require(bool condition, string message)
    {
        if (!condition) throw new InvalidDataException(message);
    }
}

[TomlSerializable(typeof(TomlTable))]
internal partial class ArchiveToml : TomlSerializerContext;
