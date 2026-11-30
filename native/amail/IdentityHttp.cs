using System.Net.Security;
using System.Security.Cryptography.X509Certificates;

namespace Amail;

internal static class IdentityHttp
{
    internal static HttpClient Create(TimeSpan timeout, bool allowRedirects = true)
    {
        var handler = new SocketsHttpHandler
        {
            AllowAutoRedirect = allowRedirects,
            UseCookies = false,
            ConnectTimeout = TimeSpan.FromSeconds(10),
            PooledConnectionIdleTimeout = TimeSpan.FromSeconds(90),
        };
        if (Environment.GetEnvironmentVariable("SSL_CERT_FILE") is { } path)
        {
            var roots = new X509Certificate2Collection();
            try { roots.ImportFromPemFile(path); }
            catch (IOException error) { throw new IOException("reading SSL_CERT_FILE CA bundle", error); }
            catch (System.Security.Cryptography.CryptographicException error)
            { throw new IOException("parsing SSL_CERT_FILE CA bundle", error); }
            handler.SslOptions.RemoteCertificateValidationCallback =
                (_, certificate, original, errors) => Validate(certificate, original, errors, roots);
        }
        return new HttpClient(handler) { Timeout = timeout };
    }

    private static bool Validate(X509Certificate? certificate, X509Chain? original,
        SslPolicyErrors errors, X509Certificate2Collection roots)
    {
        if (errors == SslPolicyErrors.None)
            return true;
        if (errors != SslPolicyErrors.RemoteCertificateChainErrors || certificate is not X509Certificate2 leaf)
            return false;
        using var chain = new X509Chain();
        chain.ChainPolicy.TrustMode = X509ChainTrustMode.CustomRootTrust;
        chain.ChainPolicy.CustomTrustStore.AddRange(roots);
        chain.ChainPolicy.RevocationMode = X509RevocationMode.NoCheck;
        chain.ChainPolicy.ApplicationPolicy.Add(new System.Security.Cryptography.Oid("1.3.6.1.5.5.7.3.1"));
        if (original is not null)
            foreach (var item in original.ChainElements)
                chain.ChainPolicy.ExtraStore.Add(item.Certificate);
        return chain.Build(leaf);
    }
}
