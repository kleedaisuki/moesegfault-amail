import { WorkerEntrypoint } from "cloudflare:workers";
import { asciiLower, readMime, requiredString } from "./email-envelope";

interface Env {
  TEST_RECIPIENTS: string;
  PRIVATE_INBOX: R2Bucket;
}

const MAX_MIME_BYTES = 64 * 1024;

export default class IdentityTestInbox extends WorkerEntrypoint<Env> {
  async email(message: ForwardableEmailMessage): Promise<void> {
    const env = this.env;
    try {
      const recipient = asciiLower(message.to);
      const allowed = requiredString(env.TEST_RECIPIENTS).split(",");
      if (recipient === "" || !allowed.some((entry) => asciiLower(entry) === recipient)) {
        message.setReject("Recipient unavailable");
        return;
      }
      const body = await readMime(message, MAX_MIME_BYTES);
      if (body === null) {
        message.setReject("Message exceeds test inbox limit");
        return;
      }
      await env.PRIVATE_INBOX.put(`verification/${crypto.randomUUID()}.eml`, body);
    } catch {
      throw new Error("identity test inbox unavailable");
    }
  }
}
