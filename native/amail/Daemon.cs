using System.Buffers;
using System.Buffers.Binary;
using System.Diagnostics;
using System.Diagnostics.CodeAnalysis;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Threading.Channels;

namespace Amail;

internal sealed record DaemonRequest(
    [property: JsonPropertyName("args"), JsonConverter(typeof(DaemonArguments))] string[] Arguments,
    [property: JsonPropertyName("cwd")] string Cwd,
    [property: JsonPropertyName("terminal")] string Terminal,
    [property: JsonPropertyName("cfg")] RuntimeConfig Config,
    [property: JsonPropertyName("telemetry_enabled")] bool TelemetryEnabled);

internal sealed record DaemonEndpoint(
    [property: JsonPropertyName("protocol")] uint Protocol,
    [property: JsonPropertyName("version")] string Version,
    [property: JsonPropertyName("port")] int Port,
    [property: JsonPropertyName("token")] string Token,
    [property: JsonPropertyName("pid")] int Pid,
    [property: JsonPropertyName("implementation")] string? Implementation = null);

internal sealed record DaemonHello(
    [property: JsonPropertyName("protocol")] uint Protocol,
    [property: JsonPropertyName("token")] string Token,
    [property: JsonPropertyName("operation")] JsonElement Operation);

internal sealed record DaemonExecute([property: JsonPropertyName("execute")] DaemonRequest Request);

internal sealed class DaemonArguments : JsonConverter<string[]>
{
    public override string[] Read(ref Utf8JsonReader reader, Type typeToConvert, JsonSerializerOptions options)
    {
        using var json = JsonDocument.ParseValue(ref reader);
        return json.RootElement.EnumerateArray().Select(arg =>
        {
            if (arg.ValueKind == JsonValueKind.String)
                return arg.GetString()!;
            if (arg.TryGetProperty("Unix", out var unix))
                return UnixArguments.Decode(unix.EnumerateArray().Select(b => b.GetByte()).ToArray());
            if (arg.TryGetProperty("Windows", out var win))
                return new string(win.EnumerateArray().Select(c => (char)c.GetUInt16()).ToArray());
            throw new JsonException("invalid daemon argument");
        }).ToArray();
    }

    public override void Write(Utf8JsonWriter writer, string[] values, JsonSerializerOptions options)
    {
        writer.WriteStartArray();
        foreach (var value in values)
        {
            writer.WriteStartObject();
            bool windows = OperatingSystem.IsWindows();
            writer.WriteStartArray(windows ? "Windows" : "Unix");
            if (windows)
            {
                foreach (char unit in value)
                    writer.WriteNumberValue((ushort)unit);
            }
            else
            {
                foreach (byte unit in UnixArguments.Encode(value))
                    writer.WriteNumberValue(unit);
            }
            writer.WriteEndArray();
            writer.WriteEndObject();
        }
        writer.WriteEndArray();
    }
}

[JsonSerializable(typeof(DaemonEndpoint))]
[JsonSerializable(typeof(DaemonHello))]
[JsonSerializable(typeof(DaemonRequest))]
[JsonSerializable(typeof(DaemonExecute))]
[JsonSerializable(typeof(RuntimeConfig))]
[JsonSerializable(typeof(string))]
[JsonSourceGenerationOptions(GenerationMode = JsonSourceGenerationMode.Metadata)]
internal sealed partial class DaemonJson : JsonSerializerContext;

internal static class Daemon
{
    private const uint Protocol = 1;
    private const string Implementation = "csharp";
    private const int MaxRequest = 1024 * 1024;
    private const int MaxChunk = 64 * 1024;
    private static readonly TimeSpan HandshakeTimeout = TimeSpan.FromSeconds(3);

    private static string EndpointPath(RuntimeConfig config) => Path.Combine(config.StateHome, "daemon.json");
    private static string LockPath(RuntimeConfig config) => Path.Combine(config.StateHome, "daemon.lock");
    private static TimeSpan Budget(RuntimeConfig config) => TimeSpan.FromSeconds(Math.Clamp(config.Daemon.StartTimeoutSeconds, 1, 120));

