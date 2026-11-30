using System.ComponentModel;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

namespace Amail;

internal static partial class UnixPath
{
    internal static bool HasRaw(string path) => !OperatingSystem.IsWindows() && UnixArguments.HasRaw(path);

    internal static bool NeedsNative(string path) => !OperatingSystem.IsWindows()
        && (HasParentTraversal(path) || UnixArguments.HasRaw(path));

    internal static byte[] Encode(string path)
    {
        byte[] bytes = UnixArguments.Encode(path);
        if (bytes.AsSpan().Contains((byte)0)) throw new ArgumentException("path contains a NUL byte", nameof(path));
        Array.Resize(ref bytes, bytes.Length + 1);
        return bytes;
    }

    private static int CloseOnExec => OperatingSystem.IsMacOS() ? 0x01000000 : 0x00080000;
    // Linux arm64 inherits older ARM values for O_DIRECTORY and O_NOFOLLOW.
    // https://github.com/torvalds/linux/blob/master/arch/arm64/include/uapi/asm/fcntl.h
    private static bool ArmLinux => OperatingSystem.IsLinux() && RuntimeInformation.ProcessArchitecture == Architecture.Arm64;
    private static int DirectoryFlag => OperatingSystem.IsMacOS() ? 0x00100000 : ArmLinux ? 0x4000 : 0x10000;
    private static int NoFollowFlag => OperatingSystem.IsMacOS() ? 0x100 : ArmLinux ? 0x8000 : 0x20000;

    internal static FileStream OpenRead(string path) => NeedsNative(path)
        ? OpenFile(path, CloseOnExec, FileAccess.Read) : File.OpenRead(path);

    internal static FileStream CreateFile(string path)
    {
        if (NeedsNative(path))
            return CreateRawFile(path);
        var options = new FileStreamOptions { Mode = FileMode.CreateNew, Access = FileAccess.Write };
        if (!OperatingSystem.IsWindows()) options.UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite;
        return new FileStream(path, options);
    }

    internal static FileStream OpenNoFollow(string path)
    {
        int flags = CloseOnExec | NoFollowFlag | (OperatingSystem.IsMacOS() ? 0x4 : 0x800);
        return OpenFile(path, flags, FileAccess.Read);
    }

    private static unsafe FileStream OpenFile(string path, int flags, FileAccess access)
    {
        byte[] bytes = Encode(path);
        int fd;
        fixed (byte* value = bytes) fd = Open(value, flags);
        return OwnFile(fd, path, access);
    }

    private static unsafe FileStream CreateRawFile(string path)
    {
        // The runtime shim handles Darwin arm64's variadic open ABI.
        const int writeCreateExclusive = 0x71;
        byte[] bytes = Encode(path);
        nint fd;
        fixed (byte* value = bytes) fd = OpenWithMode(value, writeCreateExclusive, 0x180);
        return OwnFile(fd, path, FileAccess.Write);
    }

    private static FileStream OwnFile(nint fd, string path, FileAccess access)
    {
        if (fd < 0) throw Error("opening", path);
        var handle = new SafeFileHandle(fd, ownsHandle: true);
        try { return new FileStream(handle, access); }
        catch { handle.Dispose(); throw; }
    }

    internal static unsafe SafeFileHandle OpenLockFile(string path)
    {
        // System.Native flags avoid Darwin's variadic open ABI and never truncate.
        const int readWriteCreate = 0x32;
        byte[] bytes = Encode(path);
        nint fd;
        fixed (byte* value = bytes) fd = OpenWithMode(value, readWriteCreate, 0x180);
        return fd >= 0 ? new SafeFileHandle(fd, ownsHandle: true) : throw Error("opening", path);
    }

    internal static unsafe void SetMode(string path, UnixFileMode mode)
    {
        if (OperatingSystem.IsWindows()) return;
        if (!NeedsNative(path)) { File.SetUnixFileMode(path, mode); return; }
        byte[] bytes = Encode(path);
        fixed (byte* value = bytes)
            if (Chmod(value, (uint)mode) != 0) throw Error("setting permissions", path);
    }

