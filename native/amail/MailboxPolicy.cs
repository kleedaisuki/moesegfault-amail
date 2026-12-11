using System.Text.Json.Nodes;
using Tomlyn.Model;

namespace Amail;

[Flags]
internal enum MailboxAction
{
    Read = 1 << 0,
    Send = 1 << 1,
    Mark = 1 << 2,
    Delete = 1 << 3,
    Export = 1 << 4,
    Retire = 1 << 5,
}

internal readonly record struct MailboxLimits(long? MaxRecipients, long? MaxDraftBytes, long? MaxDailyDeliveries)
{
    internal bool HasLimits => MaxRecipients.HasValue || MaxDraftBytes.HasValue || MaxDailyDeliveries.HasValue;

    internal MailboxLimits Restrict(MailboxLimits other) =>
        new(Min(MaxRecipients, other.MaxRecipients), Min(MaxDraftBytes, other.MaxDraftBytes),
            Min(MaxDailyDeliveries, other.MaxDailyDeliveries));

    internal void Write(JsonObject json)
    {
        if (MaxRecipients is { } recipients) json["max_recipients"] = recipients;
        if (MaxDraftBytes is { } bytes) json["max_draft_bytes"] = bytes;
        if (MaxDailyDeliveries is { } deliveries) json["max_daily_deliveries"] = deliveries;
    }

    private static long? Min(long? left, long? right) => left is { } a && right is { } b ? Math.Min(a, b) : left ?? right;
}

internal sealed class MailboxParticipantFilter
{
    private readonly HashSet<string> addresses;

    internal MailboxParticipantFilter(bool defaultAllow, HashSet<string> addresses)
    {
        DefaultAllow = defaultAllow;
        this.addresses = addresses;
        Exceptions = Array.AsReadOnly(addresses.Order(StringComparer.Ordinal).ToArray());
    }

    internal bool DefaultAllow { get; }
    internal IReadOnlyList<string> Exceptions { get; }
    internal bool Restricts => !DefaultAllow || addresses.Count != 0;

    internal bool Allows(string address) =>
        MailboxPolicy.TryCanonicalParticipant(address) is { } canonical && (DefaultAllow ^ addresses.Contains(canonical));

    internal bool AllowsCanonical(string address) => DefaultAllow ^ addresses.Contains(address);
}

internal sealed class MailboxPolicy
{
    private const MailboxAction All = MailboxAction.Read | MailboxAction.Send | MailboxAction.Mark |
        MailboxAction.Delete | MailboxAction.Export | MailboxAction.Retire;

    private static readonly (string Name, MailboxAction Action)[] ActionNames =
    [
        ("read", MailboxAction.Read), ("send", MailboxAction.Send), ("mark", MailboxAction.Mark),
        ("delete", MailboxAction.Delete), ("export", MailboxAction.Export), ("retire", MailboxAction.Retire),
    ];

    private sealed record Rule(bool DefaultAllow, MailboxAction Actions, MailboxParticipantFilter? Readers,
        MailboxParticipantFilter? Recipients, MailboxLimits Limits, string? FromName = null)
    {
        internal MailboxAction Allowed
        {
            get
            {
                MailboxAction verbs = DefaultAllow ? All & ~Actions : Actions;
                return DefaultAllow ? verbs : Scope(Scope(verbs, MailboxAction.Read, Readers), MailboxAction.Send, Recipients);
            }
        }

        internal bool HasRestrictions => Allowed != All || Limits.HasLimits ||
            Readers?.Restricts == true || Recipients?.Restricts == true;

        private static MailboxAction Scope(MailboxAction verbs, MailboxAction action, MailboxParticipantFilter? scope) =>
            scope is null ? verbs : scope.Exceptions.Count == 0 ? verbs & ~action : verbs | action;
    }

    private readonly bool fallback;
    private readonly Dictionary<string, Rule> mailboxes;

    internal static MailboxPolicy Permissive { get; } = new(true, default, new(StringComparer.Ordinal));

    internal bool HasRestrictions { get; }
    internal MailboxLimits GlobalLimits { get; }
    internal Func<string, string?>? DefaultSenderName =>
        mailboxes.Values.Any(rule => rule.FromName is not null) ? FindSenderName : null;

