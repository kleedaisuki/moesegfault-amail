using System.Globalization;
using System.Text;
using AngleSharp.Dom;
using AngleSharp.Html.Parser;

namespace Amail;

internal static class HtmlFallback
{
    private const int Width = 80;

    internal static string Render(string html)
    {
        var document = new HtmlParser().ParseDocument(html);
        var links = new List<string>();
        var output = new Lines(Width);
        if (document.Body is { } body) Children(body, output, links, 0);

        string[] result = output.Finish();
        var text = new StringBuilder();
        foreach (string line in result) text.Append(line).Append('\n');
        if (links.Count > 0)
        {
            if (result.Length > 0) text.Append('\n');
            for (int i = 0; i < links.Count; i++)
                text.Append('[').Append(i + 1).Append("]: ").Append(links[i]).Append('\n');
        }
        return text.ToString();
    }

    private static void Children(INode node, Lines output, List<string> links, int depth)
    {
        foreach (var child in node.ChildNodes)
            Visit(child, output, links, depth);
    }

    private static void Visit(INode node, Lines output, List<string> links, int depth)
    {
        if (node is IText text)
        {
            output.Text(text.Data);
            return;
        }
        if (node is not IElement element) return;
        if (depth > 512) throw new InvalidDataException("HTML draft nesting is too deep");

        switch (element.LocalName)
        {
            case "head" or "script" or "style" or "meta" or "link" or "input" or "wbr" or "hr":
                return;
            case "p":
                if (!element.ChildNodes.Any(child => ProjectsNode(child, depth + 1))) return;
                output.StartBlock();
                Children(element, output, links, depth + 1);
                output.EndBlock();
                return;
            case "div":
                if (!element.ChildNodes.Any(child => ProjectsNode(child, depth + 1))) return;
                output.Line();
                Children(element, output, links, depth + 1);
                output.Line();
                return;
            case "br":
                output.Break();
                return;
            case "pre":
                WritePre(element, output, links, depth + 1);
                return;
            case "blockquote":
                if (!element.ChildNodes.Any(child => ProjectsNode(child, depth + 1))) return;
                Prefixed(element, output, links, depth + 1, "> ", "> ", block: true);
                return;
            case "h1" or "h2" or "h3" or "h4":
                string prefix = new string('#', element.LocalName[1] - '0') + " ";
                Prefixed(element, output, links, depth + 1, prefix, prefix, block: true);
                return;
            case "ul" or "ol":
                WriteList(element, output, links, depth + 1);
                return;
            case "dl":
                WriteDescriptions(element, output, links, depth + 1);
                return;
            case "table":
                WriteTable(element, output, links, depth + 1);
                return;
            case "a":
                Linked(element, output, links, depth + 1);
                return;
            case "img":
                if (!string.IsNullOrEmpty(element.GetAttribute("src")) && element.GetAttribute("alt") is { Length: > 0 } alt)
                    output.Text($"[{alt}]");
                return;
            case "strong":
                Marked(element, output, links, depth + 1, "**");
                return;
            case "em" or "i" or "ins":
                Marked(element, output, links, depth + 1, "*");
                return;
            case "code":
                Marked(element, output, links, depth + 1, "`");
                return;
            case "s" or "del":
                output.Strike++;
                Children(element, output, links, depth + 1);
                output.Strike--;
                return;
            case "sup":
                if (element.ChildNodes.Length == 1 && element.FirstChild is IText source &&
                    Superscript(source.Data) is { } superscript)
                    output.Text(superscript);
                else
                {
                    output.Text("^{");
                    Children(element, output, links, depth + 1);
                    output.Text("}");
                }
                return;
        }
        Children(element, output, links, depth + 1);
    }

    private static void Marked(IElement element, Lines output, List<string> links, int depth, string mark)
    {
        output.Text(mark);
        Children(element, output, links, depth);
        output.Text(mark);
    }

    private static void Linked(IElement element, Lines output, List<string> links, int depth)
    {
        string? href = element.GetAttribute("href");
        if (href is null)
        {
            Children(element, output, links, depth);
            return;
        }
        if (!VisibleLink(element)) return;
        links.Add(href);
        int reference = links.Count;
        output.Text("[");
        Children(element, output, links, depth);
        output.Text($"][{reference}]");
    }