    internal static bool DirectoryExists(string path) => NeedsNative(path) ? NativeDirectoryExists(path) : Directory.Exists(path);

    internal static string ResolveStateHome(string path)
    {
        if (!NeedsPhysicalResolution(path)) return path;
        CreateNativeDirectory(path, recursive: true, privateDirectory: true);
        return PhysicalPath(path) ?? throw Error("resolving directory", path);
    }

    internal static string? ResolveExistingDirectory(string path)
    {
        if (!NeedsPhysicalResolution(path)) return path;
        return NativeDirectoryExists(path) ? PhysicalPath(path) : null;
    }

    private static bool NeedsPhysicalResolution(string path) => !OperatingSystem.IsWindows() && HasParentTraversal(path);

    private static bool HasParentTraversal(string path) => path == ".." || path.StartsWith("../", StringComparison.Ordinal)
        || path.EndsWith("/..", StringComparison.Ordinal) || path.Contains("/../", StringComparison.Ordinal);

    private static unsafe bool NativeDirectoryExists(string path)
    {
        const int fileTypeMask = 0xf000, directoryType = 0x4000;
        byte[] bytes = Encode(path);
        fixed (byte* value = bytes)
            return Stat(value, out var status) == 0 && (status.Mode & fileTypeMask) == directoryType;
    }

    private static unsafe void CreateNativeDirectory(string path, bool recursive, bool privateDirectory)
    {
        if (NativeDirectoryExists(path)) return;
        if (recursive && Path.GetDirectoryName(Path.TrimEndingDirectorySeparator(path)) is { Length: > 0 } parent && parent != path)
            CreateNativeDirectory(parent, recursive: true, privateDirectory: false);
        byte[] bytes = Encode(path);
        int result;
        fixed (byte* value = bytes) result = Mkdir(value, privateDirectory ? 0x1c0 : 0x1ff);
        if (result == 0) return;
        int error = Marshal.GetLastPInvokeError();
        if (error != 17 || !NativeDirectoryExists(path)) throw Error("creating directory", path, error);
    }

    private static unsafe string? PhysicalPath(string path)
    {
        byte[] bytes = Encode(path);
        byte* resolved;
        fixed (byte* value = bytes) resolved = RealPath(value, null);
        if (resolved == null) return null;
        try { return UnixArguments.Decode(MemoryMarshal.CreateReadOnlySpanFromNullTerminated(resolved)); }
        finally { Free(resolved); }
    }

    internal static bool FileExists(string path)
    {
        if (!NeedsNative(path)) return File.Exists(path);
        return Exists(path) && !DirectoryExists(path);
    }

    internal static unsafe bool Exists(string path)
    {
        if (!NeedsNative(path)) return File.Exists(path) || Directory.Exists(path);
        byte[] bytes = Encode(path);
        fixed (byte* value = bytes) return Access(value, 0) == 0;
    }

