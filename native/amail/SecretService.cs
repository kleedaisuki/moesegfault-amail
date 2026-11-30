using System.Numerics;
using System.Security.Cryptography;
using Tmds.DBus.Protocol;

namespace Amail;

internal sealed class SecretService(DBusConnection bus, string user, ObjectPath session, byte[] key)
{
    private const string Name = "org.freedesktop.secrets";
    private const string Root = "/org/freedesktop/secrets";
    private const string Service = "org.freedesktop.Secret.Service";
    private const string Collection = "org.freedesktop.Secret.Collection";
    private const string Item = "org.freedesktop.Secret.Item";
    private const string Prompt = "org.freedesktop.Secret.Prompt";
    private const string DhAlgorithm = "dh-ietf1024-sha256-aes128-cbc-pkcs7";
    private readonly ObjectPath sessionPath = session;
    // Secret Service mandates the RFC 2409 group 2 prime and a 128-byte shared secret.
    private static readonly BigInteger Prime = new(Convert.FromHexString(
        "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A08798E3404DDE" +
        "F9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7EDE" +
        "E386BFB5A899FA5AE9F24117C4B1FE649286651ECE65381FFFFFFFFFFFFFFFF"), isUnsigned: true, isBigEndian: true);

    internal static ValueTask<string?> ReadAsync(string user) => WithAsync(user, static async store =>
    {
        string? path = await store.FindAsync();
        if (path is null) return null;
        var result = await store.CallAsync(path, Item, "GetSecret", "o",
            (ref MessageWriter writer) => writer.WriteObjectPath(store.sessionPath), ReadSecret);
        if (result.Session.ToString() != store.sessionPath.ToString() || result.Iv.Length != 16)
            throw new IOException("Invalid secret returned by the desktop keyring");
        using var aes = store.Cipher();
        byte[] plaintext = aes.DecryptCbc(result.Ciphertext, result.Iv, PaddingMode.PKCS7);
        try { return CredentialStore.StrictUtf8.GetString(plaintext); }
        finally { CryptographicOperations.ZeroMemory(plaintext); }
    });

    internal static async ValueTask SaveAsync(string user, string password)
    {
        _ = await WithAsync(user, async store =>
        {
            string? item = await store.FindAsync();
            byte[] iv = RandomNumberGenerator.GetBytes(16);
            byte[] plaintext = CredentialStore.StrictUtf8.GetBytes(password);
            byte[] cipher;
            try
            {
                using var aes = store.Cipher();
                cipher = aes.EncryptCbc(plaintext, iv, PaddingMode.PKCS7);
            }
            finally { CryptographicOperations.ZeroMemory(plaintext); }
            if (item is not null)
                await store.CallAsync(item, Item, "SetSecret", "(oayays)",
                    (ref MessageWriter writer) => WriteSecret(ref writer, store.sessionPath, iv, cipher));
            else
                await store.CreateAsync(iv, cipher);
            return true;
        });
    }

    internal static async ValueTask DeleteAsync(string user)
    {
        _ = await WithAsync(user, static async store =>
        {
            string? path = await store.FindAsync();
            if (path is not null)
            {
                string prompt = await store.CallAsync(path, Item, "Delete", "", null, ReadPath);
                if (prompt != "/") _ = await store.PromptAsync(prompt);
            }
            return true;
        });
    }

