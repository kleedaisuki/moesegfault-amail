using System.Buffers;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using Microsoft.Win32.SafeHandles;

namespace Amail;

internal static partial class Platform
{
    private const UnixFileMode PrivateFileMode = UnixFileMode.UserRead | UnixFileMode.UserWrite;
    private const UnixFileMode PrivateDirectoryMode = PrivateFileMode | UnixFileMode.UserExecute;
    private const int Interrupted = 4;
    private static readonly UTF8Encoding StrictUtf8 = new(encoderShouldEmitUTF8Identifier: false, throwOnInvalidBytes: true);
    private static int CloseOnExec => OperatingSystem.IsMacOS() ? 0x01000000 : 0x00080000;

    internal static string ReadUtf8(string path)
    {
        if (!UnixPath.HasRaw(path))
            return StrictUtf8.GetString(File.ReadAllBytes(path));
        using var file = UnixPath.OpenRead(path);
        using var bytes = new MemoryStream();
        file.CopyTo(bytes);
        return StrictUtf8.GetString(bytes.GetBuffer().AsSpan(0, checked((int)bytes.Length)));
    }

    internal static string WorkingDirectoryForWire()
    {
        string directory = WorkingDirectory();
        if (UnixPath.HasRaw(directory))
            throw new IOException("path contains invalid UTF-8 characters");
        return directory;
    }

    internal static unsafe string WorkingDirectory()
    {
        string directory = Environment.CurrentDirectory;
        if (OperatingSystem.IsWindows() || !directory.Contains('\uFFFD'))
            return directory;
        byte* native = GetWorkingDirectory(null, OperatingSystem.IsMacOS() ? 1024u : 0u);
        if (native == null)
            throw NativeIOException("reading the working directory", Marshal.GetLastPInvokeError());
        try
        {
            return UnixArguments.Decode(MemoryMarshal.CreateReadOnlySpanFromNullTerminated(native));
        }
        finally { Free(native); }
    }

    internal static unsafe string[] LosslessArguments(string[] args)
    {
        // The managed entry point has already decoded argv. Inspect native
        // bytes only when it may have substituted the Unicode replacement character.
        if (OperatingSystem.IsWindows() || !Array.Exists(args, static arg => arg.Contains('\uFFFD')))
            return args;
        try
        {
            if (OperatingSystem.IsLinux())
            {
                byte[] commandLine = File.ReadAllBytes("/proc/self/cmdline");
                var native = new List<string>();
                int start = 0;
                for (int i = 0; i < commandLine.Length; i++)
                {
                    if (commandLine[i] != 0) continue;
                    native.Add(UnixArguments.Decode(commandLine.AsSpan(start, i - start)));
                    start = i + 1;
                }
                if (native.Count >= args.Length + 1)
                    return native.GetRange(native.Count - args.Length, args.Length).ToArray();
            }
            else if (OperatingSystem.IsMacOS())
            {
                byte** argv = *GetArgumentsMac();
                var native = new List<string>();
                for (int i = 0; argv[i] != null; i++)
                    native.Add(UnixArguments.Decode(MemoryMarshal.CreateReadOnlySpanFromNullTerminated(argv[i])));
                if (native.Count >= args.Length + 1)
                    return native.GetRange(native.Count - args.Length, args.Length).ToArray();
            }
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException)
        {
            // procfs is optional, but substituted arguments cannot be used as paths.
            throw Machine.InvalidInput("native command-line bytes are unavailable");
        }
        throw Machine.InvalidInput("native command-line arguments do not match the process");
    }

    internal static unsafe string? GetUtf8Environment(string name)
    {
        try
        {
            if (!OperatingSystem.IsWindows())
            {
                byte* value = GetEnvironmentVariableUnix(name);
                return value == null ? null : StrictUtf8.GetString(MemoryMarshal.CreateReadOnlySpanFromNullTerminated(value));
            }
            string? valueWindows = Environment.GetEnvironmentVariable(name);
            if (valueWindows is not null)
                _ = StrictUtf8.GetByteCount(valueWindows);
            return valueWindows;
        }
        catch (Exception error) when (error is DecoderFallbackException or EncoderFallbackException)
        {
            return null;
        }
    }