    private MailboxPolicy(bool fallback, MailboxLimits limits, Dictionary<string, Rule> mailboxes)
    {
        this.fallback = fallback;
        this.mailboxes = mailboxes;
        GlobalLimits = limits;
        HasRestrictions = !fallback || limits.HasLimits || mailboxes.Values.Any(rule => rule.HasRestrictions);
    }

    internal bool Allows(string mailbox, MailboxAction action) => Allows(Find(mailbox), action);

    internal void Require(string mailbox, MailboxAction action)
    {
        if (!Allows(mailbox, action)) throw Forbidden(mailbox, action);
    }

    private bool Allows(Rule? rule, MailboxAction action) =>
        action != 0 && ((rule?.Allowed ?? (fallback ? All : 0)) & action) == action;

    private static CommandFailure Forbidden(string mailbox, MailboxAction action)
    {
        string name = action.ToString().ToLowerInvariant();
        return new("mailbox_policy_forbidden", "check_config", $"mailbox policy forbids {name} for {mailbox}",
            new JsonObject { ["mailbox"] = mailbox, ["action"] = name });
    }

    internal MailboxParticipantFilter? ReadFilter(string mailbox) => Find(mailbox)?.Readers;
    internal MailboxParticipantFilter? SendFilter(string mailbox) => Find(mailbox)?.Recipients;
    internal MailboxLimits LimitsFor(string mailbox) => Find(mailbox)?.Limits ?? default;
    internal MailboxLimits EffectiveLimitsFor(string mailbox) => GlobalLimits.Restrict(LimitsFor(mailbox));

    internal int RequireSend(string mailbox, IEnumerable<string> recipients, long draftBytes)
    {
        var rule = Find(mailbox);
        if (!Allows(rule, MailboxAction.Send)) throw Forbidden(mailbox, MailboxAction.Send);
        var limits = GlobalLimits.Restrict(rule?.Limits ?? default);
        RequireLimit(mailbox, "max_draft_bytes", draftBytes, limits.MaxDraftBytes);
        var scope = rule?.Recipients;
        var envelope = new HashSet<string>(StringComparer.Ordinal);
        foreach (string recipient in recipients)
        {
            string canonical = TryCanonicalParticipant(recipient) ??
                throw new CommandFailure("invalid_draft", "fix_input", "draft contains an invalid envelope recipient");
            if (scope is not null && !scope.AllowsCanonical(canonical))
                throw new CommandFailure("mailbox_policy_forbidden", "check_config",
                    $"mailbox policy forbids this envelope recipient for {mailbox}",
                    new JsonObject { ["mailbox"] = mailbox, ["action"] = "send", ["recipient"] = recipient });
            envelope.Add(canonical);
        }
        RequireLimit(mailbox, "max_recipients", envelope.Count, limits.MaxRecipients);
        return envelope.Count;
    }

    private static void RequireLimit(string mailbox, string resource, long actual, long? maximum)
    {
        if (maximum is not { } limit || actual <= limit) return;
        throw new CommandFailure("mailbox_policy_limit", "check_config", $"draft exceeds {resource} for {mailbox}",
            new JsonObject { ["mailbox"] = mailbox, ["limit_name"] = resource, ["limit"] = limit, ["actual"] = actual });
    }

    private Rule? Find(string mailbox) => mailboxes.GetValueOrDefault(CanonicalMailbox(mailbox));
    private string? FindSenderName(string mailbox) =>
        TryCanonicalParticipant(mailbox) is { } canonical ? mailboxes.GetValueOrDefault(canonical)?.FromName : null;

