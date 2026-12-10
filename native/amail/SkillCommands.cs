#if !AMAIL_DAEMON
using System.Text.Json.Nodes;

namespace Amail;

internal static class SkillCommands
{
    private sealed record Topic(string Name, string Title, string Summary, string? Alias = null)
    {
        internal string Resource => $"Amail.Skill.{Alias ?? Name}.md";
        internal string Command => $"amail skill {Name}";
    }

    private static readonly Topic[] Topics =
    [
        new("overview", "Agent workflow", "Task authority, consent, and operation boundaries."),
        new("session", "Login and addresses", "Start a local or headless session and manage owned addresses.", "session-addresses"),
        new("mailbox", "Mailbox leases and policy", "Acquire, renew, or release a hold; inspect local policy.", "profiles"),
        new("search", "Search and continuation", "Narrow queries, page through results, and resume jobs.", "search-jobs"),
        new("archive", "ZIP draft and retrieval contract", "Prepare a draft or retrieve a message archive."),
        new("send", "Send and recover", "Persist an intent, send once, and recover uncertain outcomes.", "send-recovery"),
        new("reply", "Replies", "Find a proven relation and prepare a fresh reply.", "replies"),
        new("feedback", "Outcomes and events", "Inspect delivery feedback and owner-visible events."),
        new("billing", "Billing and resources", "Inspect limits and hand off subscription decisions."),
        new("privacy", "Privacy and indexing", "Understand data transfers, retention, and diagnostics."),
        new("workflows", "End-to-end workflows", "Follow a first report, inbox task, or follow-up."),
    ];

    internal static void Run(CommandOutput output, string? name, bool json)
    {
        if (name is null)
        {
            WriteCatalog(output, json);
            return;
        }

        Topic topic = Topics.FirstOrDefault(item => item.Name == name || item.Alias == name)
            ?? throw new CommandFailure("unknown_skill_topic", "list_skill_topics",
                $"unknown skill topic '{name}'; run `amail skill`");
        using var content = typeof(SkillCommands).Assembly.GetManifestResourceStream(topic.Resource)
            ?? throw new InvalidOperationException($"missing embedded skill topic '{topic.Name}'");
        using var reader = new StreamReader(content);
        if (!json)
        {
            output.Stdout.Write(reader.ReadToEnd());
            return;
        }

        var result = Envelope();
        result["topic"] = topic.Name;
        result["title"] = topic.Title;
        result["markdown"] = reader.ReadToEnd();
        output.Emit(result);
    }

    private static void WriteCatalog(CommandOutput output, bool json)
    {
        if (!json)
        {
            output.Raw("# amail skill");
            output.Raw("");
            output.Raw("Start with `amail skill overview`, then open the one guide needed for the task.");
            output.Raw("For a link like `references/search-jobs.md`, run `amail skill search-jobs`.");
            output.Raw("Use `amail discover` for machine capabilities and `amail COMMAND --help` for flags.");
            output.Raw("");
            foreach (var topic in Topics)
                output.Raw($"- `{topic.Command}` — {topic.Summary}");
            return;
        }

        var entries = new JsonArray();
        foreach (var topic in Topics)
        {
            entries.Add((JsonNode)new JsonObject
            {
                ["topic"] = topic.Name,
                ["title"] = topic.Title,
                ["summary"] = topic.Summary,
                ["command"] = topic.Command,
                ["aliases"] = topic.Alias is { } alias ? new JsonArray(JsonValue.Create(alias)) : new JsonArray(),
            });
        }
        var result = Envelope();
        result["topics"] = entries;
        output.Emit(result);
    }

    private static JsonObject Envelope() => new()
    {
        ["schema"] = "amail.skill.v1",
        ["version"] = App.Version,
    };
}
#endif
