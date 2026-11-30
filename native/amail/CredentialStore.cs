using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;

namespace Amail;

internal static partial class CredentialStore
{
    internal const string Service = "moesegfault-amail";
    internal static readonly UTF8Encoding StrictUtf8 = new(false, true);

    internal static async ValueTask<string?> ReadAsync(string user)
    {
        try
        {
            if (OperatingSystem.IsWindows()) return Windows.Read(user);
            if (OperatingSystem.IsMacOS()) return Mac.Read(user);
            if (OperatingSystem.IsLinux()) return await SecretService.ReadAsync(user);
            throw new PlatformNotSupportedException("OS credential store is unavailable");
        }
        catch (Exception error) { throw new IOException("platform credential store unavailable", error); }
    }

    internal static async ValueTask SaveAsync(string user, string password)
    {
        if (OperatingSystem.IsWindows()) Windows.Save(user, password);
        else if (OperatingSystem.IsMacOS()) Mac.Save(user, password);
        else if (OperatingSystem.IsLinux()) await SecretService.SaveAsync(user, password);
        else throw new PlatformNotSupportedException("OS credential store is unavailable");
    }

    internal static async ValueTask DeleteAsync(string user)
    {
        if (OperatingSystem.IsWindows()) Windows.Delete(user);
        else if (OperatingSystem.IsMacOS()) Mac.Delete(user);
        else if (OperatingSystem.IsLinux()) await SecretService.DeleteAsync(user);
        else throw new PlatformNotSupportedException("OS credential store is unavailable");
    }

    private static partial class Windows
    {
        private const uint Generic = 1;
        private const uint PersistEnterprise = 3;
        private const int NotFound = 1168;
        private static readonly UnicodeEncoding Utf16Le = new(false, false, true);

        [StructLayout(LayoutKind.Sequential)]
        private struct Credential
        {
            internal uint Flags, Type;
            internal nint Target, Comment;
            internal uint WrittenLow, WrittenHigh, BlobSize;
            internal nint Blob;
            internal uint Persist, AttributeCount;
            internal nint Attributes, TargetAlias, User;
        }

        [LibraryImport("advapi32.dll", EntryPoint = "CredReadW", StringMarshalling = StringMarshalling.Utf16, SetLastError = true)]
        private static partial int CredRead(string target, uint type, uint flags, out nint credential);

        [LibraryImport("advapi32.dll", EntryPoint = "CredWriteW", SetLastError = true)]
        private static partial int CredWrite(in Credential credential, uint flags);

        [LibraryImport("advapi32.dll", EntryPoint = "CredDeleteW", StringMarshalling = StringMarshalling.Utf16, SetLastError = true)]
        private static partial int CredDelete(string target, uint type, uint flags);

        [LibraryImport("advapi32.dll")]
        private static partial void CredFree(nint credential);

        internal static unsafe string? Read(string user)
        {
            if (CredRead(Target(user), Generic, 0, out nint handle) == 0)
            {
                int error = Marshal.GetLastPInvokeError();
                return error == NotFound ? null : throw new Win32Exception(error);
            }
            try
            {
                var value = *(Credential*)handle;
                return Utf16Le.GetString(new ReadOnlySpan<byte>((void*)value.Blob, checked((int)value.BlobSize)));
            }
            finally { CredFree(handle); }
        }

        internal static unsafe void Save(string user, string password)
        {
            byte[] blob = Utf16Le.GetBytes(password);
            string target = Target(user);
            try
            {
                if (blob.Length > 2560)
                    throw new IOException("password encoded as UTF-16 exceeds Credential Manager limit");
                fixed (byte* secret = blob)
                fixed (char* name = target, account = user, comment = "moeSegFault amail")
                {
                    var entry = new Credential
                    {
                        Type = Generic, Target = (nint)name, User = (nint)account,
                        Comment = (nint)comment, BlobSize = (uint)blob.Length, Blob = (nint)secret,
                        Persist = PersistEnterprise,
                    };
                    if (CredWrite(in entry, 0) == 0)
                        throw new Win32Exception(Marshal.GetLastPInvokeError());
                }
            }
            finally { CryptographicOperations.ZeroMemory(blob); }
        }

