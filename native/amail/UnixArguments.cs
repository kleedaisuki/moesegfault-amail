using System.Buffers;
using System.Text;

namespace Amail;

internal static class UnixArguments
{
    private static readonly UTF8Encoding Utf8 = new(false, true);

    internal static bool HasRaw(string value)
    {
        for (int i = 0; i < value.Length; i++)
        {
            if (char.IsHighSurrogate(value[i]) && i + 1 < value.Length && char.IsLowSurrogate(value[i + 1]))
            {
                i++;
                continue;
            }
            if (value[i] is >= '\uDC80' and <= '\uDCFF')
                return true;
        }
        return false;
    }

    internal static string Decode(ReadOnlySpan<byte> value)
    {
        try { return Utf8.GetString(value); }
        catch (DecoderFallbackException) { }

        var text = new StringBuilder(value.Length);
        while (!value.IsEmpty)
        {
            if (Rune.DecodeFromUtf8(value, out Rune rune, out int consumed) == OperationStatus.Done)
            {
                text.Append(rune.ToString());
                value = value[consumed..];
            }
            else
            {
                // Surrogateescape is an internal byte representation, never Unicode text.
                text.Append((char)(0xDC00 | value[0]));
                value = value[1..];
            }
        }
        return text.ToString();
    }

    internal static byte[] Encode(string value)
    {
        if (!HasRaw(value))
            return Utf8.GetBytes(value);
        var bytes = new ArrayBufferWriter<byte>(value.Length);
        int start = 0;
        for (int i = 0; i < value.Length; i++)
        {
            if (char.IsHighSurrogate(value[i]) && i + 1 < value.Length && char.IsLowSurrogate(value[i + 1]))
            {
                i++;
                continue;
            }
            if (value[i] is not (>= '\uDC80' and <= '\uDCFF'))
                continue;
            WriteUtf8(bytes, value.AsSpan(start, i - start));
            bytes.GetSpan(1)[0] = (byte)(value[i] - 0xDC00);
            bytes.Advance(1);
            start = i + 1;
        }
        WriteUtf8(bytes, value.AsSpan(start));
        return bytes.WrittenSpan.ToArray();
    }

    private static void WriteUtf8(ArrayBufferWriter<byte> output, ReadOnlySpan<char> text)
    {
        int length = Utf8.GetByteCount(text);
        int written = Utf8.GetBytes(text, output.GetSpan(length));
        output.Advance(written);
    }
}