    internal static System.Text.Json.Nodes.JsonObject Status(RuntimeConfig config)
    {
        var endpoint = Probe(config);
        return endpoint is null ? new() { ["running"] = false } : new()
        {
            ["pid"] = endpoint.Pid, ["protocol"] = endpoint.Protocol, ["running"] = true, ["version"] = endpoint.Version
        };
    }

    internal static void Stop(RuntimeConfig config)
    {
        var previous = Probe(config) ?? throw new IOException("no authenticated amail daemon is running");
        using (var stream = Connect(previous))
            Say(stream, previous, Word("stop"));
        var timer = Stopwatch.StartNew();
        do
        {
            using var owner = Platform.TryLock(LockPath(config));
            if (owner is not null || ReadEndpoint(config) is DaemonEndpoint endpoint && endpoint.Token != previous.Token)
                return;
            Thread.Sleep(25);
        } while (timer.Elapsed < Budget(config));
        throw new IOException("amail daemon is stopping; previously accepted operations are still finishing");
    }

    internal static int Forward(RuntimeConfig config, string[] arguments, bool telemetryEnabled)
    {
        var endpoint = Ensure(config);
        if (endpoint.Version != App.Version || endpoint.Implementation != Implementation)
            throw new IOException("amail daemon version differs from this client; run `amail daemon stop` before upgrading");
        // The v1 request encodes its paths as JSON PathBuf strings, unlike argv.
        var request = new DaemonRequest([Environment.ProcessPath ?? "amail", .. arguments],
            Platform.WorkingDirectoryForWire(), Platform.TerminalId(config), config, telemetryEnabled);
        if (UnixPath.HasRaw(config.Home))
            throw new IOException("path contains invalid UTF-8 characters");
        var operation = JsonSerializer.SerializeToElement(new DaemonExecute(request), DaemonJson.Default.DaemonExecute);
        using var stream = Connect(endpoint);
        Say(stream, endpoint, operation);
        stream.ReadTimeout = stream.WriteTimeout = Timeout.Infinite;
        return Consume(stream);
    }

    private static DaemonEndpoint Ensure(RuntimeConfig config)
    {
        if (Probe(config) is DaemonEndpoint endpoint)
            return endpoint;
        using var startup = Platform.Lock(Path.Combine(config.StateHome, "daemon-start.lock"));
        if (Probe(config) is DaemonEndpoint started)
            return started;
#if AMAIL_CLIENT
        using var launch = Platform.SpawnDaemon(config);
#else
        Platform.SpawnDaemon(config);
#endif
        var timer = Stopwatch.StartNew();
        while (timer.Elapsed < Budget(config))
        {
            if (Probe(config) is DaemonEndpoint ready)
                return ready;
#if AMAIL_CLIENT
            if (launch.HasExited)
                throw new IOException("amaild exited before becoming ready; check configuration or reinstall the matching amail bundle");
#endif
            Thread.Sleep(50);
        }
        throw new IOException("amail daemon did not become ready; inspect configuration or restart the daemon");
    }

    private static DaemonEndpoint? ReadEndpoint(RuntimeConfig config)
    {
        try
        {
            using var file = UnixPath.OpenRead(EndpointPath(config));
            if (file.Length > 4096)
                return null;
            var endpoint = JsonSerializer.Deserialize(file, DaemonJson.Default.DaemonEndpoint);
            return endpoint is { Protocol: Protocol, Token.Length: 72, Port: > 0 and <= 65535 } ? endpoint : null;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException)
        {
            return null;
        }
    }

    private static DaemonEndpoint? Probe(RuntimeConfig config)
    {
        var endpoint = ReadEndpoint(config);
        if (endpoint is null)
            return null;
        try
        {
            using var stream = Connect(endpoint);
            Say(stream, endpoint, Word("probe"));
            return endpoint;
        }
        catch (Exception ex) when (ex is IOException or SocketException)
        {
            return null;
        }
    }