    internal static unsafe string? GetPathEnvironment(string name)
    {
        if (OperatingSystem.IsWindows())
            return Environment.GetEnvironmentVariable(name);
        byte* value = GetEnvironmentVariableUnix(name);
        return value == null ? null : UnixArguments.Decode(MemoryMarshal.CreateReadOnlySpanFromNullTerminated(value));
    }

    internal static void CreatePrivateDirectory(string path)
    {
        if (OperatingSystem.IsWindows())
            Directory.CreateDirectory(path);
        else
        {
            UnixPath.CreateDirectory(path, privateDirectory: true);
            ProtectDirectory(path);
        }
    }

    internal static void ProtectDirectory(string path)
    {
        if (!OperatingSystem.IsWindows())
            UnixPath.SetMode(path, PrivateDirectoryMode);
    }

    internal static void ProtectFile(string path)
    {
        if (!OperatingSystem.IsWindows())
            UnixPath.SetMode(path, PrivateFileMode);
    }

    internal static FileStream CreatePrivateFile(string path, FileShare share = FileShare.Read)
    {
        if (UnixPath.HasRaw(path))
            return UnixPath.CreateFile(path);
        var options = new FileStreamOptions { Mode = FileMode.CreateNew, Access = FileAccess.Write, Share = share };
        if (!OperatingSystem.IsWindows())
            options.UnixCreateMode = PrivateFileMode;
        return new FileStream(path, options);
    }

    internal static void FlushDirectory(string path)
    {
        if (OperatingSystem.IsWindows())
            return;
        int fd = Open(path, CloseOnExec);
        if (fd < 0)
            throw NativeIOException($"opening {path}", Marshal.GetLastPInvokeError());
        using var directory = new SafeFileHandle(fd, ownsHandle: true);
        const int fullFsync = 51;
        while ((OperatingSystem.IsMacOS() ? Fcntl(directory, fullFsync) : Fsync(directory)) != 0)
        {
            int error = Marshal.GetLastPInvokeError();
            if (error != Interrupted)
                throw NativeIOException($"flushing {path}", error);
        }
    }

    internal static FileStream Lock(string path, bool wait = true)
        => AcquireLock(path, wait) ?? throw new IOException($"lock is held: {path}");

    internal static FileStream? TryLock(string path) => AcquireLock(path, wait: false);

    private static FileStream? AcquireLock(string path, bool wait)
    {
        SafeFileHandle handle = OperatingSystem.IsWindows()
            ? File.OpenHandle(path, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.ReadWrite | FileShare.Delete)
            : OpenUnixLockFile(path);
        try
        {
            bool locked = OperatingSystem.IsWindows() ? LockWindows(handle, wait) : LockUnix(handle, wait);
            if (locked)
                return new FileStream(handle, FileAccess.ReadWrite);
            handle.Dispose();
            return null;
        }
        catch
        {
            handle.Dispose();
            throw;
        }
    }

    private static SafeFileHandle OpenUnixLockFile(string path)
    {
        if (UnixPath.HasRaw(path))
            return UnixPath.OpenLockFile(path);
        // Open existing files without FileShare's implicit flock. Creation uses
        // CreateNew so no concurrent owner can ever be truncated.
        const int readWrite = 2, notFound = 2;
        int flags = readWrite | CloseOnExec;
        int fd = Open(path, flags);
        if (fd >= 0)
            return new SafeFileHandle(fd, ownsHandle: true);
        int error = Marshal.GetLastPInvokeError();
        if (error != notFound)
            throw NativeIOException($"opening {path}", error);
        try
        {
            using var file = CreatePrivateFile(path);
        }
        catch (IOException) when (File.Exists(path))
        {
            // A concurrent opener created the same lock inode.
        }
        fd = Open(path, flags);
        return fd >= 0 ? new SafeFileHandle(fd, ownsHandle: true)
            : throw NativeIOException($"opening {path}", Marshal.GetLastPInvokeError());
    }

