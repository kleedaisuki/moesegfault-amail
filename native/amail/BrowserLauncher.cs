using System.ComponentModel;
using System.Diagnostics;
using System.Text;

namespace Amail;

internal static class BrowserLauncher
{
    internal static bool Open(string url)
    {
        if (!Uri.TryCreate(url, UriKind.Absolute, out var parsed)
            || parsed.Scheme is not ("http" or "https"))
            return false;
        if (OperatingSystem.IsWindows())
        {
            try
            {
                using var process = Process.Start(new ProcessStartInfo(url) { UseShellExecute = true });
                return true;
            }
            catch (Exception error) when (error is Win32Exception or InvalidOperationException) { return false; }
        }
        if (OperatingSystem.IsMacOS())
            return Launch("/usr/bin/open", [url], waitForExit: true, terminal: false);
        return OpenUnix(url);
    }

    private static bool OpenUnix(string url)
    {
        string preferences = Environment.GetEnvironmentVariable("BROWSER") ?? "";
        foreach (string entry in preferences.Split(':'))
        {
            string[] command = entry.Split([' ', '\t', '\r', '\n', '\v', '\f'], StringSplitOptions.RemoveEmptyEntries);
            if (command.Length == 0)
                continue;
            bool formatted = false;
            var arguments = new List<string>();
            foreach (string argument in command.Skip(1))
                arguments.Add(Expand(argument, url, ref formatted));
            if (!formatted)
                arguments.Add(url);
            bool terminal = Path.GetFileName(command[0]) is "lynx" or "links" or "links2" or "elinks" or "w3m" or "netrik" or "retawq" or "browsh";
            if (Launch(command[0], arguments, waitForExit: terminal, terminal))
                return true;
        }
        return Launch("xdg-open", [url], waitForExit: false, terminal: false)
            || Launch("gio", ["open", url], waitForExit: false, terminal: false)
            || Launch("x-www-browser", [url], waitForExit: false, terminal: false);
    }

    private static string Expand(string argument, string url, ref bool formatted)
    {
        var result = new StringBuilder(argument.Length);
        for (int i = 0; i < argument.Length; i++)
        {
            char ch = argument[i];
            if (ch != '%' || i + 1 == argument.Length)
            {
                result.Append(ch);
                continue;
            }
            switch (argument[++i])
            {
                case 's': result.Append(url); formatted = true; break;
                case 'c': result.Append(':'); break;
                case '%': result.Append('%'); break;
                default: result.Append('%').Append(argument[i]); break;
            }
        }
        return result.ToString();
    }

    private static bool Launch(string command, IReadOnlyList<string> args, bool waitForExit, bool terminal)
    {
        var start = new ProcessStartInfo(command)
        {
            UseShellExecute = false,
            RedirectStandardInput = !terminal,
            RedirectStandardOutput = !terminal,
            RedirectStandardError = !terminal,
        };
        foreach (string argument in args)
            start.ArgumentList.Add(argument);
        try
        {
            if (Process.Start(start) is not { } process)
                return false;
            if (!waitForExit)
            {
                _ = ConsumeAsync(process);
                return true;
            }
            if (!terminal)
                return ConsumeAsync(process).GetAwaiter().GetResult() == 0;
            using (process)
            {
                process.WaitForExit();
                return process.ExitCode == 0;
            }
        }
        catch (Exception error) when (error is Win32Exception or InvalidOperationException) { return false; }
    }

    private static async Task<int> ConsumeAsync(Process process)
    {
        using (process)
        {
            try
            {
                process.StandardInput.Close();
                await Task.WhenAll(process.StandardOutput.BaseStream.CopyToAsync(Stream.Null),
                    process.StandardError.BaseStream.CopyToAsync(Stream.Null), process.WaitForExitAsync());
                return process.ExitCode;
            }
            catch (IOException) { return -1; }
        }
    }
}