    private static NetworkStream Connect(DaemonEndpoint endpoint)
    {
        // The frontend has one synchronous exchange with the daemon. Poll only
        // to bound connect time, without starting the socket async engine.
        var socket = new Socket(AddressFamily.InterNetwork, SocketType.Stream, ProtocolType.Tcp)
        {
            NoDelay = true, Blocking = false,
        };
        try
        {
            try
            {
                socket.Connect(new IPEndPoint(IPAddress.Loopback, endpoint.Port));
            }
            catch (SocketException error) when (error.SocketErrorCode is SocketError.WouldBlock or SocketError.InProgress)
            {
                if (!socket.Poll(HandshakeTimeout, SelectMode.SelectWrite) || !socket.Connected)
                    throw new IOException("could not connect to amail daemon", error);
            }
            socket.Blocking = true;
            return new NetworkStream(socket, ownsSocket: true)
            {
                ReadTimeout = (int)HandshakeTimeout.TotalMilliseconds,
                WriteTimeout = (int)HandshakeTimeout.TotalMilliseconds,
            };
        }
        catch
        {
            socket.Dispose();
            throw;
        }
    }

    private static JsonElement Word(string value) => JsonSerializer.SerializeToElement(value, DaemonJson.Default.String);

    private static void Say(NetworkStream stream, DaemonEndpoint endpoint, JsonElement operation)
    {
        var bytes = JsonSerializer.SerializeToUtf8Bytes(new DaemonHello(Protocol, endpoint.Token, operation), DaemonJson.Default.DaemonHello);
        if (bytes.Length > MaxRequest)
            throw new IOException("daemon command metadata exceeds limit");
        Span<byte> prefix = stackalloc byte[4];
        BinaryPrimitives.WriteUInt32BigEndian(prefix, (uint)bytes.Length);
        stream.Write(prefix);
        stream.Write(bytes);
        int ack = stream.ReadByte();
        if (ack != 1)
            throw new IOException(ack == 2 ? "amail daemon is busy; command was not executed" : "daemon rejected command authentication");
    }

    internal static async Task ServeAsync(RuntimeConfig config, Func<DaemonRequest, TextWriter, TextWriter, CancellationToken, Task<int>> execute,
        Action initialize, Action sweep)
    {
        using var singleton = Platform.TryLock(LockPath(config)) ?? throw new IOException("amail daemon is already running");
        initialize();
        using var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        var endpoint = new DaemonEndpoint(Protocol, App.Version, ((IPEndPoint)listener.LocalEndpoint).Port,
            $"{Guid.NewGuid()}{Guid.NewGuid()}", Environment.ProcessId, Implementation);
        PublishEndpoint(config, endpoint);
        int capacity = (int)Math.Clamp(config.Daemon.MaxConcurrency, 1, 64);
        var queue = Channel.CreateBounded<Invocation>(new BoundedChannelOptions(capacity)
        {
            SingleWriter = true, FullMode = BoundedChannelFullMode.Wait
        });
        Task[] workers = Enumerable.Range(0, capacity).Select(_ => Task.Run(() => WorkerAsync(queue.Reader, execute))).ToArray();
        using var ticking = new CancellationTokenSource();
        Task maintenance = Task.Run(() => SweepAsync(sweep, ticking.Token));
        try
        {
            for (;;)
            {
                var client = await listener.AcceptTcpClientAsync();
                Admission admission;
                try
                {
                    admission = await AdmitAsync(client, config, endpoint.Token, queue.Writer);
                }
                catch (Exception ex) when (ex is IOException or SocketException or JsonException
                    or InvalidOperationException or ArgumentException or FormatException or OperationCanceledException)
                {
                    admission = Admission.Drop;
                }
                if (admission != Admission.Queued)
                    client.Dispose();
                if (admission == Admission.Stop)
                    break;
            }
        }
        finally
        {
            listener.Stop();
            ticking.Cancel();
            if (ReadEndpoint(config)?.Token == endpoint.Token)
                try { UnixPath.DeleteFile(EndpointPath(config)); } catch (IOException) { }
            queue.Writer.TryComplete();
            await Task.WhenAll(workers.Append(maintenance));
        }
    }