    private static bool LockUnix(SafeFileHandle handle, bool wait)
    {
        // FileStream.Lock uses POSIX record locking, not the Rust daemon's flock.
        const int exclusive = 2, nonBlocking = 4;
        int wouldBlock = OperatingSystem.IsMacOS() ? 35 : 11;
        while (Flock(handle, exclusive | (wait ? 0 : nonBlocking)) != 0)
        {
            int error = Marshal.GetLastPInvokeError();
            if (!wait && error == wouldBlock)
                return false;
            if (error != Interrupted)
                throw NativeIOException("acquiring native file lock", error);
        }
        return true;
    }

    private static bool LockWindows(SafeFileHandle handle, bool wait)
    {
        const uint exclusive = 2, failImmediately = 1;
        const int lockViolation = 33;
        var offset = new Overlapped();
        // fs2 locks the entire 64-bit range starting at offset zero.
        if (LockFileEx(handle, exclusive | (wait ? 0 : failImmediately), 0, uint.MaxValue, uint.MaxValue, ref offset) != 0)
            return true;
        int error = Marshal.GetLastPInvokeError();
        if (!wait && error == lockViolation)
            return false;
        throw NativeIOException("acquiring native file lock", error);
    }

    private static IOException NativeIOException(string operation, int error)
        => new(operation, new Win32Exception(error));

    internal static string TerminalId(RuntimeConfig config)
    {
        string fingerprint = TerminalFingerprint();
        string name = Convert.ToHexStringLower(SHA256.HashData(StrictUtf8.GetBytes(fingerprint)));
        string directory = Path.Combine(config.StateHome, "terminals");
        CreatePrivateDirectory(directory);
        using var tokenFile = Lock(Path.Combine(directory, name));
        using var reader = new StreamReader(tokenFile, StrictUtf8, detectEncodingFromByteOrderMarks: false, leaveOpen: true);
        string token = reader.ReadToEnd();
        if (token.Length == 0)
        {
            token = Guid.NewGuid().ToString("D");
            tokenFile.Position = 0;
            tokenFile.Write(StrictUtf8.GetBytes(token));
            tokenFile.Flush(flushToDisk: true);
        }
        string guid = token.StartsWith("urn:uuid:", StringComparison.Ordinal) ? token[9..] : token;
        if (guid.Length != guid.Trim().Length
            || !(Guid.TryParseExact(guid, "D", out _) || Guid.TryParseExact(guid, "N", out _)
                 || Guid.TryParseExact(guid, "B", out _)))
            throw new InvalidDataException("invalid private terminal identity");
        return token;
    }

    private static string TerminalFingerprint()
    {
        string? explicitId = OperatingSystem.IsWindows()
            ? ExplicitTerminalWindows()
            : ExplicitTerminalUnix();
        if (explicitId is not null)
            return $"explicit:{explicitId}";
        string pane = GetUtf8Environment("TMUX_PANE") ?? "";
        if (OperatingSystem.IsWindows())
        {
            nint window = GetConsoleWindow();
            string session = GetUtf8Environment("WT_SESSION") ?? "";
            if (window == 0 && session.Length == 0)
                throw new IOException("cannot identify this terminal; set a stable AMAIL_TERMINAL_ID");
            return $"windows:0x{(nuint)window:x}:{session}:{pane}";
        }
        int sid = GetSessionId(0);
        if (sid < 0)
            throw new IOException("cannot determine terminal session");
        return FormattableString.Invariant($"unix:{sid}:{pane}");
    }

    private static string? ExplicitTerminalWindows()
    {
        string? explicitId = Environment.GetEnvironmentVariable("AMAIL_TERMINAL_ID");
        if (explicitId is null)
            return null;
        if (explicitId.Length == 0)
            throw new InvalidDataException("AMAIL_TERMINAL_ID must not be empty");

        var quoted = new StringBuilder().Append('"');
        ReadOnlySpan<char> suffix = explicitId;
        while (!suffix.IsEmpty)
        {
            if (Rune.DecodeFromUtf16(suffix, out Rune rune, out int consumed) == OperationStatus.Done)
            {
                AppendDebugRune(quoted, rune);
                suffix = suffix[consumed..];
            }
            else
            {
                quoted.Append('\\').Append(FormattableString.Invariant($"u{{{(int)suffix[0]:X}}}"));
                suffix = suffix[1..];
            }
        }
        return quoted.Append('"').ToString();
    }