        internal static void Delete(string user)
        {
            if (CredDelete(Target(user), Generic, 0) != 0)
                return;
            int error = Marshal.GetLastPInvokeError();
            if (error != NotFound)
                throw new Win32Exception(error);
        }

        private static string Target(string user) => $"{user}.{Service}";
    }

    private static partial class Mac
    {
        private const string Security = "/System/Library/Frameworks/Security.framework/Security";
        private const string Foundation = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation";
        private const int NotFound = -25300;
        private static readonly byte[] ServiceBytes = StrictUtf8.GetBytes(Service);

        [LibraryImport(Security)]
        private static partial int SecKeychainCopyDomainDefault(int domain, out nint keychain);

        [LibraryImport(Security)]
        private static unsafe partial int SecKeychainFindGenericPassword(nint keychain,
            uint serviceSize, byte* service, uint userSize, byte* user,
            out uint passwordSize, out nint password, out nint item);

        [LibraryImport(Security)]
        private static unsafe partial int SecKeychainAddGenericPassword(nint keychain,
            uint serviceSize, byte* service, uint userSize, byte* user,
            uint passwordSize, byte* password, nint item);

        [LibraryImport(Security)]
        private static unsafe partial int SecKeychainItemModifyAttributesAndData(nint item,
            nint attributes, uint passwordSize, byte* password);

        [LibraryImport(Security)]
        private static partial int SecKeychainItemFreeContent(nint attributes, nint password);

        [LibraryImport(Security)]
        private static partial int SecKeychainItemDelete(nint item);

        [LibraryImport(Foundation)]
        private static partial void CFRelease(nint value);

        private static nint Keychain()
        {
            Check(SecKeychainCopyDomainDefault(0, out nint keychain));
            return keychain;
        }

        private static unsafe int Find(nint keychain, byte[] user, out uint size, out nint password, out nint item)
        {
            fixed (byte* service = ServiceBytes, account = user)
                return SecKeychainFindGenericPassword(keychain, (uint)ServiceBytes.Length, service,
                    (uint)user.Length, account, out size, out password, out item);
        }

        internal static unsafe string? Read(string user)
        {
            nint keychain = Keychain();
            try
            {
                int status = Find(keychain, StrictUtf8.GetBytes(user), out uint size, out nint password, out nint item);
                if (status == NotFound) return null;
                Check(status);
                try { return StrictUtf8.GetString(new ReadOnlySpan<byte>((void*)password, checked((int)size))); }
                finally { ReleaseFound(password, item); }
            }
            finally { CFRelease(keychain); }
        }

        internal static unsafe void Save(string user, string password)
        {
            nint keychain = Keychain();
            byte[] userBytes = StrictUtf8.GetBytes(user);
            byte[] blob = StrictUtf8.GetBytes(password);
            try
            {
                int status = Find(keychain, userBytes, out _, out nint existing, out nint item);
                fixed (byte* service = ServiceBytes, account = userBytes, secret = blob)
                {
                    if (status == NotFound)
                    {
                        Check(SecKeychainAddGenericPassword(keychain, (uint)ServiceBytes.Length, service,
                            (uint)userBytes.Length, account, (uint)blob.Length, secret, 0));
                        return;
                    }
                    Check(status);
                    try { Check(SecKeychainItemModifyAttributesAndData(item, 0, (uint)blob.Length, secret)); }
                    finally { ReleaseFound(existing, item); }
                }
            }
            finally
            {
                CryptographicOperations.ZeroMemory(blob);
                CFRelease(keychain);
            }
        }

        internal static void Delete(string user)
        {
            nint keychain = Keychain();
            try
            {
                int status = Find(keychain, StrictUtf8.GetBytes(user), out _, out nint existing, out nint item);
                if (status == NotFound) return;
                Check(status);
                try { Check(SecKeychainItemDelete(item)); }
                finally { ReleaseFound(existing, item); }
            }
            finally { CFRelease(keychain); }
        }

        private static void ReleaseFound(nint password, nint item)
        {
            if (password != 0) SecKeychainItemFreeContent(0, password);
            if (item != 0) CFRelease(item);
        }

        private static void Check(int error)
        {
            if (error != 0)
                throw new IOException($"macOS Keychain operation failed ({error})");
        }
    }
}