    private static bool VisibleLink(IElement root)
    {
        // html2text tests the projected children shallowly: a whitespace text
        // child is empty, but a container retaining that text is not.
        foreach (var node in root.ChildNodes)
        {
            if (node is IText text && !string.IsNullOrWhiteSpace(text.Data)) return true;
            if (node is IElement element)
            {
                if (element.LocalName is "script" or "style" or "head" or "link" or "meta" or "hr" or "input" or "wbr" or "br") continue;
                if (element.LocalName == "img")
                {
                    if (!string.IsNullOrEmpty(element.GetAttribute("src")) &&
                        !string.IsNullOrWhiteSpace(element.GetAttribute("alt"))) return true;
                    continue;
                }
                if (element.LocalName is "ol" or "dl")
                {
                    if (element.Children.Any(child => element.LocalName == "ol"
                        ? child.LocalName == "li" : child.LocalName is "dt" or "dd")) return true;
                    continue;
                }
                if (element.LocalName == "table")
                {
                    if (element.QuerySelector("tr > td, tr > th") is not null) return true;
                    continue;
                }
                if (element.ChildNodes.Any(child => ProjectsNode(child, 0))) return true;
            }
        }
        return false;
    }

    private static string? Superscript(string text)
    {
        const string super = "⁰¹²³⁴⁵⁶⁷⁸⁹";
        var result = new StringBuilder(text.Length);
        foreach (char item in text)
        {
            if (!char.IsAsciiDigit(item)) return null;
            result.Append(super[item - '0']);
        }
        return result.ToString();
    }

    private static void Prefixed(INode node, Lines output, List<string> links, int depth,
        string first, string rest, bool block, bool contentsOnly = true)
    {
        var sub = new Lines(Math.Max(1, output.Width - Measure(first)));
        if (contentsOnly) Children(node, sub, links, depth);
        else Visit(node, sub, links, depth);
        string[] result = sub.Finish();
        if (block) output.StartBlock();
        for (int i = 0; i < result.Length; i++)
            output.Add((i == 0 ? first : rest) + result[i]);
        if (block) output.EndBlock();
    }

    private static void WriteList(IElement element, Lines output, List<string> links, int depth)
    {
        bool ordered = element.LocalName == "ol";
        // html2text keeps every rendered unordered child, but only direct ordered list items.
        INode[] children = element.ChildNodes.Where(node => ProjectsNode(node, depth)).ToArray();
        if (children.Length == 0) return;
        INode[] items = ordered
            ? children.Where(node => node is IElement { LocalName: "li" }).ToArray()
            : children;
        output.StartBlock();
        if (!long.TryParse(element.GetAttribute("start"), NumberStyles.Integer, CultureInfo.InvariantCulture, out long start))
            start = 1;
        int prefixWidth = ordered ? Math.Max(Number(start).Length, Number(unchecked(start + items.Length - 1)).Length) + 2 : 2;

        for (int i = 0; i < items.Length; i++)
        {
            string prefix = ordered ? (Number(unchecked(start + i)) + ".").PadRight(prefixWidth) : "* ";
            Prefixed(items[i], output, links, depth, prefix, new string(' ', prefixWidth), block: false,
                contentsOnly: ordered);
        }
    }

    private static bool ProjectsNode(INode node, int depth)
    {
        if (node is IText) return true;
        if (node is not IElement element) return false;
        if (depth > 512) throw new InvalidDataException("HTML draft nesting is too deep");
        return element.LocalName switch
        {
            "head" or "script" or "style" or "meta" or "link" or "input" or "wbr" or "hr" => false,
            "img" => !string.IsNullOrEmpty(element.GetAttribute("src")) &&
                !string.IsNullOrEmpty(element.GetAttribute("alt")),
            "a" when element.HasAttribute("href") => VisibleLink(element),
            "li" or "em" or "i" or "ins" or "strong" or "s" or "del" or "code" or
                "h1" or "h2" or "h3" or "h4" or "pre" or "sup" or "br" => true,
            _ => element.ChildNodes.Any(child => ProjectsNode(child, depth + 1))
        };
    }

    private static string Number(long value) => value.ToString(CultureInfo.InvariantCulture);

    private static void WriteDescriptions(IElement element, Lines output, List<string> links, int depth)
    {
        output.StartBlock();
        foreach (var item in element.Children)
        {
            switch (item.LocalName)
            {
                case "dt":
                    Marked(item, output, links, depth, "*");
                    output.Line();
                    break;
                case "dd":
                    Prefixed(item, output, links, depth, "  ", "  ", block: false);
                    break;
            }
        }
    }