    private static async ValueTask<T> WithAsync<T>(string user, Func<SecretService, ValueTask<T>> operation)
    {
        using var bus = new DBusConnection(DBusAddress.Session ?? throw new IOException("D-Bus session bus address is unavailable"));
        await bus.ConnectAsync();
        byte[] entropy = RandomNumberGenerator.GetBytes(128);
        var privateKey = new BigInteger(entropy, isUnsigned: true, isBigEndian: true);
        CryptographicOperations.ZeroMemory(entropy);
        var publicKey = BigInteger.ModPow(2, privateKey, Prime).ToByteArray(isUnsigned: true, isBigEndian: true);
        var handshake = await bus.CallMethodAsync(Message(bus, Root, Service, "OpenSession", "sv",
            (ref MessageWriter writer) =>
            {
                writer.WriteString(DhAlgorithm);
                writer.WriteSignature("ay");
                writer.WriteArray(publicKey);
            }), static (response, _) =>
            {
                var reader = response.GetBodyReader();
                reader.ReadSignature("ay"u8);
                return (PublicKey: reader.ReadArrayOfByte(), Session: reader.ReadObjectPath());
            });
        if (handshake.Session.ToString() == "/" || handshake.PublicKey.Length is 0 or > 128)
            throw new IOException("Invalid Secret Service session");
        var remote = new BigInteger(handshake.PublicKey, isUnsigned: true, isBigEndian: true);
        if (remote < 2 || remote > Prime - 2)
            throw new IOException("Invalid Secret Service public key");
        byte[] shared = BigInteger.ModPow(remote, privateKey, Prime).ToByteArray(isUnsigned: true, isBigEndian: true);
        byte[] padded = new byte[128];
        shared.CopyTo(padded, padded.Length - shared.Length);
        byte[] key = HKDF.DeriveKey(HashAlgorithmName.SHA256, padded, 16);
        CryptographicOperations.ZeroMemory(shared);
        CryptographicOperations.ZeroMemory(padded);
        try { return await operation(new SecretService(bus, user, handshake.Session, key)); }
        finally { CryptographicOperations.ZeroMemory(key); }
    }

    private async Task<string?> FindAsync()
    {
        var selection = await CallAsync(Root, Service, "SearchItems", "a{ss}",
            (ref MessageWriter writer) => WriteAttributes(ref writer, user, target: true, application: false),
            static (response, _) =>
            {
                var reader = response.GetBodyReader();
                return (Unlocked: reader.ReadArrayOfObjectPath(), Locked: reader.ReadArrayOfObjectPath());
            });
        if (selection.Unlocked.Length + selection.Locked.Length > 1)
            throw new IOException("multiple OS credentials match this OAuth session");
        if (selection.Unlocked.Length != 0) return selection.Unlocked[0].ToString();
        if (selection.Locked.Length != 0)
        {
            await UnlockAsync(selection.Locked[0].ToString());
            return selection.Locked[0].ToString();
        }

        string collection = await DefaultCollectionAsync();
        ObjectPath[] earlier = await CallAsync(collection, Collection, "SearchItems", "a{ss}",
            (ref MessageWriter writer) => WriteAttributes(ref writer, user, target: false, application: false),
            static (response, _) => response.GetBodyReader().ReadArrayOfObjectPath());
        return earlier.Length switch
        {
            0 => null,
            1 => earlier[0].ToString(),
            _ => throw new IOException("multiple OS credentials match this OAuth session"),
        };
    }

    private async Task CreateAsync(byte[] iv, byte[] cipher)
    {
        string collection = await DefaultCollectionAsync();
        await UnlockAsync(collection);
        var result = await CallAsync(collection, Collection, "CreateItem", "a{sv}(oayays)b",
            (ref MessageWriter writer) =>
            {
                var props = writer.WriteDictionaryStart();
                WriteProperty(ref writer, Item + ".Label");
                writer.WriteVariantString($"{user}@{CredentialStore.Service}:default (amail)");
                WriteProperty(ref writer, Item + ".Attributes");
                writer.WriteSignature("a{ss}");
                WriteAttributes(ref writer, user, target: true, application: true);
                writer.WriteDictionaryEnd(props);
                WriteSecret(ref writer, sessionPath, iv, cipher);
                writer.WriteBool(true);
            },
            static (response, _) =>
            {
                var reader = response.GetBodyReader();
                return (Item: reader.ReadObjectPathAsString(), Prompt: reader.ReadObjectPathAsString());
            });
        if (result.Item == "/" && (result.Prompt == "/" ||
            (await PromptAsync(result.Prompt)).GetObjectPathAsString() == "/"))
            throw new IOException("Secret Service could not create a credential");
    }

    private async Task<string> DefaultCollectionAsync()
    {
        string path = await CallAsync(Root, Service, "ReadAlias", "s",
            static (ref MessageWriter writer) => writer.WriteString("default"), ReadPath);
        return path != "/" ? path : throw new IOException("Secret Service has no default credential collection");
    }