    private static unsafe string? ExplicitTerminalUnix()
    {
        // Rust OsStr distinguishes raw environment bytes from Unicode replacement characters.
        byte* value = GetEnvironmentVariableUnix("AMAIL_TERMINAL_ID");
        if (value == null)
            return null;
        ReadOnlySpan<byte> suffix = MemoryMarshal.CreateReadOnlySpanFromNullTerminated(value);
        if (suffix.IsEmpty)
            throw new InvalidDataException("AMAIL_TERMINAL_ID must not be empty");

        var quoted = new StringBuilder().Append('"');
        while (!suffix.IsEmpty)
        {
            if (Rune.DecodeFromUtf8(suffix, out Rune rune, out int consumed) == OperationStatus.Done)
            {
                AppendDebugRune(quoted, rune);
                suffix = suffix[consumed..];
            }
            else
            {
                quoted.Append('\\').Append(FormattableString.Invariant($"x{suffix[0]:X2}"));
                suffix = suffix[1..];
            }
        }
        return quoted.Append('"').ToString();
    }

    private static void AppendDebugRune(StringBuilder quoted, Rune character)
    {
        switch (character.Value)
        {
            case 0: quoted.Append('\\').Append('0'); return;
            case '\n': quoted.Append('\\').Append('n'); return;
            case '\r': quoted.Append('\\').Append('r'); return;
            case '\t': quoted.Append('\\').Append('t'); return;
            case '"': quoted.Append('\\').Append('"'); return;
            case '\\': quoted.Append('\\').Append('\\'); return;
        }
        if (character.Value is >= 0x20 and <= 0x7e || !TerminalEscapes.UnicodeEscape(character.Value))
            quoted.Append(character);
        else
            quoted.Append('\\').Append(FormattableString.Invariant($"u{{{character.Value:x}}}"));
    }

#if AMAIL_CLIENT
    internal static StartupProcess SpawnDaemon(RuntimeConfig config)
#else
    internal static void SpawnDaemon(RuntimeConfig config)
#endif
    {
#if AMAIL_CLIENT
        string path = CompanionPath();
#else
        string path = Environment.ProcessPath ?? throw new IOException("resolving amail executable");
#endif
#if AMAIL_CLIENT
        return OperatingSystem.IsWindows() ? SpawnWindows(path) : SpawnUnix(path, config.Home);
#else
        if (OperatingSystem.IsWindows())
            SpawnWindows(path);
        else
            SpawnUnix(path, config.Home);
#endif
    }

#if AMAIL_CLIENT
    private static string CompanionPath()
    {
        string current = Environment.ProcessPath ?? throw new IOException("resolving amail executable");
        string path = Path.Combine(Path.GetDirectoryName(current)!, OperatingSystem.IsWindows() ? "amaild.exe" : "amaild");
        if (!File.Exists(path))
            throw new IOException("amaild is missing from this installation; reinstall the matching amail bundle");
        return path;
    }

    internal sealed class StartupProcess(int pid, nint handle) : IDisposable
    {
        private bool exited;

        internal bool HasExited
        {
            get
            {
                if (exited) return true;
                exited = handle != 0 ? WaitForSingleObject(handle, 0) == 0 : WaitPid(pid, out _, 1) == pid;
                return exited;
            }
        }

        public void Dispose()
        {
            if (handle != 0) _ = CloseHandle(handle);
        }
    }

    internal static int RunCompanion(string[] arguments) => RunCompanion(arguments, replace: false);

    internal static int ExecuteCompanion(string[] arguments) => RunCompanion(arguments, replace: true);