    private static void WritePre(IElement element, Lines output, List<string> links, int depth)
    {
        var sub = new Lines(output.Width, preformatted: true);
        Children(element, sub, links, depth);
        output.StartBlock();
        foreach (string line in sub.Finish()) output.Add(line);
        output.EndBlock();
    }

    private sealed record Cell(int Span, IElement Element);
    private sealed record Column(int Width, string[] Lines);

    private static void WriteTable(IElement element, Lines output, List<string> links, int depth)
    {
        var rows = new List<Cell[]>();
        foreach (var group in element.Children)
        {
            if (group.LocalName is not ("thead" or "tbody")) continue;
            foreach (var row in group.Children)
            {
                if (row.LocalName != "tr") continue;
                var columns = new List<Cell>();
                foreach (var cell in row.Children)
                {
                    if (cell.LocalName is not ("td" or "th")) continue;
                    int span = int.TryParse(cell.GetAttribute("colspan"), out int count) ? Math.Clamp(count, 1, output.Width) : 1;
                    columns.Add(new(span, cell));
                }
                if (columns.Count != 0) rows.Add([.. columns]);
            }
        }

        if (rows.Count == 0) return;
        int countColumns = rows.Max(row => row.Sum(cell => cell.Span));
        var sizes = new int[countColumns];
        var minima = new int[countColumns];
        foreach (var row in rows)
        {
            int column = 0;
            foreach (var cell in row)
            {
                var (size, minimum) = Estimate(cell.Element, depth);
                for (int i = 0; i < cell.Span; i++)
                {
                    sizes[column + i] = Math.Max(sizes[column + i], size / cell.Span);
                    minima[column + i] = Math.Max(minima[column + i], minimum / cell.Span);
                }
                column += cell.Span;
            }
        }

        bool vertical = minima.Sum() + countColumns - 1 > output.Width;
        int[] widths = vertical ? [] : AllocateWidths(sizes, minima, output.Width);
        int tableWidth = vertical ? output.Width : widths.Sum() + Math.Max(0, widths.Count(w => w != 0) - 1);
        if (tableWidth == 0) return;

        output.StartBlock();
        if (vertical)
        {
            output.Add(new string('─', tableWidth));
            foreach (var row in rows)
            {
                bool first = true;
                foreach (var cell in row)
                {
                    if (!first) output.Add(new string('/', tableWidth));
                    first = false;
                    var sub = new Lines(tableWidth);
                    Children(cell.Element, sub, links, depth);
                    foreach (string line in sub.Finish()) output.Add(line);
                }
            }
            return;
        }

        Column[]? previous = null;
        foreach (var row in rows)
        {
            var current = RenderRow(row, widths, links, depth);
            if (current.All(column => column.Lines.Length == 0)) continue;
            output.Add(TableRule(previous, current, tableWidth));
            WriteRow(current, output);
            previous = current;
        }
        output.Add(TableRule(previous, null, tableWidth));
    }

    private static (int Size, int Minimum) Estimate(INode node, int depth)
    {
        if (node is IText text)
        {
            int length = Measure(string.Join(' ', text.Data.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries)));
            if (text.Data.Length > 0 && char.IsWhiteSpace(text.Data[0])) length++;
            return (length, Math.Min(3, length));
        }
        if (node is not IElement element || depth > 512) return (0, 0);
        if (element.LocalName is "script" or "style" or "input" or "head") return (0, 0);
        if (element.LocalName == "br") return (1, 1);