    internal JsonObject ToJson()
    {
        var entries = new JsonArray();
        foreach (var (address, rule) in mailboxes.OrderBy(entry => entry.Key, StringComparer.Ordinal))
        {
            var entry = new JsonObject { ["address"] = address, ["default"] = DefaultName(rule.DefaultAllow) };
            entry["actions"] = Strings(ActionNames.Where(x => (rule.Actions & x.Action) != 0).Select(x => x.Name));
            if (rule.Readers is { } readers) entry["read_from"] = Strings(readers.Exceptions);
            if (rule.Recipients is { } recipients) entry["send_to"] = Strings(recipients.Exceptions);
            if (rule.FromName is { } name) entry["from_name"] = name;
            rule.Limits.Write(entry);
            entries.Add((JsonNode)entry);
        }
        var result = new JsonObject { ["default"] = DefaultName(fallback), ["mailboxes"] = entries };
        GlobalLimits.Write(result);
        return result;
    }

    private static string DefaultName(bool allowed) => allowed ? "allow" : "forbid";

    private static JsonArray Strings(IEnumerable<string> values) =>
        new(values.Select(value => (JsonNode?)JsonValue.Create(value)).ToArray());

    internal static MailboxPolicy Parse(TomlTable root)
    {
        TomlTable settings = root.TryGetValue("policy", out var value) ? Table(value, "policy") : [];
        Only(settings, "policy", "default", "mailboxes", "max_recipients", "max_draft_bytes", "max_daily_deliveries");
        bool fallback = Default(settings, "policy", true);
        var mailboxes = new Dictionary<string, Rule>(StringComparer.Ordinal);
        if (settings.TryGetValue("mailboxes", out var previous))
            ReadLegacy(mailboxes, Table(previous, "policy.mailboxes"), fallback);
        if (root.TryGetValue("mailbox", out var blocks))
            ReadMailboxes(mailboxes, Mailboxes(blocks), fallback);
        return new(fallback, ReadLimits(settings, "policy"), mailboxes);
    }

    private static void ReadMailboxes(Dictionary<string, Rule> mailboxes, IEnumerable<TomlTable> blocks, bool fallback)
    {
        int index = 0;
        foreach (var settings in blocks)
        {
            string name = $"mailbox[{index++}]";
            Only(settings, name, "address", "default", "actions", "read_from", "send_to", "from_name",
                "max_recipients", "max_draft_bytes", "max_daily_deliveries");
            if (!settings.TryGetValue("address", out var raw) || raw is not string address)
                throw new InvalidDataException($"{name}.address must be an exact mailbox address");
            bool allow = Default(settings, name, fallback);
            Add(mailboxes, CanonicalMailbox(address), new(allow, Actions(settings, name, "actions"),
                Participants(settings, name, "read_from", allow), Participants(settings, name, "send_to", allow),
                ReadLimits(settings, name), SenderName(settings, name)));
        }
    }

    private static string? SenderName(TomlTable table, string name) =>
        !table.TryGetValue("from_name", out var value) ? null :
        value is string text && SenderDisplayName.IsValid(text) ? text :
        throw new InvalidDataException($"{name}.from_name must be single-line text of 1–512 UTF-8 bytes");

    private static void ReadLegacy(Dictionary<string, Rule> mailboxes, TomlTable settings, bool fallback)
    {
        foreach (var (address, value) in settings)
        {
            string name = $"policy.mailboxes.{address}";
            TomlTable rule = Table(value, name);
            Only(rule, name, "allow", "forbid");
            MailboxAction allow = Actions(rule, name, "allow");
            MailboxAction forbid = Actions(rule, name, "forbid");
            Add(mailboxes, CanonicalMailbox(address), new(fallback, fallback ? forbid : allow & ~forbid, null, null, default));
        }
    }

    private static void Add(Dictionary<string, Rule> mailboxes, string address, Rule rule)
    {
        if (!mailboxes.TryAdd(address, rule)) throw new InvalidDataException($"duplicate mailbox policy for {address}");
    }

    private static IEnumerable<TomlTable> Mailboxes(object? value) => value switch
    {
        TomlTableArray blocks => blocks,
        TomlArray inline => inline.Select(block => Table(block, "mailbox entry")),
        _ => throw new InvalidDataException("mailbox must be an array of tables"),
    };

    private static bool Default(TomlTable table, string name, bool fallback) =>
        !table.TryGetValue("default", out var value) ? fallback : value switch
        {
            "allow" => true,
            "forbid" => false,
            _ => throw new InvalidDataException($"{name}.default must be 'allow' or 'forbid'"),
        };