    private static int RunCompanion(string[] arguments, bool replace)
    {
        string path = CompanionPath();
        string[] command = [path, "_client", App.Version, .. arguments];
        if (!OperatingSystem.IsWindows())
            return RunUnix(command, replace);
        var start = new System.Diagnostics.ProcessStartInfo(path) { UseShellExecute = false };
        foreach (string value in command[1..])
            start.ArgumentList.Add(value);
        using var process = System.Diagnostics.Process.Start(start) ?? throw new IOException("starting amaild");
        process.WaitForExit();
        return process.ExitCode;
    }

    private static unsafe int RunUnix(string[] arguments, bool replace)
    {
        byte*** environment = OperatingSystem.IsMacOS()
            ? GetEnvironmentMac()
            : (byte***)NativeLibrary.GetExport(NativeLibrary.GetMainProgramHandle(), "environ");
        var pinned = new GCHandle[arguments.Length];
        byte** native = stackalloc byte*[arguments.Length + 1];
        try
        {
            for (int i = 0; i < arguments.Length; i++)
            {
                pinned[i] = GCHandle.Alloc(StrictUtf8.GetBytes(arguments[i] + '\0'), GCHandleType.Pinned);
                native[i] = (byte*)pinned[i].AddrOfPinnedObject();
            }
            native[arguments.Length] = null;
            if (replace)
            {
                _ = Execve(native[0], native, *environment);
                throw NativeIOException("executing amaild", Marshal.GetLastPInvokeError());
            }
            int error = PosixSpawn(out int pid, native[0], 0, 0, native, *environment);
            if (error != 0)
                throw NativeIOException("starting amaild", error);
            int status;
            while (WaitPid(pid, out status, 0) < 0)
            {
                error = Marshal.GetLastPInvokeError();
                if (error != Interrupted)
                    throw NativeIOException("waiting for amaild", error);
            }
            return (status & 0x7f) == 0 ? (status >> 8) & 0xff : 128 + (status & 0x7f);
        }
        finally
        {
            foreach (GCHandle handle in pinned)
                if (handle.IsAllocated) handle.Free();
        }
    }

    [LibraryImport("libc", EntryPoint = "waitpid", SetLastError = true)]
    private static partial int WaitPid(int pid, out int status, int options);

    [LibraryImport("libc", EntryPoint = "execve", SetLastError = true)]
    private static unsafe partial int Execve(byte* path, byte** arguments, byte** environment);