    private async Task UnlockAsync(string path)
    {
        var result = await CallAsync(Root, Service, "Unlock", "ao",
            (ref MessageWriter writer) => writer.WriteArray(new[] { new ObjectPath(path) }),
            static (response, _) =>
            {
                var reader = response.GetBodyReader();
                return (Paths: reader.ReadArrayOfObjectPath(), Prompt: reader.ReadObjectPathAsString());
            });
        if (result.Paths.Any(item => item.ToString() == path)) return;
        if (result.Prompt != "/") _ = await PromptAsync(result.Prompt);
    }

    private async Task<VariantValue> PromptAsync(string path)
    {
        var completed = new TaskCompletionSource<(bool Dismissed, VariantValue Result)>(TaskCreationOptions.RunContinuationsAsynchronously);
        using var match = await bus.AddMatchAsync(new MatchRule
        {
            Type = MessageType.Signal, Interface = Prompt, Member = "Completed", Path = path, Sender = Name,
        }, static (response, _) =>
        {
            var reader = response.GetBodyReader();
            return (Dismissed: reader.ReadBool(), Result: reader.ReadVariantValue());
        }, (Notification<(bool Dismissed, VariantValue Result)> notification) =>
        {
            if (notification.HasValue) completed.TrySetResult(notification.Value);
            else if (notification.IsCompletion) completed.TrySetException(
                new IOException($"Secret Service prompt ended ({notification.CompletionReason})"));
        }, emitOnCapturedContext: false);
        await CallAsync(path, Prompt, "Prompt", "s", static (ref MessageWriter writer) => writer.WriteString(""));
        var result = await completed.Task;
        return result.Dismissed ? throw new IOException("Secret Service prompt was dismissed") : result.Result;
    }

    private Aes Cipher()
    {
        var aes = Aes.Create();
        aes.Key = key;
        return aes;
    }

    private delegate void WriteBody(ref MessageWriter writer);

    private Task<T> CallAsync<T>(string path, string interfaceName, string method, string signature,
        WriteBody? body, MessageValueReader<T> read) =>
        bus.CallMethodAsync(Message(bus, path, interfaceName, method, signature, body), read);

    private Task CallAsync(string path, string interfaceName, string method, string signature, WriteBody? body) =>
        bus.CallMethodAsync(Message(bus, path, interfaceName, method, signature, body));

    private static MessageBuffer Message(DBusConnection bus, string path, string interfaceName,
        string method, string signature, WriteBody? body)
    {
        var writer = bus.GetMessageWriter();
        try
        {
            writer.WriteMethodCallHeader(destination: Name, path: path, @interface: interfaceName,
                member: method, signature: signature);
            body?.Invoke(ref writer);
            return writer.CreateMessage();
        }
        finally { writer.Dispose(); }
    }

    private static string ReadPath(Message message, object? _) => message.GetBodyReader().ReadObjectPathAsString();

    private static (ObjectPath Session, byte[] Iv, byte[] Ciphertext) ReadSecret(Message message, object? _)
    {
        var reader = message.GetBodyReader();
        reader.AlignStruct();
        var session = reader.ReadObjectPath();
        var iv = reader.ReadArrayOfByte();
        var ciphertext = reader.ReadArrayOfByte();
        _ = reader.ReadString();
        return (session, iv, ciphertext);
    }

    private static void WriteSecret(ref MessageWriter writer, ObjectPath session, byte[] iv, byte[] ciphertext)
    {
        writer.WriteStructureStart();
        writer.WriteObjectPath(session);
        writer.WriteArray(iv);
        writer.WriteArray(ciphertext);
        writer.WriteString("text/plain");
    }

    private static void WriteProperty(ref MessageWriter writer, string name)
    {
        writer.WriteDictionaryEntryStart();
        writer.WriteString(name);
    }

    private static void WriteAttributes(ref MessageWriter writer, string user, bool target, bool application)
    {
        var array = writer.WriteDictionaryStart();
        Attribute(ref writer, "service", CredentialStore.Service);
        Attribute(ref writer, "username", user);
        if (target) Attribute(ref writer, "target", "default");
        if (application) Attribute(ref writer, "application", "rust-keyring");
        writer.WriteDictionaryEnd(array);
    }

    private static void Attribute(ref MessageWriter writer, string name, string value)
    {
        WriteProperty(ref writer, name);
        writer.WriteString(value);
    }
}