    private static MailboxLimits ReadLimits(TomlTable table, string name) =>
        new(Limit(table, name, "max_recipients"), Limit(table, name, "max_draft_bytes"),
            Limit(table, name, "max_daily_deliveries"));

    private static long? Limit(TomlTable table, string name, string key) =>
        !table.TryGetValue(key, out var value) ? null : value is long n && n >= 0 ? n :
            throw new InvalidDataException($"{name}.{key} must be a non-negative integer");

    private static MailboxParticipantFilter? Participants(TomlTable table, string name, string key, bool fallback)
    {
        if (!table.TryGetValue(key, out var value)) return null;
        if (value is not TomlArray list) throw new InvalidDataException($"{name}.{key} must be an array");
        var addresses = new HashSet<string>(StringComparer.Ordinal);
        foreach (object? item in list)
        {
            if (item is not string address || TryCanonicalParticipant(address) is not { } canonical)
                throw new InvalidDataException($"{name}.{key} must contain exact email addresses");
            if (!addresses.Add(canonical)) throw new InvalidDataException($"{name}.{key} contains duplicate address '{address}'");
        }
        return new(fallback, addresses);
    }

    private static MailboxAction Actions(TomlTable table, string name, string key)
    {
        if (!table.TryGetValue(key, out var value)) return 0;
        if (value is not TomlArray list) throw new InvalidDataException($"{name}.{key} must be an array");
        MailboxAction result = 0;
        foreach (object? entry in list)
        {
            var action = entry is string word ? Array.Find(ActionNames, item => item.Name == word).Action : 0;
            if (action == 0) throw new InvalidDataException($"{name}.{key} contains an unknown mailbox action");
            if ((result & action) != 0) throw new InvalidDataException($"{name}.{key} contains duplicate action '{entry}'");
            result |= action;
        }
        return result;
    }

    internal static string CanonicalMailbox(string mailbox)
    {
        if (mailbox.AsSpan().IndexOfAny('*', '?') < 0 && TryCanonicalParticipant(mailbox) is { } canonical)
            return canonical;
        throw new InvalidDataException($"expected an exact mailbox address, got '{mailbox}'");
    }

    // Match the worker's outbound address grammar and lowercased envelope.
    internal static string? TryCanonicalParticipant(string address)
    {
        int split = address.IndexOf('@');
        if (address.Length > 254 || split is < 1 or > 64 || split == address.Length - 1) return null;
        foreach (char ch in address)
            if (ch is < '!' or > '~' or '<' or '>' or '"' or '(' or ')' or ',' or ';' or '\\') return null;
        ReadOnlySpan<char> domain = address.AsSpan(split + 1);
        if (!domain.Contains('.') || domain.Contains('@') || !Labels(address.AsSpan(0, split), false)) return null;
        return Domain(domain) ? address.ToLowerInvariant() : null;
    }

    private static bool Domain(ReadOnlySpan<char> domain)
    {
        if (domain[0] != '[' || domain[^1] != ']') return Labels(domain, true);
        foreach (char ch in domain[1..^1])
            if (ch is > 'Z' and < '^') return false;
        return true;
    }

    private static bool Labels(ReadOnlySpan<char> value, bool domain)
    {
        foreach (var range in value.Split('.'))
        {
            var label = value[range];
            if (label.IsEmpty) return false;
            if (domain && (label.Length > 63 || !char.IsAsciiLetterOrDigit(label[0]) ||
                !char.IsAsciiLetterOrDigit(label[^1]))) return false;
            foreach (char ch in label)
                if (!char.IsAsciiLetterOrDigit(ch) && !"!#$%&'*+-/=?^_`{|}~".Contains(ch)) return false;
        }
        return true;
    }

    private static TomlTable Table(object? value, string name) =>
        value as TomlTable ?? throw new InvalidDataException($"{name} must be a table");

    private static void Only(TomlTable table, string name, params string[] fields)
    {
        foreach (string key in table.Keys)
            if (!fields.Contains(key, StringComparer.Ordinal)) throw new InvalidDataException($"unknown field {name}.{key}");
    }
}