    private enum Admission { Drop, Stop, Queued }
    private sealed record Invocation(TcpClient Client, DaemonRequest Request)
    {
        internal TaskCompletionSource<bool> Ack { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
    }

    private static async Task<Admission> AdmitAsync(TcpClient client, RuntimeConfig config, string token, ChannelWriter<Invocation> queue)
    {
        client.NoDelay = true;
        var stream = client.GetStream();
        using var timeout = new CancellationTokenSource(HandshakeTimeout);
        var prefix = new byte[4];
        await stream.ReadExactlyAsync(prefix, timeout.Token);
        uint length = BinaryPrimitives.ReadUInt32BigEndian(prefix);
        if (length > MaxRequest)
            return Admission.Drop;
        var body = new byte[length];
        await stream.ReadExactlyAsync(body, timeout.Token);
        var hello = JsonSerializer.Deserialize(body, DaemonJson.Default.DaemonHello);
        if (hello is null || hello.Protocol != Protocol || hello.Token is null ||
            !CryptographicOperations.FixedTimeEquals(Encoding.UTF8.GetBytes(token), Encoding.UTF8.GetBytes(hello.Token)))
        {
            await AckAsync(0);
            return Admission.Drop;
        }
        if (hello.Operation.ValueKind == JsonValueKind.String)
        {
            var word = hello.Operation.GetString();
            await AckAsync(word is "probe" or "stop" ? (byte)1 : (byte)0);
            return word == "stop" ? Admission.Stop : Admission.Drop;
        }
        if (hello.Operation.ValueKind != JsonValueKind.Object ||
            !hello.Operation.TryGetProperty("execute", out var data) ||
            data.Deserialize(DaemonJson.Default.DaemonRequest) is not { Config.Home: var requestHome,
                Arguments.Length: > 0, Cwd.Length: > 0, Terminal.Length: > 0 } request ||
            requestHome != config.Home)
        {
            await AckAsync(0);
            return Admission.Drop;
        }
        // A launcher can select a holder, but the daemon owns its realm and policy.
        var admitted = config.LegacyProfiles
            ? config with
            {
                ApiBase = request.Config.ApiBase,
                Issuer = request.Config.Issuer,
                ClientId = request.Config.ClientId,
                RedirectUri = request.Config.RedirectUri,
            }
            : config;
        request = request with { Config = admitted };
        var work = new Invocation(client, request);
        if (!queue.TryWrite(work))
        {
            await AckAsync(2);
            return Admission.Drop;
        }
        try
        {
            await AckAsync(1);
            work.Ack.SetResult(true);
        }
        catch (Exception ex) when (ex is IOException or SocketException or OperationCanceledException)
        {
            work.Ack.SetResult(false);
        }
        return Admission.Queued;

        ValueTask AckAsync(byte code) => stream.WriteAsync(new byte[] { code }.AsMemory(), timeout.Token);
    }

    private static async Task WorkerAsync(ChannelReader<Invocation> queue,
        Func<DaemonRequest, TextWriter, TextWriter, CancellationToken, Task<int>> execute)
    {
        await foreach (var work in queue.ReadAllAsync())
        {
            using var client = work.Client;
            if (!await work.Ack.Task)
                continue;
            using var channel = client.GetStream();
            using var disconnected = new CancellationTokenSource();
            using var stopMonitor = new CancellationTokenSource();
            Task monitor = MonitorAsync(channel, disconnected, stopMonitor.Token);
            using var output = new FrameWriter(channel, 1);
            using var errors = new FrameWriter(channel, 2);
            int code;
            try
            {
                code = await execute(work.Request, output, errors, disconnected.Token);
            }
            catch (Exception)
            {
                errors.WriteLine("amail: daemon operation failed unexpectedly; mutation outcome may be unknown");
                code = 1;
            }
            WriteExit(channel, code);
            stopMonitor.Cancel();
            await monitor;
        }
    }

