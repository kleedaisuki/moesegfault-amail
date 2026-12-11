namespace Amail;

internal sealed class CommandSyntax(string message, string? usage = "amail [OPTIONS] <COMMAND>") : Exception(message)
{
    internal string Diagnostic => $"error: {Message}\n\n" +
        (usage is null ? "" : $"Usage: {usage}\n\n") + "For more information, try '--help'.\n";
}

internal sealed class DisplayText(string text, int code = 0) : Exception
{
    internal string Text { get; } = text;
    internal int Code { get; } = code;
}

internal sealed record CommandLine(
    string Name,
    string? Action,
    IReadOnlyList<string> Positionals,
    bool Human,
    bool Machine,
    IReadOnlyDictionary<string, List<string>> Options)
{
    internal bool Has(string option) => Options.ContainsKey(option);
    internal string? Option(string option) => Options.TryGetValue(option, out var values) ? values[0] : null;
    internal IReadOnlyList<string> Values(string option) => Options.TryGetValue(option, out var values) ? values : [];
    internal ulong WideNumber(string option, ulong fallback) => Option(option) is string value ? ulong.Parse(value, System.Globalization.CultureInfo.InvariantCulture) : fallback;
    internal uint Number(string option, uint fallback) => Option(option) is string value ? uint.Parse(value, System.Globalization.CultureInfo.InvariantCulture) : fallback;

    private enum Operand { Flag, Text, Path, Repeated, Number, Uuid }
    private sealed record Argument(string Name, Operand Type, params string[] Aliases);
    private sealed record Shape(string[] Required, string[] Optional, Argument[] Arguments, bool PathOperand = false)
    {
        public string Usage(string name, string? action) => $"amail {name}{(action is null ? "" : " " + action)}" +
            (Arguments.Length > 0 ? " [OPTIONS]" : "") +
            string.Concat(Required.Select(p => $" <{p}>")) +
            string.Concat(Optional.Select(p => $" [{p}]"));
    }

    private static Argument Text(string name, params string[] aliases) => new(name, Operand.Text, aliases);
    private static Argument FilePath(string name, params string[] aliases) => new(name, Operand.Path, aliases);
    private static Argument NumberArg(string name) => new(name, Operand.Number);
    private static Shape Empty() => new([], [], []);
    private static Shape Args(string required, params Argument[] arguments) => new([required], [], arguments);
    private static Shape PathArgs(string required, params Argument[] arguments) => new([required], [], arguments, PathOperand: true);
    private static Shape Flags(params Argument[] arguments) => new([], [], arguments);
    private static Argument Flag(string name) => new(name, Operand.Flag);
    private static Shape Login() => Flags(Flag("no-browser"), Flag("device-code"));
    private static readonly Dictionary<string, Shape> Commands = new(StringComparer.Ordinal)
    {
        ["discover"] = new([], ["TOPIC"], []),
        ["skill"] = new([], ["TOPIC"], [Flag("json")]),
        ["daemon status"] = Empty(),
        ["daemon stop"] = Empty(),
        ["_daemon"] = Empty(),
        ["_telemetry-flush"] = Flags(new Argument("attempt-id", Operand.Uuid)),
        ["auth login"] = Login(),
        ["auth status"] = Empty(),
        ["auth logout"] = Empty(),
        ["login"] = Login(),
        ["logout"] = Empty(),
        ["address list"] = Empty(),
        ["address add"] = Args("LOCAL_PART", Flag("tmp")),
        ["address delete"] = Args("ADDRESS"),
        ["profile list"] = Empty(),
        ["profile status"] = Empty(),
        ["profile create"] = Args("NAME"),
        ["profile activate"] = Args("NAME"),
        ["profile deactivate"] = Empty(),
        ["profile release"] = new([], ["NAME"], []),
        ["mailbox acquire"] = Args("ADDRESS", Text("mode")),
        ["mailbox status"] = Empty(),
        ["mailbox release"] = Args("ADDRESS"),
        ["mailbox export"] = Args("ADDRESS", FilePath("out", "o", "output")),
        ["billing status"] = Empty(),
        ["billing subscribe"] = Args("PLAN", Flag("no-browser"), Flag("device-code"), Text("idempotency-key"), NumberArg("wait-seconds")),
        ["billing manage"] = Flags(Flag("no-browser"), Flag("device-code"), Text("idempotency-key"), NumberArg("wait-seconds")),
        ["billing session"] = Args("ID", NumberArg("wait-seconds")),
        ["semantic status"] = Empty(),
        ["semantic enable"] = Empty(),
        ["semantic disable"] = Empty(),
        ["outcomes"] = Args("ID"),
        ["events"] = Flags(Text("message"), Text("kind"), Text("since"), NumberArg("limit"), Text("cursor")),
        ["sending-status"] = Empty(),
        ["send-status"] = Args("ID", Flag("local")),
        ["send-receipts"] = Flags(NumberArg("limit")),
        ["sync"] = Flags(NumberArg("limit"), Text("cursor"), Flag("all"), FilePath("out-dir")),
        ["search"] = Flags(Text("resume"), NumberArg("wait-seconds"), Text("mailbox"), Text("after"),
            Text("before"), Text("title"), Text("from"), Text("to"), Text("body"), new Argument("meta", Operand.Repeated),
            Text("semantic"), Flag("regex"), Flag("case-sensitive"), Flag("read"), Flag("unread"), NumberArg("limit"), Text("cursor")),
        ["get"] = Args("ID"),
        ["read"] = Args("ID", FilePath("out", "o"), Flag("unpack")),
        ["mark"] = Args("ID", Flag("read"), Flag("unread")),
        ["delete"] = Args("ID"),
        ["pack"] = PathArgs("DIRECTORY", FilePath("out", "o")),
        ["unpack"] = PathArgs("ARCHIVE", FilePath("out", "o")),
        ["send"] = PathArgs("ARCHIVE", Text("idempotency-key", "intent")),
        ["config"] = Empty(),
        ["config show"] = Empty(),
        ["config path"] = Empty(),
        ["config check"] = Empty(),
    };

    internal static CommandLine Parse(string[] args)
    {
        bool human = false, machine = false, positional = false;
        // Clap validates explicit flags at each level, then inherits both modes.
        bool humanAtLevel = false, machineAtLevel = false, conflictingModes = false;
        string? name = null, action = null;
        Shape? shape = null;
        List<string> operands = [];
        Dictionary<string, List<string>> options = new(StringComparer.Ordinal);
        for (int i = 0; i < args.Length; i++)
        {
            string token = args[i];
            if (!positional)
            {
                switch (token)
                {
                    case "--human":
                        if (humanAtLevel) throw new CommandSyntax("the argument '--human' cannot be used multiple times");
                        conflictingModes |= machineAtLevel;
                        human = humanAtLevel = true; continue;
                    case "--machine":
                        if (machineAtLevel) throw new CommandSyntax("the argument '--machine' cannot be used multiple times");
                        conflictingModes |= humanAtLevel;
                        machine = machineAtLevel = true; continue;
                    case "--yolo":
                        if (!options.TryAdd("yolo", [""]))
                            throw new CommandSyntax("the argument '--yolo' cannot be used multiple times");
                        continue;
                    case "--": positional = true; continue;
                    case "-h": case "--help":
                        throw new DisplayText(HelpText.Read(name is null ? [] : action is null ? [name] : [name, action]));
                    case "-V" or "--version" when name is null: throw new DisplayText($"amail {App.Version}\n");
                }
                if (token.StartsWith("-", StringComparison.Ordinal) && token.Length > 1)
                {
                    ParseOption(args, ref i, shape, options, name, action);
                    continue;
                }
            }
            if (positional && shape is null)
                throw ArgumentInsteadOfCommand(name, token);
            if (name is null)
            {
                name = token;
                humanAtLevel = machineAtLevel = false;
                if (name == "help")
                    throw new DisplayText(HelpText.Read(args[(i + 1)..]));
                if (name != "config")
                    Commands.TryGetValue(name, out shape);
                if (shape is null && !HasActions(name))
                    throw new CommandSyntax($"unrecognized subcommand '{name}'");
                continue;
            }
            if (shape is null && action is null)
            {
                if (token == "help")
                    throw new DisplayText(HelpText.Read([name, .. args[(i + 1)..]]));
                action = token;
                humanAtLevel = machineAtLevel = false;
                if (!Commands.TryGetValue($"{name} {action}", out shape))
                    throw new CommandSyntax($"unrecognized subcommand '{action}'", $"amail {name} [OPTIONS] <COMMAND>");
                continue;
            }
            operands.Add(token);
        }
        if (args.Length == 0)
            throw new DisplayText(HelpText.Read([]), 2);
        if (name is null)
            throw new CommandSyntax("a subcommand is required");
        if (conflictingModes)
            throw new CommandSyntax("the argument '--human' cannot be used with '--machine'");
        if (name == "config" && action is null)
            shape = Commands["config"];
        if (shape is null)
        {
            if (!machine)
                throw new DisplayText(HelpText.Read([name]), 2);
            throw new CommandSyntax("a subcommand is required", $"amail {name} [OPTIONS] <COMMAND>");
        }
        Validate(name, action, shape, operands, options);
        return new(name, action, operands, human, machine, options);
    }

    private static bool HasActions(string name) => Commands.Keys.Any(key => key.StartsWith(name + " ", StringComparison.Ordinal));

    private static CommandSyntax ArgumentInsteadOfCommand(string? group, string token)
    {
        bool known = token == "help" || (group is null
            ? Commands.ContainsKey(token) || HasActions(token)
            : Commands.ContainsKey($"{group} {token}"));
        string message = known
            ? $"unexpected argument '{token}' found\n\n  tip: subcommand '{token}' exists; to use it, remove the '--' before it"
            : $"unrecognized subcommand '{token}'";
        return new CommandSyntax(message, group is null ? "amail [OPTIONS] <COMMAND>" : $"amail {group} [OPTIONS] <COMMAND>");
    }

    private static void ParseOption(string[] args, ref int i, Shape? shape, Dictionary<string, List<string>> options, string? name, string? action)
    {
        string token = args[i];
        string body = token.StartsWith("--", StringComparison.Ordinal) ? token[2..] : token[1..];
        int equal = body.IndexOf('=');
        string flag = equal < 0 ? body : body[..equal];
        string? value = equal < 0 ? null : body[(equal + 1)..];
        if (equal < 0 && flag.Length > 1 && flag[0] == 'o' && token[1] != '-')
        {
            value = flag[1..];
            flag = "o";
        }
        bool longOption = token.StartsWith("--", StringComparison.Ordinal);
        var arg = shape?.Arguments.FirstOrDefault(a => longOption
            ? a.Name == flag || flag.Length > 1 && a.Aliases.Contains(flag)
            : flag.Length == 1 && a.Aliases.Contains(flag));
        string usage = shape?.Usage(name!, action) ?? (name is null ? "amail [OPTIONS] <COMMAND>" : $"amail {name} [OPTIONS] <COMMAND>");
        if (arg is null)
            throw new CommandSyntax($"unexpected argument '{token}' found", usage);
        if (arg.Type == Operand.Flag)
        {
            if (value is not null)
                throw new CommandSyntax($"unexpected value '{value}' for '--{arg.Name}'", usage);
            value = "";
        }
        else if (value is null)
        {
            if (i + 1 >= args.Length)
                throw new CommandSyntax($"a value is required for '{Descriptor(arg)}' but none was supplied", null);
            if (args[i + 1].StartsWith("-", StringComparison.Ordinal) && args[i + 1].Length > 1)
                throw new CommandSyntax($"unexpected argument '{args[i + 1]}' found", usage);
            value = args[++i];
        }
        if (arg.Type != Operand.Path && UnixArguments.HasRaw(value))
            throw new CommandSyntax($"invalid UTF-8 in '{Descriptor(arg)}'", usage);
        if (arg.Type == Operand.Number)
        {
            var culture = System.Globalization.CultureInfo.InvariantCulture;
            if (!ulong.TryParse(value, System.Globalization.NumberStyles.AllowLeadingSign, culture, out ulong number))
                throw new CommandSyntax($"invalid value '{value}' for '{Descriptor(arg)}': invalid digit found in string", null);
            if (flag != "wait-seconds" && number > uint.MaxValue)
                throw new CommandSyntax($"invalid value '{value}' for '{Descriptor(arg)}': {number} is not in 0..=4294967295", null);
        }
        if (arg.Type == Operand.Uuid && !Guid.TryParse(value, out _))
            throw new CommandSyntax($"invalid value '{value}' for '{Descriptor(arg)}': invalid UUID", null);
        if (!options.TryGetValue(arg.Name, out var values))
            options.Add(arg.Name, [value]);
        else if (arg.Type == Operand.Repeated)
            values.Add(value);
        else
            throw new CommandSyntax($"the argument '{Descriptor(arg)}' cannot be used multiple times", usage);
    }

    private static string Descriptor(Argument argument) => argument.Type == Operand.Flag
        ? $"--{argument.Name}" : $"--{argument.Name} <{argument.Name.Replace('-', '_').ToUpperInvariant()}>";

    private static void Validate(string name, string? action, Shape shape, List<string> operands, Dictionary<string, List<string>> options)
    {
        string usage = shape.Usage(name, action);
        bool missingOutput = (name is "read" or "pack" or "unpack" || name == "mailbox" && action == "export") && !options.ContainsKey("out");
        bool missingOperand = operands.Count < shape.Required.Length;
        if (missingOutput || missingOperand)
        {
            string missing = (missingOutput ? "\n  --out <OUT>" : "") + (missingOperand ? $"\n  <{shape.Required[operands.Count]}>" : "");
            if (missingOutput)
                usage = $"amail {name}{(action is null ? "" : " " + action)} --out <OUT> <{shape.Required[0]}>";
            throw new CommandSyntax("the following required arguments were not provided:" + missing, usage);
        }
        if (operands.Count > shape.Required.Length + shape.Optional.Length)
            throw new CommandSyntax($"unexpected argument '{operands[shape.Required.Length + shape.Optional.Length]}' found", usage);
        if (!shape.PathOperand && operands.Exists(UnixArguments.HasRaw))
            throw new CommandSyntax("invalid UTF-8 in command argument", usage);
        if (options.ContainsKey("read") && options.ContainsKey("unread"))
            throw new CommandSyntax("the argument '--read' cannot be used with '--unread'", usage);
        if (name == "billing")
        {
            if (action == "subscribe" && operands[0] is not ("free" or "lite" or "plus"))
                throw new CommandSyntax($"invalid value '{operands[0]}' for '<PLAN>'\n  [possible values: free, lite, plus]", null);
            if (action == "session" && !CanonicalV4(operands[0]))
                throw new CommandSyntax($"invalid value '{operands[0]}' for '<ID>': expected a canonical UUID v4", null);
            if (options.TryGetValue("idempotency-key", out var key) && !CanonicalV4(key[0]))
                throw new CommandSyntax($"invalid value '{key[0]}' for '--idempotency-key <IDEMPOTENCY_KEY>': expected a canonical UUID v4", null);
            if (options.TryGetValue("wait-seconds", out var seconds) && ulong.Parse(seconds[0], System.Globalization.CultureInfo.InvariantCulture) > 900)
                throw new CommandSyntax($"invalid value '{seconds[0]}' for '--wait-seconds <WAIT_SECONDS>': {seconds[0]} is not in 0..=900", null);
        }
        if (options.TryGetValue("mode", out var mode) && mode[0] is not ("read" or "write"))
            throw new CommandSyntax($"invalid value '{mode[0]}' for '--mode <MODE>'\n  [possible values: read, write]", null);
    }
    private static bool CanonicalV4(string value) => Guid.TryParseExact(value, "D", out var uuid) &&
        value[14] == '4' && uuid.ToString("D") == value;
}