        int size = 0;
        int minimum = 0;
        foreach (var child in node.ChildNodes)
        {
            var estimate = Estimate(child, depth + 1);
            size += estimate.Size;
            minimum = Math.Max(minimum, estimate.Minimum);
        }
        int prefix = element.LocalName switch
        {
            "img" when element.GetAttribute("alt") is { } alt && element.HasAttribute("src") => Measure(alt) + 2,
            "a" when element.HasAttribute("href") => 5,
            "dd" or "blockquote" or "ul" => 2,
            "ol" => 3,
            "h1" or "h2" or "h3" or "h4" => element.LocalName[1] - '0' + 1,
            _ => 0
        };
        return (size + prefix, minimum + Math.Min(5, prefix));
    }

    private static int[] AllocateWidths(int[] sizes, int[] minima, int width)
    {
        int total = sizes.Sum();
        if (total == 0) return sizes;
        var result = new int[sizes.Length];
        for (int i = 0; i < sizes.Length; i++)
            result[i] = Math.Min(sizes[i], Math.Max((int)((long)sizes[i] * width / total), minima[i]));
        for (int excess = result.Sum() + sizes.Length - 1 - width; excess > 0; excess--)
        {
            int widest = 0;
            for (int i = 1; i < sizes.Length; i++)
            {
                if ((result[i] - minima[i], result[i]).CompareTo((result[widest] - minima[widest], result[widest])) > 0)
                    widest = i;
            }
            if (result[widest] == 0) break;
            result[widest]--;
        }
        return result;
    }

    private static Column[] RenderRow(Cell[] row, int[] widths, List<string> links, int depth)
    {
        var result = new List<Column>();
        int i = 0;
        foreach (var cell in row)
        {
            int width = 0;
            for (int j = 0; j < cell.Span; j++) width += widths[i++];
            if (width == 0) continue;
            width += cell.Span - 1;
            var buffer = new Lines(width);
            Children(cell.Element, buffer, links, depth);
            result.Add(new(width, buffer.Finish()));
        }
        return [.. result];
    }

    private static void WriteRow(Column[] columns, Lines output)
    {
        int height = columns.Max(c => c.Lines.Length);
        for (int line = 0; line < height; line++)
        {
            var content = new StringBuilder();
            foreach (var c in columns)
            {
                if (content.Length != 0) content.Append('│');
                string value = line < c.Lines.Length ? c.Lines[line] : "";
                content.Append(value).Append(' ', Math.Max(0, c.Width - Measure(value)));
            }
            output.Add(content.ToString());
        }
    }

    private static string TableRule(Column[]? above, Column[]? below, int width)
    {
        if (above is not null) width = above.Sum(column => column.Width) + above.Length - 1;
        var rule = new string('─', width).ToCharArray();
        int position = -1;
        if (above is not null)
        {
            foreach (var column in above.AsSpan(0, above.Length - 1))
            {
                position += column.Width + 1;
                rule[position] = '┴';
            }
        }
        position = -1;
        if (below is not null)
        {
            foreach (var column in below.AsSpan(0, below.Length - 1))
            {
                position += column.Width + 1;
                if (position < width)
                    rule[position] = rule[position] == '┴' ? '┼' : '┬';
            }
        }
        return new string(rule);
    }

    private static int Measure(string value)
    {
        int width = 0;
        foreach (Rune rune in value.EnumerateRunes()) width += Measure(rune);
        return width;
    }

    private static int Measure(Rune rune)
    {
        var category = Rune.GetUnicodeCategory(rune);
        if (category is UnicodeCategory.NonSpacingMark or UnicodeCategory.EnclosingMark or
            UnicodeCategory.Format or UnicodeCategory.Control)
            return 0;
        return rune.Value is >= 0x1100 and <= 0x115f or 0x2329 or 0x232a or
            >= 0x2e80 and <= 0xa4cf and not 0x303f or >= 0xac00 and <= 0xd7a3 or
            >= 0xf900 and <= 0xfaff or >= 0xfe10 and <= 0xfe19 or >= 0xfe30 and <= 0xfe6f or
            >= 0xff01 and <= 0xff60 or >= 0xffe0 and <= 0xffe6 or >= 0x1f300 and <= 0x1faff or
            >= 0x20000 and <= 0x3fffd ? 2 : 1;
    }

    private sealed class Lines(int width, bool preformatted = false)
    {
        private readonly List<string> lines = [];
        private readonly StringBuilder inline = new();
        private bool block;
        private bool hasNonEmptyLine;
        private bool space;
        internal int Width => width;
        internal int Strike { get; set; }

        internal void Text(string value)
        {
            if (block)
            {
                if (!preformatted && string.IsNullOrWhiteSpace(value)) return;
                StartBlock();
            }
            foreach (Rune rune in value.EnumerateRunes())
            {
                if (preformatted)
                {
                    if (rune.Value == '\n') { Break(); continue; }
                    inline.Append(rune.ToString());
                }
                else if (Rune.IsWhiteSpace(rune) && Strike == 0)
                {
                    space = inline.Length != 0;
                    continue;
                }
                else
                {
                    if (space) inline.Append(' ');
                    inline.Append(rune.ToString());
                    space = false;
                }
                if (Strike > 0) inline.Append('\u0336');
            }
        }

        internal void Line() => Flush();

        // html2text commits block starts even for whitespace-only bodies; ends
        // defer their separator until the next non-whitespace inline content.
        internal void StartBlock()
        {
            Flush();
            if (hasNonEmptyLine) lines.Add("");
            block = false;
        }

        internal void EndBlock() => block = true;

        internal void Break()
        {
            if (Flush()) return;
            Add("");
            block = false;
        }

        internal void Add(string line)
        {
            hasNonEmptyLine |= line.Length != 0;
            lines.Add(line);
        }

        internal string[] Finish()
        {
            Flush();
            return [.. lines];
        }

        private bool Flush()
        {
            space = false;
            if (inline.Length == 0) return false;
            string value = inline.ToString();
            inline.Clear();
            if (preformatted)
            {
                if (value.Contains('\t')) WritePreformattedTabs(value);
                else if (value.TrimEnd() is { Length: > 0 } content)
                    foreach (string piece in SplitWidth(content, width)) Add(piece);
                return true;
            }

            int used = 0;
            var line = new StringBuilder();
            foreach (string word in value.Split(' ', StringSplitOptions.RemoveEmptyEntries))
            {
                int wordWidth = Measure(word);
                if (used > 0 && used + 1 + wordWidth > width)
                {
                    Add(line.ToString());
                    line.Clear();
                    used = 0;
                }
                if (wordWidth > width)
                {
                    foreach (string piece in SplitWidth(word, width))
                    {
                        if (line.Length != 0) Add(line.ToString());
                        line.Clear();
                        line.Append(piece);
                    }
                    used = Measure(line.ToString());
                }
                else
                {
                    if (line.Length > 0)
                    {
                        line.Append(' ');
                        used++;
                    }
                    line.Append(word);
                    used += wordWidth;
                }
            }
            if (line.Length > 0) Add(line.ToString());
            return true;
        }

        private void WritePreformattedTabs(string value)
        {
            var line = new StringBuilder();
            var word = new StringBuilder();
            int used = 0, pending = 0, wordWidth = 0;

            void WriteLine()
            {
                if (line.Length != 0) Add(line.ToString());
                line.Clear();
                used = 0;
            }

            void WriteWord()
            {
                if (word.Length == 0) return;
                int available = Math.Max(0, width - used);
                if (pending + wordWidth > available)
                {
                    if (pending >= available) pending -= available;
                    else
                    {
                        line.Append(' ', pending);
                        pending = 0;
                    }
                    WriteLine();
                }
                while (pending >= width)
                {
                    line.Append(' ', width);
                    WriteLine();
                    pending -= width;
                }
                line.Append(' ', pending);
                used += pending;
                pending = 0;
                foreach (Rune part in word.ToString().EnumerateRunes())
                {
                    int size = Measure(part);
                    if (used != 0 && used + size > width) WriteLine();
                    line.Append(part.ToString());
                    used += size;
                }
                word.Clear();
                wordWidth = 0;
            }

            foreach (Rune rune in value.EnumerateRunes())
            {
                int size = Measure(rune);
                if (!Rune.IsWhiteSpace(rune))
                {
                    word.Append(rune.ToString());
                    wordWidth += size;
                    continue;
                }
                WriteWord();
                if (rune.Value != '\t')
                {
                    if (used + pending + size > width)
                    {
                        WriteLine();
                        pending = 0;
                    }
                    pending += size;
                    continue;
                }
                if (used + pending >= width) { WriteLine(); pending = 0; }
                // Tab padding is committed; ordinary whitespace stays pending until the next word.
                int column = used + pending;
                int padding = Math.Min(8 - column % 8, width - column);
                line.Append(' ', padding);
                used += padding;
            }
            WriteWord();
            WriteLine();
        }

        private static IEnumerable<string> SplitWidth(string text, int limit)
        {
            var line = new StringBuilder();
            int used = 0;
            foreach (Rune rune in text.EnumerateRunes())
            {
                int size = Measure(rune);
                if (used != 0 && used + size > limit)
                {
                    yield return line.ToString();
                    line.Clear();
                    used = 0;
                }
                line.Append(rune.ToString());
                used += size;
            }
            yield return line.ToString();
        }
    }
}
