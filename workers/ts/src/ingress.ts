import { WorkerEntrypoint } from "cloudflare:workers";
import { readMime, requiredString } from "./email-envelope";

interface Env {
  MAIL_API: Fetcher;
  MAIL_API_ORIGIN: string;
  INGRESS_SECRET: string;
}

const MAX_MIME_BYTES = 25 * 1024 * 1024;
const traceId = () => crypto.randomUUID().replace(/-/g, "");

export default class MailIngress extends WorkerEntrypoint<Env> {
  async email(message: ForwardableEmailMessage): Promise<void> {
    const env = this.env;
    try {
      const body = await readMime(message, MAX_MIME_BYTES);
      if (body === null) {
        message.setReject("Message exceeds the amail 25 MiB limit");
        return;
      }
      const origin = requiredString(env.MAIL_API_ORIGIN);
      const response = await env.MAIL_API.fetch(`${origin}/internal/inbound`, {
        method: "POST",
        headers: {
          "content-type": "message/rfc822",
          "x-amail-ingress-secret": requiredString(env.INGRESS_SECRET),
          "x-amail-envelope-to": message.to,
          "traceparent": `00-${traceId()}-${traceId().slice(0, 16)}-01`,
        },
        body,
      });
      if (response.status >= 200 && response.status <= 299) return;
      if (response.status >= 400 && response.status <= 499) {
        message.setReject("Recipient unavailable or message invalid");
        return;
      }
      throw new Error("mail API did not accept ingress");
    } catch {
      // The event failure must not log envelope text or the downstream URL.
      throw new Error("amail ingress transport failed");
    }
  }
}
