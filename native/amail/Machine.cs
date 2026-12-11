using System.Text.Json.Nodes;

namespace Amail;

internal sealed class CommandFailure(string code, string nextAction, string message, JsonNode? details = null)
    : Exception(message)
{
    public string Code { get; } = code;
    public string NextAction { get; } = nextAction;
    public JsonNode Details { get; } = details ?? new JsonObject();
}

internal static class Machine
{
    public static bool Requested(IEnumerable<string> args) => args.TakeWhile(arg => arg != "--").Contains("--machine");

    public static void Event(TextWriter stderr, string kind, JsonNode? data)
    {
        stderr.WriteLine(Record(kind, data));
    }

    public static void Diagnostic(TextWriter stderr, string line)
    {
        try { stderr.WriteLine(line); }
        catch (IOException) { }
        catch (ObjectDisposedException) { }
    }

    public static void DiagnosticEvent(TextWriter stderr, string kind, JsonNode? data) =>
        Diagnostic(stderr, Record(kind, data));

    private static string Record(string kind, JsonNode? data) =>
        new JsonObject
        {
            ["schema"] = "amail.machine.v1",
            ["event"] = kind,
            ["data"] = data?.DeepClone(),
        }.ToJsonString();

    public static CommandFailure InvalidInput(string message) => new("invalid_input", "fix_input", message);

    public static JsonObject ErrorRecord(Exception exception)
    {
        for (Exception? error = exception; error is not null; error = error.InnerException)
        {
            if (error is CommandFailure local)
            {
                return new JsonObject
                {
                    ["code"] = local.Code, ["next_action"] = local.NextAction,
                    ["details"] = local.Details.DeepClone(),
                };
            }
            if (error is ApiFailure remote)
                return RemoteError(remote);
        }
        return new JsonObject { ["code"] = "local_error", ["next_action"] = "inspect_local" };
    }

    private static JsonObject RemoteError(ApiFailure error)
    {
        var status = (int)error.Status;
        var code = error.Code.Length <= 64 && error.Code.All(c => c is >= 'a' and <= 'z' or >= '0' and <= '9' or '_')
            ? error.Code : "http_error";
        var action = error.Code switch
        {
            "search_job_stale" or "search_job_expired" or "search_cursor_stale" or
                "search_cursor_expired" or "search_cursor_vector_changed" => "restart_search",
            "events_cursor_expired" => "restart_events",
            _ when LeaseSession.RequiresAcquisition(error.Code) => "acquire_mailbox",
            "mailbox_in_use" => "retry_later",
            "required_client_version" or "semantic_policy_changed" => "upgrade_client",
            "semantic_disabled" or "semantic_state_changed" => "inspect_semantic_status",
            "user_profile_required" => "activate_profile",
            "invalid_billing_plan" or "invalid_billing_action" or "invalid_idempotency_key" or
                "idempotency_key_required" => "fix_input",
            "idempotency_conflict" or "billing_plan_invalid" or "billing_snapshot_invalid" => "stop",
            "outbound_quota_exhausted" or "resource_budget_exceeded" => "inspect_billing_status",
            "billing_unavailable" when error.Operation == "billing.session.create" => "reuse_billing_session_key",
            "billing_unavailable" when error.Operation == "billing.session.status" => "resume_billing_session",
            "billing_unavailable" => "retry_later",
            _ when error.Operation == "semantic.change" && status is >= 500 and < 600 => "inspect_semantic_status",
            "send_held" or "recipient_suppressed" or "recipient_not_allowed" or "recipient_rejected" or
                "recipient_blocked" or "capacity_exhausted" or "not_found" or "forbidden" => "stop",
            "quota_exhausted" or "provider_rate_limited" or "provider_daily_limit" => "retry_later",
            "send_in_progress" or "send_outcome_unknown" or "send_unknown" or "send_index_pending" =>
                "query_send_status",
            _ when status == 426 => "upgrade_client",
            _ when status == 401 => "login",
            _ when error.Operation == "billing.session.create" && status is >= 500 and < 600 => "reuse_billing_session_key",
            _ when status == 429 => "retry_later",
            _ when error.Operation == "messages.send" && status is >= 500 and < 600 => "query_send_status",
            _ when status is >= 400 and < 500 => "fix_input",
            _ => "stop",
        };
        var result = new JsonObject { ["code"] = code, ["http_status"] = status, ["request_id"] = error.RequestId, ["next_action"] = action };
        if (error.Details is { } details) result["details"] = details.DeepClone();
        return result;
    }
}
