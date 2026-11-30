using System.ComponentModel;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

namespace Amail;

internal static partial class UnixPath
{
    internal static bool HasRaw(string path) => !OperatingSystem.IsWindows() && UnixArguments.HasRaw(path);

    internal static byte[] Encode(string path)
    {
        byte[] bytes = UnixArguments.Encode(path);
        if (bytes.AsSpan().Contains((byte)0)) throw new ArgumentException("path contains a NUL byte", nameof(path));
        Array.Resize(ref bytes, bytes.Length + 1);
        return bytes;
    }

    // Intel Darwin retains the old inode ABI under unsuffixed directory symbols.
    // https://github.com/apple-oss-distributions/xnu/blob/main/bsd/sys/cdefs.h
    private static bool MacIntel => OperatingSystem.IsMacOS() && RuntimeInformation.ProcessArchitecture == Architecture.X64;
    private static int CloseOnExec => OperatingSystem.IsMacOS() ? 0x01000000 : 0x00080000;
    private static int DirectoryFlag => OperatingSystem.IsMacOS() ? 0x00100000 : 0x00010000;

    internal static FileStream OpenRead(string path) => HasRaw(path)
        ? OpenFile(path, CloseOnExec, FileAccess.Read) : File.OpenRead(path);

    internal static FileStream CreateFile(string path)
    {
        if (HasRaw(path))
            return OpenFile(path, CloseOnExec | (OperatingSystem.IsMacOS() ? 0x0a01 : 0x00c1), FileAccess.Write);
        var options = new FileStreamOptions { Mode = FileMode.CreateNew, Access = FileAccess.Write };
        if (!OperatingSystem.IsWindows()) options.UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite;
        return new FileStream(path, options);
    }

    internal static FileStream OpenNoFollow(string path)
    {
        int flags = CloseOnExec | (OperatingSystem.IsMacOS() ? 0x0104 : 0x020800);
        return OpenFile(path, flags, FileAccess.Read);
    }

    private static unsafe FileStream OpenFile(string path, int flags, FileAccess access)
    {
        byte[] bytes = Encode(path);
        int fd;
        fixed (byte* value = bytes) fd = Open(value, flags, 0x180);
        if (fd < 0) throw Error("opening", path);
        var handle = new SafeFileHandle(fd, ownsHandle: true);
        try { return new FileStream(handle, access); }
        catch { handle.Dispose(); throw; }
    }

    internal static unsafe bool DirectoryExists(string path)
    {
        if (!HasRaw(path)) return Directory.Exists(path);
        byte[] bytes = Encode(path);
        int fd;
        fixed (byte* value = bytes) fd = Open(value, CloseOnExec | DirectoryFlag, 0);
        if (fd < 0) return false;
        using var handle = new SafeFileHandle(fd, ownsHandle: true);
        return true;
    }

    internal static bool FileExists(string path)
    {
        if (!HasRaw(path)) return File.Exists(path);
        return Exists(path) && !DirectoryExists(path);
    }

    internal static unsafe bool Exists(string path)
    {
        if (!HasRaw(path)) return File.Exists(path) || Directory.Exists(path);
        byte[] bytes = Encode(path);
        fixed (byte* value = bytes) return Access(value, 0) == 0;
    }

    internal static unsafe void CreateDirectory(string path, bool recursive = true, bool privateDirectory = false)
    {
        if (!HasRaw(path))
        {
            if (!OperatingSystem.IsWindows() && privateDirectory)
                Directory.CreateDirectory(path, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
            else Directory.CreateDirectory(path);
            return;
        }
        if (DirectoryExists(path)) return;
        string? parent = Path.GetDirectoryName(path);
        if (recursive && !string.IsNullOrEmpty(parent) && parent != path) CreateDirectory(parent);
        byte[] bytes = Encode(path);
        int result;
        fixed (byte* value = bytes) result = Mkdir(value, privateDirectory ? 0x1c0 : 0x1ff);
        if (result == 0) return;
        int error = Marshal.GetLastPInvokeError();
        if (error != 17 || !DirectoryExists(path)) throw Error("creating directory", path, error);
    }

    internal static IEnumerable<string> Entries(string path) => HasRaw(path) ? RawEntries(path) : ManagedEntries(path);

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
        // Supported 64-bit libc ABIs place d_name at Linux byte 19 / Darwin byte 21.
        // https://github.com/apple-oss-distributions/xnu/blob/main/bsd/sys/dirent.h
        var entries = new List<string>();
        byte[] bytes = Encode(path);
        nint directory;
        fixed (byte* value = bytes)
            directory = MacIntel ? OpenDirectoryMacIntel(value) : OpenDirectory(value);
        if (directory == 0) throw Error("enumerating", path);
        try
        {
            while (true)
            {
                Marshal.SetLastPInvokeError(0);
                nint item = MacIntel ? ReadDirectoryMacIntel(directory) : ReadDirectory(directory);
                if (item == 0)
                {
                    if (Marshal.GetLastPInvokeError() != 0) throw Error("enumerating", path);
                    break;
                }
                byte* name = (byte*)item + (OperatingSystem.IsMacOS() ? 21 : 19);
                string decoded = UnixArguments.Decode(MemoryMarshal.CreateReadOnlySpanFromNullTerminated(name));
                if (decoded is not ("." or "..")) entries.Add(Path.Combine(path, decoded));
            }
        }
        finally { CloseDirectory(directory); }
        return entries;
    }