    private static async Task MonitorAsync(NetworkStream channel, CancellationTokenSource disconnected, CancellationToken stop)
    {
        try
        {
            var input = new byte[1];
            while (await channel.ReadAsync(input, stop) != 0) { }
            disconnected.Cancel();
        }
        catch (IOException)
        {
            disconnected.Cancel();
        }
        catch (OperationCanceledException) when (stop.IsCancellationRequested) { }
    }

    private static async Task SweepAsync(Action work, CancellationToken cancellation)
    {
        using var timer = new PeriodicTimer(TimeSpan.FromSeconds(30));
        do
        {
            try { work(); }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or Microsoft.Data.Sqlite.SqliteException) { }
            try
            {
                if (!await timer.WaitForNextTickAsync(cancellation))
                    return;
            }
            catch (OperationCanceledException) when (cancellation.IsCancellationRequested)
            {
                return;
            }
        } while (!cancellation.IsCancellationRequested);
    }

    private static void PublishEndpoint(RuntimeConfig config, DaemonEndpoint endpoint)
    {
        string scratch = Path.Combine(config.StateHome, $"daemon-{Guid.NewGuid()}.json");
        try
        {
            using (var output = Platform.CreatePrivateFile(scratch, FileShare.None))
            {
                JsonSerializer.Serialize(output, endpoint, DaemonJson.Default.DaemonEndpoint);
                output.Flush(true);
            }
            UnixPath.MoveFile(scratch, EndpointPath(config), overwrite: true);
        }
        finally
        {
            if (UnixPath.FileExists(scratch))
                UnixPath.DeleteFile(scratch);
        }
    }

    private static void WriteExit(NetworkStream stream, int code)
    {
        Span<byte> value = stackalloc byte[4];
        BinaryPrimitives.WriteInt32BigEndian(value, code);
        WriteFrame(stream, 3, value);
    }

    private static void WriteFrame(NetworkStream stream, byte channel, ReadOnlySpan<byte> value)
    {
        Span<byte> prefix = stackalloc byte[5];
        prefix[0] = channel;
        BinaryPrimitives.WriteUInt32BigEndian(prefix[1..], (uint)value.Length);
        try
        {
            stream.Write(prefix);
            stream.Write(value);
        }
        catch (IOException) { }
    }

    private static int Consume(NetworkStream stream)
    {
        using var stdout = Console.OpenStandardOutput();
        using var stderr = Console.OpenStandardError();
        Span<byte> header = stackalloc byte[5];
        byte[] bytes = ArrayPool<byte>.Shared.Rent(MaxChunk);
        try
        {
            for (;;)
            {
                stream.ReadExactly(header);
                uint count = BinaryPrimitives.ReadUInt32BigEndian(header[1..]);
                if (count > MaxChunk)
                    throw new IOException("invalid daemon output frame");
                var body = bytes.AsSpan(0, (int)count);
                stream.ReadExactly(body);
                switch (header[0])
                {
                    case 1: stdout.Write(body); stdout.Flush(); break;
                    case 2: stderr.Write(body); stderr.Flush(); break;
                    case 3 when count == 4: return BinaryPrimitives.ReadInt32BigEndian(body);
                    default: throw new IOException("invalid daemon output channel");
                }
            }
        }
        catch (EndOfStreamException ex)
        {
            throw new IOException("daemon disconnected; operation outcome may be unknown", ex);
        }
        finally
        {
            ArrayPool<byte>.Shared.Return(bytes);
        }
    }

    private sealed class FrameWriter(NetworkStream stream, byte channel) : TextWriter
    {
        public override Encoding Encoding => Encoding.UTF8;
        [AllowNull]
        public override string NewLine
        {
            get => "\n";
            set { }
        }

        public override void Write(string? value)
        {
            if (string.IsNullOrEmpty(value))
                return;
            byte[] bytes = Encoding.UTF8.GetBytes(value);
            for (int offset = 0; offset < bytes.Length; offset += MaxChunk)
                WriteFrame(stream, channel, bytes.AsSpan(offset, Math.Min(MaxChunk, bytes.Length - offset)));
        }

        public override void WriteLine(string? value) => Write(value + "\n");
    }
}