    [LibraryImport("kernel32.dll")]
    private static partial uint WaitForSingleObject(nint handle, uint milliseconds);
#endif

#if AMAIL_CLIENT
    private static unsafe StartupProcess SpawnUnix(string path, string home)
#else
    private static unsafe void SpawnUnix(string path, string home)
#endif
    {
        // ProcessStartInfo round-trips the Unix environment through UTF-16.
        byte*** environment = OperatingSystem.IsMacOS()
            ? GetEnvironmentMac()
            : (byte***)NativeLibrary.GetExport(NativeLibrary.GetMainProgramHandle(), "environ");
        byte[] executable = StrictUtf8.GetBytes(path + '\0');
        byte[] homePath = UnixPath.Encode(home);
#if AMAIL_CLIENT
        byte[] script = StrictUtf8.GetBytes($"AMAIL_HOME=\"$2\" exec \"$1\" _client {App.Version} _daemon </dev/null >/dev/null 2>&1\0");
#else
        byte[] script = "AMAIL_HOME=\"$2\" exec \"$1\" _daemon </dev/null >/dev/null 2>&1\0"u8.ToArray();
#endif
        fixed (byte* shell = "/bin/sh"u8, flag = "-c"u8, program = executable, directory = homePath, redirect = script)
        {
            byte** args = stackalloc byte*[] { shell, flag, redirect, shell, program, directory, null };
            int error = PosixSpawn(out int pid, shell, 0, 0, args, *environment);
            if (error != 0)
                throw NativeIOException("starting amail daemon", error);
#if AMAIL_CLIENT
            return new StartupProcess(pid, 0);
#endif
        }
    }

#if AMAIL_CLIENT
    private static unsafe StartupProcess SpawnWindows(string executable)
#else
    private static unsafe void SpawnWindows(string executable)
#endif
    {
        const uint createNoWindow = 0x08000000;
#if AMAIL_CLIENT
        char[] command = $"amaild _client {App.Version} _daemon\0".ToCharArray();
#else
        Span<char> command = stackalloc char[] { 'a', 'm', 'a', 'i', 'l', ' ', '_', 'd', 'a', 'e', 'm', 'o', 'n', '\0' };
#endif
        var startup = new StartupInfo { Size = (uint)sizeof(StartupInfo) };
        fixed (char* arguments = command)
        {
            // Do not inherit handles, including a caller's capture pipes.
            if (CreateProcess(executable, arguments, 0, 0, 0, createNoWindow, 0, 0, ref startup, out var process) == 0)
                throw NativeIOException("starting amail daemon", Marshal.GetLastPInvokeError());
            _ = CloseHandle(process.Thread);
#if AMAIL_CLIENT
            return new StartupProcess(0, process.Process);
#else
            _ = CloseHandle(process.Process);
#endif
        }
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Overlapped
    {
        internal nuint Internal, InternalHigh;
        internal uint Offset, OffsetHigh;
        internal nint Event;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct StartupInfo
    {
        internal uint Size;
        internal nint Reserved, Desktop, Title;
        internal uint X, Y, XSize, YSize, XCountChars, YCountChars, FillAttribute, Flags;
        internal ushort ShowWindow, ReservedCount;
        internal nint Reserved2, StdInput, StdOutput, StdError;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct ProcessInformation
    {
        internal nint Process, Thread;
        internal uint ProcessId, ThreadId;
    }

    [LibraryImport("libc", EntryPoint = "open", StringMarshalling = StringMarshalling.Utf8, SetLastError = true)]
    private static partial int Open(string path, int flags);

    [LibraryImport("libc", EntryPoint = "flock", SetLastError = true)]
    private static partial int Flock(SafeFileHandle handle, int operation);

    [LibraryImport("libc", EntryPoint = "fsync", SetLastError = true)]
    private static partial int Fsync(SafeFileHandle handle);

    [LibraryImport("libc", EntryPoint = "fcntl", SetLastError = true)]
    private static partial int Fcntl(SafeFileHandle handle, int operation);

    [LibraryImport("libc", EntryPoint = "getenv", StringMarshalling = StringMarshalling.Utf8)]
    private static unsafe partial byte* GetEnvironmentVariableUnix(string name);

    [LibraryImport("libc", EntryPoint = "getcwd", SetLastError = true)]
    private static unsafe partial byte* GetWorkingDirectory(byte* buffer, nuint length);

    [LibraryImport("libc", EntryPoint = "free")]
    private static unsafe partial void Free(byte* buffer);

    [LibraryImport("libc", EntryPoint = "getsid")]
    private static partial int GetSessionId(int pid);

    [LibraryImport("libc", EntryPoint = "_NSGetEnviron")]
    private static unsafe partial byte*** GetEnvironmentMac();

    [LibraryImport("libc", EntryPoint = "_NSGetArgv")]
    private static unsafe partial byte*** GetArgumentsMac();

    [LibraryImport("libc", EntryPoint = "posix_spawn")]
    private static unsafe partial int PosixSpawn(out int pid, byte* path, nint fileActions, nint attributes, byte** args, byte** environment);

    [LibraryImport("kernel32.dll")]
    private static partial nint GetConsoleWindow();

    [LibraryImport("kernel32.dll", SetLastError = true)]
    private static partial int LockFileEx(SafeFileHandle handle, uint flags, uint reserved, uint lengthLow, uint lengthHigh, ref Overlapped offset);

    [LibraryImport("kernel32.dll", EntryPoint = "CreateProcessW", StringMarshalling = StringMarshalling.Utf16, SetLastError = true)]
    private static unsafe partial int CreateProcess(
        string executable, char* arguments, nint processAttributes, nint threadAttributes, int inheritHandles,
        uint flags, nint environment, nint cwd, ref StartupInfo startup, out ProcessInformation process);

    [LibraryImport("kernel32.dll")]
    private static partial int CloseHandle(nint handle);
}
