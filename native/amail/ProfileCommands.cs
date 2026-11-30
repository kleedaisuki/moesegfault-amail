using System.Text.Json.Nodes;

namespace Amail;

internal static class ProfileCommands
{
    internal static async Task RunAsync(CommandContext ctx)
    {
        if (ctx.Line.Name == "mailbox")
        {
            ctx.Output.Emit(await MailboxAsync(ctx).ConfigureAwait(false));
            return;
        }

        switch (ctx.Line.Action)
        {
            case "list":
                await ListAsync(ctx).ConfigureAwait(false);
                break;
            case "status":
                ctx.Output.Emit(new JsonObject { ["profile"] = ctx.Active?.ToJson() });
                break;
            case "activate":
                await ActivateAsync(ctx, ctx.Line.Positionals[0]).ConfigureAwait(false);
                break;
            case "deactivate":
                ctx.Output.Emit(new JsonObject
                {
                    ["deactivated"] = true,
                    ["profile"] = ctx.Profiles.Deactivate(ctx.Terminal)?.ToJson()
                });
                break;
            case "create":
                await CreateAsync(ctx, ctx.Line.Positionals[0]).ConfigureAwait(false);
                break;
            case "release":
                await ReleaseAsync(ctx).ConfigureAwait(false);
                break;
            default:
                throw new InvalidOperationException("unknown profile operation");
        }
    }

    private static async Task<bool> AuthenticatedAsync(CommandContext ctx) =>
        UnixPath.FileExists(Path.Combine(ctx.Config.StateHome, "auth.sqlite3"))
            && await ctx.Auth.StatusAsync().ConfigureAwait(false) is not null;

    private static async Task ListAsync(CommandContext ctx)
    {
        if (ctx.Active is not null && await AuthenticatedAsync(ctx).ConfigureAwait(false))
        {
            var cloud = await ctx.Session.ListCloudAsync(ctx.Cancellation).ConfigureAwait(false);
            if (MailJson.Array(cloud, "profiles") is { } profiles)
                foreach (var profile in profiles)
                    if (MailJson.String(profile, "name") is { } name)
                        ctx.Profiles.ImportCloudProfile(name, ProfileSession.Durable(profile));
        }

        var values = new JsonArray();
        foreach (var profile in ctx.Profiles.List(ctx.Terminal)) values.Add((JsonNode)profile.ToJson());
        ctx.Output.Emit(new JsonObject { ["profiles"] = values });
    }

    private static async Task ActivateAsync(CommandContext ctx, string name)
    {
        if (ctx.Active is not null && ctx.Active.Name != name)
            throw new InvalidOperationException("profile_active: deactivate the current profile before activating another");

        var authenticated = await AuthenticatedAsync(ctx).ConfigureAwait(false);
        var localExists = ctx.Profiles.List(ctx.Terminal).Any(profile => profile.Name == name);
        if (!localExists && authenticated)
        {
            var registration = await ctx.Session.DiscoverAsync(name, ctx.Terminal, ctx.Cancellation).ConfigureAwait(false);
            ctx.Profiles.ImportCloudProfile(name, registration.Durable);
            var imported = ctx.Profiles.Activate(ctx.Terminal, name);
            ctx.Profiles.SetCloudSession(imported.Id, registration.ProfileId, registration.Token, registration.ExpiresAt);
            ctx.Session.Install(ctx.Terminal, imported);
            ctx.Output.Emit(new JsonObject { ["profile"] = imported.ToJson() });
            return;
        }

        var profile = ctx.Profiles.Activate(ctx.Terminal, name);
        ctx.Session.Install(ctx.Terminal, profile);
        if (authenticated)
        {
            try
            {
                await ctx.Session.ActivateCloudAsync(ctx.Cancellation).ConfigureAwait(false);
            }
            catch
            {
                ctx.Profiles.Deactivate(ctx.Terminal);
                throw;
            }
        }
        ctx.Output.Emit(new JsonObject { ["profile"] = profile.ToJson() });
    }

    private static async Task CreateAsync(CommandContext ctx, string name)
    {
        var profile = ctx.Profiles.List(ctx.Terminal).Find(profile => profile.Name == name)
            ?? ctx.Profiles.Create(ctx.Terminal, name);
        if (await AuthenticatedAsync(ctx).ConfigureAwait(false))
            await ctx.Session.CreateCloudAsync(profile.Name, profile.Durable, ctx.Cancellation).ConfigureAwait(false);
        ctx.Output.Emit(new JsonObject { ["profile"] = profile.ToJson() });
    }

    private static async Task ReleaseAsync(CommandContext ctx)
    {
        var name = ctx.Line.Positionals.FirstOrDefault() ?? ctx.Active?.Name
            ?? throw new InvalidOperationException("profile_inactive: specify the reserved profile name");
        var profile = ctx.Profiles.List(ctx.Terminal).Find(profile => profile.Name == name)
            ?? throw new InvalidOperationException("profile_not_found");
        if (!profile.Owned)
            throw new InvalidOperationException("profile_not_owned: this terminal does not own the profile");

        await ctx.Session.ReleaseCloudAsync(profile.Identity, ctx.Cancellation).ConfigureAwait(false);
        var released = ctx.Profiles.Release(ctx.Terminal, name);
        ctx.Output.Emit(new JsonObject { ["released"] = true, ["profile"] = released.ToJson() });
    }

    private static async Task<JsonNode?> MailboxAsync(CommandContext ctx)
    {
        var address = ctx.Line.Positionals[0];
        switch (ctx.Line.Action)
        {
            case "acquire":
                return await ctx.Session.AcquireAsync(address, ctx.Line.Option("mode") ?? "read", ctx.Cancellation)
                    .ConfigureAwait(false);
            case "release":
                return await ctx.Session.ReleaseMailboxAsync(address, ctx.Cancellation).ConfigureAwait(false);
            case "export":
                await ctx.Session.AcquireAsync(address, "read", ctx.Cancellation).ConfigureAwait(false);
                var api = MailCommands.Api(ctx);
                return await MailboxExport.RunAsync(api, address, ctx.Resolve(ctx.Line.Option("out")!), ctx.Cancellation)
                    .ConfigureAwait(false);
            default:
                throw new InvalidOperationException("unknown mailbox operation");
        }
    }
}