    internal static unsafe FileAttributes Attributes(string path)
    {
        if (!HasRaw(path)) return File.GetAttributes(path);
        byte[] bytes = Encode(path);
        byte target;
        fixed (byte* value = bytes)
            if (ReadLink(value, &target, 1) >= 0) return FileAttributes.ReparsePoint;
        return DirectoryExists(path) ? FileAttributes.Directory : FileAttributes.Normal;
    }

    internal static void MoveFile(string source, string destination)
    {
        if (!HasRaw(source) && !HasRaw(destination)) { File.Move(source, destination, overwrite: false); return; }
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
        if (!HasRaw(source) && !HasRaw(destination)) { Directory.Move(source, destination); return; }
        byte[] from = Encode(source), to = Encode(destination);
        fixed (byte* a = from, b = to)
        {
            int status = OperatingSystem.IsMacOS() ? RenameExclusiveMac(-2, a, -2, b, 4) : RenameExclusiveLinux(-100, a, -100, b, 1);
            if (status != 0) throw Error("publishing directory without overwrite", destination);
        }
    }

    internal static unsafe void DeleteFile(string path)
    {
        if (!HasRaw(path)) { File.Delete(path); return; }
        byte[] bytes = Encode(path);
        fixed (byte* value = bytes)
            if (Unlink(value) != 0 && Marshal.GetLastPInvokeError() != 2) throw Error("removing", path);
    }

    internal static unsafe void DeleteDirectory(string path, bool recursive = false)
    {
        if (!HasRaw(path)) { Directory.Delete(path, recursive); return; }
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
        if (!HasRaw(path)) { Platform.FlushDirectory(path); return; }
        byte[] bytes = Encode(path);
        int fd;
        fixed (byte* value = bytes) fd = Open(value, CloseOnExec | DirectoryFlag, 0);
        if (fd < 0) throw Error("opening directory", path);
        using var handle = new SafeFileHandle(fd, ownsHandle: true);
        RandomAccess.FlushToDisk(handle);
    }

    private static IOException Error(string operation, string path, int? error = null) =>
        new($"{operation} {path}", new Win32Exception(error ?? Marshal.GetLastPInvokeError()));

    [LibraryImport("libc", EntryPoint = "open", SetLastError = true)] private static unsafe partial int Open(byte* path, int flags, int mode);
    [LibraryImport("libc", EntryPoint = "access", SetLastError = true)] private static unsafe partial int Access(byte* path, int mode);
    [LibraryImport("libc", EntryPoint = "mkdir", SetLastError = true)] private static unsafe partial int Mkdir(byte* path, int mode);
    [LibraryImport("libc", EntryPoint = "opendir", SetLastError = true)] private static unsafe partial nint OpenDirectory(byte* path);
    [LibraryImport("libc", EntryPoint = "opendir$INODE64", SetLastError = true)] private static unsafe partial nint OpenDirectoryMacIntel(byte* path);
    [LibraryImport("libc", EntryPoint = "readdir$INODE64", SetLastError = true)] private static unsafe partial nint ReadDirectoryMacIntel(nint directory);
    [LibraryImport("libc", EntryPoint = "readdir", SetLastError = true)] private static unsafe partial nint ReadDirectory(nint directory);
    [LibraryImport("libc", EntryPoint = "closedir")] private static unsafe partial int CloseDirectory(nint directory);
    [LibraryImport("libc", EntryPoint = "readlink", SetLastError = true)] private static unsafe partial nint ReadLink(byte* path, byte* output, nuint size);
    [LibraryImport("libc", EntryPoint = "link", SetLastError = true)] private static unsafe partial int Link(byte* source, byte* destination);
    [LibraryImport("libc", EntryPoint = "unlink", SetLastError = true)] private static unsafe partial int Unlink(byte* path);
    [LibraryImport("libc", EntryPoint = "rmdir", SetLastError = true)] private static unsafe partial int Rmdir(byte* path);
    [LibraryImport("libc", EntryPoint = "renameat2", SetLastError = true)] private static unsafe partial int RenameExclusiveLinux(int fromDirectory, byte* source, int toDirectory, byte* destination, uint flags);
    [LibraryImport("libc", EntryPoint = "renameatx_np", SetLastError = true)] private static unsafe partial int RenameExclusiveMac(int fromDirectory, byte* source, int toDirectory, byte* destination, uint flags);
}
