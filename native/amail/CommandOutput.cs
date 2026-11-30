using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace Amail;

internal sealed class UnrepresentableOutputPath : Exception;

internal static class HelpText
{
    private static readonly Lazy<JsonObject> Help = new(() => ReadCatalog("help.json"));

    internal static string Read(string[] command)
    {
        string key = string.Join(' ', command);
        if (Help.Value[key] is JsonValue entry)
            return entry.GetValue<string>();
        throw new CommandSyntax($"unrecognized subcommand '{command.LastOrDefault() ?? ""}'");
    }

    internal static void Discover(CommandOutput output, string? topic)
    {
        string prefix = (topic ?? "") + "\t";
        using var data = typeof(HelpText).Assembly.GetManifestResourceStream("discover.ndjson")
            ?? throw new InvalidOperationException("missing resource discover.ndjson");
        using var reader = new StreamReader(data);
        while (reader.ReadLine() is { } line)
        {
            if (!line.StartsWith(prefix, StringComparison.Ordinal))
                continue;
            string json = line[prefix.Length..];
            if (output.Human)
                output.Emit(JsonNode.Parse(json));
            else
                output.Raw(json);
            return;
        }
        throw new InvalidOperationException("unknown discovery topic; run `amail discover`");
    }

    private static JsonObject ReadCatalog(string name)
    {
        using var payload = typeof(HelpText).Assembly.GetManifestResourceStream(name)
            ?? throw new InvalidOperationException($"missing resource {name}");
        return (JsonObject)JsonNode.Parse(payload)!;
    }
}

internal sealed class CommandOutput(TextWriter stdout, TextWriter stderr, bool human, bool machine)
{
    private static readonly JsonWriterOptions Compact = new() { Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping };
    private static readonly JsonWriterOptions Pretty = new() { Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping, Indented = true };
    private static readonly (string Label, string Key)[] DetailFields =
    [
        ("ID", "id"), ("Mailbox", "mailbox"), ("From", "from"), ("To", "to"), ("Subject", "subject"),
        ("Received", "received_at"), ("Read", "read"), ("Size", "size_bytes"), ("Attachments", "has_attachments")
    ];

    internal TextWriter Stdout { get; } = stdout;
    internal TextWriter Stderr { get; } = stderr;
    internal bool Human { get; } = human;
    internal bool MachineMode { get; } = machine;

    // Rust finishes the file operation before trying to serialize a PathBuf.
    internal static string PathValue(string path) => UnixArguments.HasRaw(path)
        ? throw new UnrepresentableOutputPath() : path;

    internal void Raw(string line) => Stdout.WriteLine(line);
    internal void RawError(string line) => Stderr.WriteLine(line);
    internal void Event(string name, JsonNode? data)
    {
        if (MachineMode)
            Machine.Event(Stderr, name, data);
    }

    internal void Error(Exception error)
    {
        if (MachineMode)
            Event("error", Machine.ErrorRecord(error));
        else
            RawError("amail: " + error.Message);
    }

    internal void Emit(JsonNode? value)
    {
        if (Human && value is JsonObject data && data.ContainsKey("id") && data.ContainsKey("subject"))
            Raw(Detail(data));
        else
            Raw(Json(value, Human));
    }

    internal void EmitItems(JsonNode? value, params string[] keys)
    {
        if (value is not JsonObject summary)
        {
            Emit(value);
            return;
        }
        if (Human)
        {
            if (summary["addresses"] is JsonArray addresses)
                PrintAddresses(addresses);
            else if ((summary["messages"] ?? summary["items"]) is JsonArray messages)
                PrintMessages(messages, summary["next_cursor"]);
            else
                Emit(value);
            return;
        }
        JsonArray? items = keys.Select(k => summary[k]).OfType<JsonArray>().FirstOrDefault();
        if (items is null)
        {
            Emit(value);
            return;
        }
        foreach (var item in items)
            Emit(item);
        if (summary["next_cursor"] is JsonNode cursor)
            Emit(new JsonObject { ["next_cursor"] = cursor.DeepClone() });
    }

    internal static string Json(JsonNode? node, bool pretty = false)
    {
        if (node is null)
            return "null";
        var bytes = new System.Buffers.ArrayBufferWriter<byte>();
        using (var writer = new Utf8JsonWriter(bytes, pretty ? Pretty : Compact))
            node.WriteTo(writer);
        return Encoding.UTF8.GetString(bytes.WrittenSpan);
    }

    private static string Detail(JsonObject data)
    {
        IEnumerable<string> fields = DetailFields.Where(k => data.ContainsKey(k.Key))
            .Select(k => $"{k.Label,-16} {HumanValue(data[k.Key])}");
        IEnumerable<string> rest = data.Where(pair => !DetailFields.Any(k => k.Key == pair.Key))
            .OrderBy(pair => pair.Key, StringComparer.Ordinal)
            .Select(pair => $"{pair.Key,-16} {HumanValue(pair.Value)}");
        return string.Join('\n', fields.Concat(rest));
    }

    private void PrintAddresses(JsonArray values)
    {
        Heading($"{"ADDRESS",-40} {"STATE",-10} CREATED");
        foreach (var row in values)
            Raw($"{Field(row, "address"),-40} {Field(row, "state"),-10} {Field(row, "created_at")}");
        Raw($"{values.Count} address(es)");
    }

    private void PrintMessages(JsonArray values, JsonNode? cursor)
    {
        Heading($"{"ID",-36} {"RECEIVED",-20} {"READ",-6} {"FROM",-28} SUBJECT");
        foreach (var row in values)
        {
            var read = row?["read"] is JsonValue flag && flag.TryGetValue<bool>(out bool status) ? status ? "yes" : "no" : "—";
            Raw($"{Clip(Field(row, "id"), 36),-36} {Clip(Field(row, "received_at"), 20),-20} {read,-6} {Clip(Field(row, "from"), 28),-28} {Field(row, "subject")}");
        }
        if (cursor is JsonValue next && next.TryGetValue<string>(out string? text))
            Raw($"Next cursor: {Printable(text)}");
        Raw($"{values.Count} message(s)");
    }

    private void Heading(string heading) => Raw(!Console.IsOutputRedirected && Environment.GetEnvironmentVariable("NO_COLOR") is null
        ? $"\x1b[1;36m{heading}\x1b[0m" : heading);

    private static string HumanValue(JsonNode? node) => node is JsonValue v && v.TryGetValue<string>(out string? text)
        ? Printable(text) : Json(node);

    private static string Field(JsonNode? node, string key) => node is JsonObject row && row[key] is JsonValue v && v.TryGetValue<string>(out string? value)
        ? Printable(value) : "—";

    private static string Printable(string value) => string.Concat(value.EnumerateRunes()
        .Select(rune => Rune.IsControl(rune) ? $"\\u{rune.Value:x4}" : rune.ToString()));

    private static string Clip(string value, int size)
    {
        var runes = value.EnumerateRunes().Take(size + 1).ToArray();
        return runes.Length <= size ? value : string.Concat(runes.Take(size - 1).Select(rune => rune.ToString())) + "…";
    }
}