    internal static void CreateDirectory(string path, bool recursive = true, bool privateDirectory = false)
    {
        if (NeedsNative(path))
        {
            CreateNativeDirectory(path, recursive, privateDirectory);
            return;
        }
        if (!OperatingSystem.IsWindows() && privateDirectory)
            Directory.CreateDirectory(path, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
        else Directory.CreateDirectory(path);
    }

    internal static IEnumerable<string> Entries(string path) => NeedsNative(path) ? RawEntries(path) : ManagedEntries(path);

    private static IEnumerable<string> ManagedEntries(string path)
    {
        var seen = new HashSet<string>(StringComparer.Ordinal);
        foreach (string item in Directory.EnumerateFileSystemEntries(path))
        {
            if (!OperatingSystem.IsWindows() && item.Contains('\uFFFD'))
            {
                foreach (string raw in RawEntries(path))
                    if (!seen.Contains(raw)) yield return raw;
                yield break;
            }
            seen.Add(item);
            yield return item;
        }
    }

    private static unsafe IEnumerable<string> RawEntries(string path)
    {
        var entries = new List<string>();
        byte[] bytes = Encode(path);
        nint directory;
        fixed (byte* value = bytes) directory = OpenDirectory(value);
        if (directory == 0) throw Error("enumerating", path);
        try
        {
            while (true)
            {
                int result = ReadDirectory(directory, out var entry);
                if (result == -1) break;
                if (result != 0) throw Error("enumerating", path, result);
                string decoded = UnixArguments.Decode(entry.Length < 0
                    ? MemoryMarshal.CreateReadOnlySpanFromNullTerminated(entry.Name)
                    : new ReadOnlySpan<byte>(entry.Name, entry.Length));
                if (decoded is not ("." or "..")) entries.Add(Path.Combine(path, decoded));
            }
        }
        finally { CloseDirectory(directory); }
        return entries;
    }

    internal static unsafe FileAttributes Attributes(string path)
    {
        if (!NeedsNative(path)) return File.GetAttributes(path);
        byte[] bytes = Encode(path);
        byte target;
        fixed (byte* value = bytes)
            if (ReadLink(value, &target, 1) >= 0) return FileAttributes.ReparsePoint;
        return DirectoryExists(path) ? FileAttributes.Directory : FileAttributes.Normal;
    }

    internal static unsafe void MoveFile(string source, string destination, bool overwrite = false)
    {
        if (!NeedsNative(source) && !NeedsNative(destination)) { File.Move(source, destination, overwrite); return; }
        if (overwrite)
        {
            byte[] from = Encode(source), to = Encode(destination);
            fixed (byte* a = from, b = to)
                if (Rename(a, b) != 0) throw Error("replacing", destination);
            return;
        }
        LinkFile(source, destination);
        DeleteFile(source);
    }

    internal static unsafe void LinkFile(string source, string destination)
    {
        byte[] from = Encode(source), to = Encode(destination);
        fixed (byte* a = from, b = to)
            if (Link(a, b) != 0) throw Error("publishing without overwrite", destination);
    }

    internal static unsafe void MoveDirectory(string source, string destination)
    {
        if (!NeedsNative(source) && !NeedsNative(destination)) { Directory.Move(source, destination); return; }
        byte[] from = Encode(source), to = Encode(destination);
        fixed (byte* a = from, b = to)
        {
            int status = OperatingSystem.IsMacOS() ? RenameExclusiveMac(-2, a, -2, b, 4) : RenameExclusiveLinux(-100, a, -100, b, 1);
            if (status != 0) throw Error("publishing directory without overwrite", destination);
        }
    }

    internal static unsafe void DeleteFile(string path)
    {
        if (!NeedsNative(path)) { File.Delete(path); return; }
        byte[] bytes = Encode(path);
        fixed (byte* value = bytes)
            if (Unlink(value) != 0 && Marshal.GetLastPInvokeError() != 2) throw Error("removing", path);
    }

    internal static unsafe void DeleteDirectory(string path, bool recursive = false)
    {
        if (!NeedsNative(path)) { Directory.Delete(path, recursive); return; }
        if (recursive)
            foreach (string item in Entries(path))
            {
                if (Attributes(item) == FileAttributes.Directory) DeleteDirectory(item, recursive: true);
                else DeleteFile(item);
            }
        byte[] bytes = Encode(path);
        fixed (byte* value = bytes)
            if (Rmdir(value) != 0) throw Error("removing directory", path);
    }

    internal static unsafe void FlushDirectory(string path)
    {
        if (!NeedsNative(path)) { Platform.FlushDirectory(path); return; }
        byte[] bytes = Encode(path);
        int fd;
        fixed (byte* value = bytes) fd = Open(value, CloseOnExec | DirectoryFlag);
        if (fd < 0) throw Error("opening directory", path);
        using var handle = new SafeFileHandle(fd, ownsHandle: true);
        RandomAccess.FlushToDisk(handle);
    }

    private static IOException Error(string operation, string path, int? error = null)
    {
        int code = error ?? Marshal.GetLastPInvokeError();
        var cause = new Win32Exception(code);
        return code == 2 ? new FileNotFoundException($"{operation} {path}", path, cause)
            : new IOException($"{operation} {path}", cause);
    }

    // https://github.com/dotnet/runtime/blob/v10.0.15/src/native/libs/System.Native/pal_io.h
    [StructLayout(LayoutKind.Sequential)]
    private struct FileStatus
    {
        internal int Flags, Mode;
        internal uint Uid, Gid;
        internal long Size, ATime, ATimeNsec, MTime, MTimeNsec, CTime, CTimeNsec;
        internal long BirthTime, BirthTimeNsec, Dev, RDev, Ino;
        internal uint UserFlags;
    }

    [StructLayout(LayoutKind.Sequential)]
    private unsafe struct DirEntry { internal byte* Name; internal int Length; internal int Type; }

    [LibraryImport("libc", EntryPoint = "open", SetLastError = true)] private static unsafe partial int Open(byte* path, int flags);
    [LibraryImport("System.Native", EntryPoint = "SystemNative_Stat", SetLastError = true)] private static unsafe partial int Stat(byte* path, out FileStatus status);
    [LibraryImport("System.Native", EntryPoint = "SystemNative_Open", SetLastError = true)] private static unsafe partial nint OpenWithMode(byte* path, int flags, int mode);
    [LibraryImport("libc", EntryPoint = "access", SetLastError = true)] private static unsafe partial int Access(byte* path, int mode);
    [LibraryImport("libc", EntryPoint = "mkdir", SetLastError = true)] private static unsafe partial int Mkdir(byte* path, int mode);
    [LibraryImport("libc", EntryPoint = "chmod", SetLastError = true)] private static unsafe partial int Chmod(byte* path, uint mode);
    [LibraryImport("libc", EntryPoint = "realpath", SetLastError = true)] private static unsafe partial byte* RealPath(byte* path, byte* resolved);
    [LibraryImport("libc", EntryPoint = "free")] private static unsafe partial void Free(byte* pointer);
    [LibraryImport("System.Native", EntryPoint = "SystemNative_OpenDir", SetLastError = true)] private static unsafe partial nint OpenDirectory(byte* path);
    [LibraryImport("System.Native", EntryPoint = "SystemNative_ReadDir")] private static partial int ReadDirectory(nint directory, out DirEntry entry);
    [LibraryImport("System.Native", EntryPoint = "SystemNative_CloseDir")] private static partial int CloseDirectory(nint directory);
    [LibraryImport("libc", EntryPoint = "readlink", SetLastError = true)] private static unsafe partial nint ReadLink(byte* path, byte* output, nuint size);
    [LibraryImport("libc", EntryPoint = "link", SetLastError = true)] private static unsafe partial int Link(byte* source, byte* destination);
    [LibraryImport("libc", EntryPoint = "unlink", SetLastError = true)] private static unsafe partial int Unlink(byte* path);
    [LibraryImport("libc", EntryPoint = "rmdir", SetLastError = true)] private static unsafe partial int Rmdir(byte* path);
    [LibraryImport("libc", EntryPoint = "rename", SetLastError = true)] private static unsafe partial int Rename(byte* source, byte* destination);
    [LibraryImport("libc", EntryPoint = "renameat2", SetLastError = true)] private static unsafe partial int RenameExclusiveLinux(int fromDirectory, byte* source, int toDirectory, byte* destination, uint flags);
    [LibraryImport("libc", EntryPoint = "renameatx_np", SetLastError = true)] private static unsafe partial int RenameExclusiveMac(int fromDirectory, byte* source, int toDirectory, byte* destination, uint flags);
}
