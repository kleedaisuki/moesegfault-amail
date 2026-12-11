using System.Text;

namespace Amail;

internal static class SenderDisplayName
{
    internal static bool IsValid(string value) =>
        !string.IsNullOrWhiteSpace(value) && Encoding.UTF8.GetByteCount(value) <= 512 &&
        !value.Any(c => char.IsControl(c) || c is '\u2028' or '\u2029');
}
