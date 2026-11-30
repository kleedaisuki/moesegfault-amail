using System.ComponentModel;
using System.Diagnostics;
using System.IO.Compression;
using System.Runtime.InteropServices;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.Win32.SafeHandles;

namespace Amail;

internal static partial class MailboxExport
{
    private static readonly JsonWriterOptions JsonOptions = new() { Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping };

    internal static async Task<JsonObject> RunAsync(MailApi api, string address, string output,
        CancellationToken cancellationToken = default)
    {
        if (Archive.Exists(output)) throw new IOException("export destination already exists");
        string temporary = Archive.TemporaryPath(output);
        try
        {
            ulong count = await WriteBundleAsync(api, address, temporary, cancellationToken);
            Publish(temporary, output);
            return new JsonObject
            {
                ["exported"] = true,
                ["address"] = address,
                ["path"] = CommandOutput.PathValue(output),
                ["messages"] = count
            };
        }
        finally { Archive.DeleteFile(temporary); }
    }

    private static async Task<ulong> WriteBundleAsync(MailApi api, string address, string temporary,
        CancellationToken cancellationToken)
    {
        JsonObject snapshot = ActiveSnapshot(await api.AddressesAsync(cancellationToken), address);
        var req = new JsonObject { ["mailbox"] = address, ["limit"] = 100 };
        var cursors = new HashSet<string>(StringComparer.Ordinal);
        var messages = new HashSet<string>(StringComparer.Ordinal);
        ulong count = 0;
        using var file = Archive.PrivateFile(temporary);
        using (var bundle = new ZipArchive(file, ZipArchiveMode.Create, leaveOpen: true))
        {
            while (true)
            {
                JsonObject page = await CompletePageAsync(api, req, cancellationToken);
                if (page["messages"] is not JsonArray summaries)
                    throw new InvalidDataException("invalid export page");
                foreach (JsonNode? summary in summaries)
                {
                    string id = SafeId(summary);
                    if (!messages.Add(id)) throw new InvalidDataException("mailbox export repeated a message");
                    byte[] archive = await api.ArchiveAsync(id, cancellationToken);
                    using (var entry = Archive.CreateEntry(bundle, $"messages/{id}.zip", CompressionLevel.NoCompression).Open())
                        await entry.WriteAsync(archive, cancellationToken);
                    WriteJson(bundle, $"messages/{id}.json", summary!);
                    count++;
                }

                string? cursor = String(page["next_cursor"]);
                if (cursor is null) break;
                if (cursor.Length == 0 || !cursors.Add(cursor))
                    throw new InvalidDataException("mailbox export repeated a cursor");
                req["cursor"] = cursor;
            }

            if (!JsonNode.DeepEquals(snapshot, ActiveSnapshot(await api.AddressesAsync(cancellationToken), address)))
                throw new InvalidDataException("mailbox lifetime changed during export");
            WriteJson(bundle, "manifest.json", new JsonObject
            {
                ["schema"] = "amail.mailbox-export.v1",
                ["mailbox"] = snapshot,
                ["message_count"] = count,
                ["exported_at"] = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()
            });
        }
        file.Flush(flushToDisk: true);
        return count;
    }

    private static async Task<JsonObject> CompletePageAsync(MailApi api, JsonObject request,
        CancellationToken cancellationToken)
    {
        long started = Stopwatch.GetTimestamp();
        SearchReply response = await api.SearchAsync(request, cancellationToken);
        while (response is SearchReply.Running job)
        {
            if (Stopwatch.GetElapsedTime(started) >= TimeSpan.FromMinutes(15))
                throw new TimeoutException("mailbox export search timed out");
            await Task.Delay(Min(job.RetryAfter, TimeSpan.FromSeconds(5)), cancellationToken);
            response = await api.PollSearchJobAsync(job.JobId, cancellationToken);
        }
        return (response as SearchReply.Complete)?.Results as JsonObject
            ?? throw new InvalidDataException("invalid export page");
    }

    private static JsonObject ActiveSnapshot(JsonNode? document, string address)
    {
        var candidates = Field(document, "addresses") as JsonArray;
        var row = candidates?.OfType<JsonObject>().FirstOrDefault(item => String(item["address"]) == address);
        if (row is null || String(row["state"]) != "active")
            throw new InvalidDataException("mailbox is not active or has already expired");
        if (String(row["kind"]) == "tmpaddr" && string.IsNullOrEmpty(String(row["generation"])))
            throw new InvalidDataException("temporary mailbox generation is unavailable");
        return new JsonObject
        {
            ["address"] = address,
            ["kind"] = row.ContainsKey("kind") ? row["kind"]?.DeepClone() : JsonValue.Create("mail"),
            ["generation"] = row["generation"]?.DeepClone(),
            ["expires_at"] = row["expires_at"]?.DeepClone()
        };
    }

    private static string SafeId(JsonNode? summary)
    {
        string id = String(Field(summary, "id")) ?? throw new InvalidDataException("message id missing");
        if (id.Length is 0 or > 128 || !id.All(ch => char.IsAsciiLetterOrDigit(ch) || ch is '-' or '_'))
            throw new InvalidDataException("unsafe message id in export");
        return id;
    }

    private static void WriteJson(ZipArchive bundle, string name, JsonNode contents)
    {
        using var stream = Archive.CreateEntry(bundle, name, CompressionLevel.NoCompression).Open();
        using var writer = new Utf8JsonWriter(stream, JsonOptions);
        contents.WriteTo(writer);
    }

    private static void Publish(string temporary, string output)
    {
        if (UnixArguments.HasRaw(temporary) || UnixArguments.HasRaw(output))
        {
            UnixPath.MoveFile(temporary, output);
            UnixPath.FlushDirectory(Path.GetDirectoryName(Path.GetFullPath(output))!);
            return;
        }
        if (OperatingSystem.IsWindows())
        {
            if (!CreateHardLink(output, temporary, 0))
                throw new IOException("publishing mailbox export without overwrite", new Win32Exception(Marshal.GetLastPInvokeError()));
            return;
        }
        if (Link(temporary, output) != 0)
            throw new IOException("publishing mailbox export without overwrite", new Win32Exception(Marshal.GetLastPInvokeError()));
        string parent = Path.GetDirectoryName(Path.GetFullPath(output))!;
        using var directory = OpenDirectory(parent, 0);
        if (directory.IsInvalid)
            throw new IOException("opening mailbox export directory", new Win32Exception(Marshal.GetLastPInvokeError()));
        RandomAccess.FlushToDisk(directory);
    }

    private static TimeSpan Min(TimeSpan a, TimeSpan b) => a <= b ? a : b;
    private static JsonNode? Field(JsonNode? node, string field) => node is JsonObject obj ? obj[field] : null;
    private static string? String(JsonNode? node) => node is JsonValue value && value.TryGetValue<string>(out var text) ? text : null;

    [LibraryImport("kernel32", EntryPoint = "CreateHardLinkW", StringMarshalling = StringMarshalling.Utf16, SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool CreateHardLink(string path, string targetPath, nint reserved);

    [LibraryImport("libc", EntryPoint = "link", StringMarshalling = StringMarshalling.Utf8, SetLastError = true)]
    private static partial int Link(string targetPath, string path);

    [LibraryImport("libc", EntryPoint = "open", StringMarshalling = StringMarshalling.Utf8, SetLastError = true)]
    private static partial SafeFileHandle OpenDirectory(string path, int flags);
}
