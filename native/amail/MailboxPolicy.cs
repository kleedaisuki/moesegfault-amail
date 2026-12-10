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

internal sealed class MailboxPolicy
{
    private readonly record struct Rule(MailboxAction Allow, MailboxAction Forbid)
    {
        internal bool Allows(MailboxAction action, bool fallback) =>
            (Forbid & action) == 0 && ((Allow & action) == action || fallback);
    }

    private readonly bool fallback;
    private readonly Dictionary<string, Rule> mailboxes;

    internal static MailboxPolicy Permissive { get; } = new(true, new(StringComparer.Ordinal));

    internal bool HasRestrictions { get; }

    private MailboxPolicy(bool fallback, Dictionary<string, Rule> mailboxes)
    {
        this.fallback = fallback;
        this.mailboxes = mailboxes;
        HasRestrictions = !fallback || mailboxes.Values.Any(rule => rule.Forbid != 0);
    }

    internal bool Allows(string mailbox, MailboxAction action)
    {
        string key = CanonicalMailbox(mailbox);
        return mailboxes.TryGetValue(key, out Rule rule) ? rule.Allows(action, fallback) : fallback;
    }

    internal void Require(string mailbox, MailboxAction action)
    {
        if (Allows(mailbox, action)) return;
        string name = action.ToString().ToLowerInvariant();
        var details = new JsonObject { ["mailbox"] = mailbox, ["action"] = name };
        throw new CommandFailure("mailbox_policy_forbidden", "check_config", $"mailbox policy forbids {name} for {mailbox}", details);
    }

    internal static MailboxPolicy Parse(TomlTable root)
    {
        if (!root.TryGetValue("policy", out object? value)) return Permissive;
        TomlTable policy = Table(value, "policy");
        Only(policy, "policy", "default", "mailboxes");
        bool fallback = !policy.TryGetValue("default", out object? setting) ? true : setting switch
        {
            "allow" => true,
            "forbid" => false,
            _ => throw new InvalidDataException("policy.default must be 'allow' or 'forbid'"),
        };
        var mailboxes = new Dictionary<string, Rule>(StringComparer.Ordinal);
        if (!policy.TryGetValue("mailboxes", out object? entries)) return new(fallback, mailboxes);
        foreach (var (mailbox, entry) in Table(entries, "policy.mailboxes"))
        {
            string key = CanonicalMailbox(mailbox);
            string section = $"policy.mailboxes.{mailbox}";
            TomlTable rule = Table(entry, section);
            Only(rule, section, "allow", "forbid");
            if (!mailboxes.TryAdd(key, new(Names(rule, section, "allow"), Names(rule, section, "forbid"))))
                throw new InvalidDataException($"duplicate mailbox policy for {key}");
        }
        return new(fallback, mailboxes);
    }

    internal static string CanonicalMailbox(string mailbox)
    {
        int separator = mailbox.IndexOf('@');
        if (mailbox.Length > 254 || separator is < 1 or > 64 || separator == mailbox.Length - 1
            || mailbox.AsSpan(separator + 1).Contains('@') || !mailbox.AsSpan(separator + 1).Contains('.'))
            throw InvalidMailbox(mailbox);
        foreach (char ch in mailbox)
            if (ch is < '!' or > '~' or '<' or '>' or '"' or '(' or ')' or ',' or ';' or '\\' or '*' or '?')
                throw InvalidMailbox(mailbox);
        return mailbox.ToLowerInvariant();
    }

    private static InvalidDataException InvalidMailbox(string mailbox) =>
        new($"expected an exact mailbox address, got '{mailbox}'");

    private static TomlTable Table(object? value, string section) =>
        value as TomlTable ?? throw new InvalidDataException($"{section} must be a table");

    private static void Only(TomlTable table, string section, params string[] fields)
    {
        foreach (string key in table.Keys)
            if (!fields.Contains(key, StringComparer.Ordinal))
                throw new InvalidDataException($"unknown field {section}.{key}");
    }

    private static MailboxAction Names(TomlTable table, string section, string field)
    {
        if (!table.TryGetValue(field, out object? value)) return 0;
        if (value is not TomlArray names) throw new InvalidDataException($"{section}.{field} must be an array");
        MailboxAction result = 0;
        foreach (object? name in names)
        {
            MailboxAction action = name switch
            {
                "read" => MailboxAction.Read,
                "send" => MailboxAction.Send,
                "mark" => MailboxAction.Mark,
                "delete" => MailboxAction.Delete,
                "export" => MailboxAction.Export,
                "retire" => MailboxAction.Retire,
                _ => throw new InvalidDataException($"{section}.{field} contains an unknown mailbox action"),
            };
            if ((result & action) != 0) throw new InvalidDataException($"{section}.{field} contains duplicate action '{name}'");
            result |= action;
        }
        return result;
    }
}
